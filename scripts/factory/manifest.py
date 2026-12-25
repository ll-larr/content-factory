"""Манифест проекта — память завода (спека §10; машина ревью — спека
docs/superpowers/specs/2026-06-12-frame-review-design.md §3).

Статусы: pending -> generating -> generated (ждёт ревью) | pending (техсбой).
Ревью: generated -> done | accepted_with_notes | rejected.
rejected/accepted_with_notes -> pending = перегенерация.
done = принято ревью, терминален.
reject_count инкрементируется автоматически при каждом переходе в rejected.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from factory.safety import inside

STATUSES = {"pending", "generating", "generated", "done", "rejected",
            "accepted_with_notes"}
KNOWN_FIELDS = {"file", "job_id", "credits_spent", "reject_reason", "notes",
                 "attempts", "prompt_sent", "card_sha", "accepted_by", "request_sha"}
ALLOWED = {
    "pending": {"generating"},
    "generating": {"generated", "pending"},
    "generated": {"done", "accepted_with_notes", "rejected"},
    "rejected": {"pending"},
    "accepted_with_notes": {"pending"},
    # `done` перестал быть тупиком: гейт устаревшего референса (card_sha) советует
    # `review.py requeue`, а совет был невыполним — принятый референс лежит именно
    # в `done`, и проект вставал намертво, разблокировать нечем, кроме правки
    # manifest.json руками. Терминальность защищала принятое от переработки, но
    # появилась раньше, чем правка карточки научилась делать принятое устаревшим.
    # Переход только по явной команде человека с конкретным id — это и есть тот
    # самый осознанный акт, ради которого защита ставилась.
    "done": {"pending"},
}


class ManifestError(ValueError):
    pass


class ManifestConflict(ManifestError):
    pass


_UNCHECKED = object()
_WINDOWS_REPLACE_BUSY = {5, 32, 33}
_REPLACE_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.32)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace(source: Path, destination: Path) -> None:
    # Открытый дескриптор Windows может временно запретить атомарную замену.
    for delay in _REPLACE_RETRY_DELAYS:
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in _WINDOWS_REPLACE_BUSY:
                raise
            time.sleep(delay)
    os.replace(source, destination)


def _write(path: Path, contents: bytes | Path, *, expected_sha: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
        tmp = Path(fh.name)
        try:
            if isinstance(contents, bytes):
                fh.write(contents)
            else:
                with contents.open("rb") as source:
                    before = os.fstat(source.fileno())
                    shutil.copyfileobj(source, fh)
                    after = os.fstat(source.fileno())
                if (fh.tell() != before.st_size or after.st_size != before.st_size
                        or after.st_mtime_ns != before.st_mtime_ns):
                    raise OSError(f"копия файла {contents.name} не завершена")
            fh.flush()
            os.fsync(fh.fileno())
            fh.close()
            if isinstance(contents, Path):
                os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
            if expected_sha is not None:
                with tmp.open("rb") as checked:
                    if hashlib.file_digest(checked, "sha256").hexdigest() != expected_sha:
                        raise OSError(f"контрольная сумма копии {path.name} не совпадает")
            _replace(tmp, path)
        finally:
            fh.close()
            tmp.unlink(missing_ok=True)


class Manifest:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._journal = self.path.with_name(f".{self.path.name}.transaction")
        if self._journal.is_dir():
            with self._lock():
                self._recover()
        self._disk = _read(self.path)
        self.data = {"items": {}} if self._disk is None else json.loads(self._disk)
        self._updates: dict[Path, tuple[bytes | Path | None, str | None, object]] = {}

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_name(f"{self.path.name}.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + 10
                while True:
                    try:
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise ManifestConflict("манифест занят другим процессом") from exc
                        time.sleep(0.025)
                try:
                    yield
                finally:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                yield

    def _recover(self) -> None:
        if not self._journal.is_dir():
            return
        entry = json.loads((self._journal / "journal.json").read_bytes())
        if hashlib.sha256(_read(self.path) or b"").hexdigest() != entry["commit_sha"]:
            for index, name in enumerate(entry["paths"]):
                path = self._target(name)
                backup = self._journal / f"{index}.before"
                if backup.is_file():
                    _write(path, backup)
                else:
                    path.unlink(missing_ok=True)
        # Отделить завершённый журнал одним переименованием, чтобы прерывание
        # удаления не оставило частичный журнал для следующего процесса.
        with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
            _replace(self._journal, Path(tmp) / "closed")

    def _target(self, name: str) -> Path:
        root = self.path.parent.resolve()
        path = root / name
        if (not inside(root, path) or path.resolve() != path
                or path == self.path.resolve()):
            raise ManifestError(f"недопустимый путь транзакции: {name!r}")
        return path

    def stage_file(self, path: Path, contents: bytes | Path | None, *,
                   expected_sha: str | None = None, expected_previous_sha=_UNCHECKED) -> None:
        """Заменить файл при commit edit(); None восстанавливает отсутствие файла."""
        try:
            rel = Path(os.path.abspath(path)).relative_to(self.path.parent.resolve()).as_posix()
        except ValueError:
            raise ManifestError(f"путь транзакции вне проекта: {path.name!r}") from None
        self._updates[self._target(rel)] = (contents, expected_sha, expected_previous_sha)

    def _commit(self) -> None:
        if self._updates:
            self.data["file_commit"] = uuid4().hex
        payload = json.dumps(self.data, indent=2, ensure_ascii=False,
                             allow_nan=False).encode("utf-8")
        if self._updates:
            self._commit_files(payload)
        else:
            _write(self.path, payload)
        self._disk = payload
        self._updates.clear()

    def _commit_files(self, payload: bytes) -> None:
        root = self.path.parent.resolve()
        paths = {path.relative_to(root).as_posix(): data
                 for path, data in self._updates.items()}
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            staged = Path(tmp) / "transaction"
            staged.mkdir()
            for index, (name, (data, sha, _)) in enumerate(paths.items()):
                path = self._target(name)
                if path.is_file():
                    _write(staged / f"{index}.before", path)
                elif path.exists():
                    raise ManifestError(f"ожидался файл: {name}")
                if data is not None:
                    _write(staged / f"{index}.after", data, expected_sha=sha)
            for name, (_, _, previous) in paths.items():
                if previous is _UNCHECKED:
                    continue
                before = _read(self._target(name))
                actual = hashlib.sha256(before).hexdigest() if before is not None else None
                if actual != previous:
                    raise ManifestConflict(f"{name}: файл изменился, обновите данные")
            journal = {"paths": list(paths),
                       "commit_sha": hashlib.sha256(payload).hexdigest()}
            _write(staged / "journal.json", json.dumps(journal).encode("utf-8"))
            _replace(staged, self._journal)
        try:
            for index, (name, (data, _, _)) in enumerate(paths.items()):
                path = self._target(name)
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _replace(self._journal / f"{index}.after", path)
            _write(self.path, payload)
        finally:
            self._recover()

    def save(self) -> None:
        with self._lock():
            self._recover()
            if self._disk != _read(self.path):
                raise ManifestConflict("манифест изменён другим процессом, обновите данные")
            self._commit()

    @contextmanager
    def edit(self):
        """Читает последнее состояние и сохраняет все изменения под одной блокировкой."""
        with self._lock():
            self._recover()
            latest = Manifest(self.path)
            yield latest
            previous = {"items": {}} if latest._disk is None else json.loads(latest._disk)
            if latest.data != previous or latest._updates:
                latest._commit()
            self._disk, self.data = latest._disk, latest.data

    def add(self, item_id: str, kind: str) -> None:
        self.data["items"].setdefault(item_id, {
            "kind": kind, "status": "pending", "attempts": 0,
            "credits_spent": 0.0, "file": None, "job_id": None,
            "reject_reason": None, "notes": None, "reject_count": 0,
            "prompt_sent": None,
        })

    def get(self, item_id: str) -> dict:
        try:
            return self.data["items"][item_id]
        except KeyError:
            raise ManifestError(f"unknown item_id: {item_id!r}") from None

    def set_status(self, item_id: str, status: str, **fields) -> None:
        if status not in STATUSES:
            raise ManifestError(f"unknown status: {status!r}")
        unknown = set(fields) - KNOWN_FIELDS
        if unknown:
            raise ManifestError(f"unknown fields: {sorted(unknown)}")
        item = self.get(item_id)
        if status not in ALLOWED[item["status"]]:
            raise ManifestError(
                f"{item_id}: {item['status']} -> {status} is not allowed")
        if status == "rejected" and not fields.get("reject_reason"):
            raise ManifestError(f"{item_id}: rejected requires reject_reason")
        if status == "rejected":
            fields["reject_count"] = item.get("reject_count", 0) + 1
        item.update(status=status, **fields)

    def pending(self, kind: str | None = None) -> list[str]:
        return [i for i, it in self.data["items"].items()
                if it["status"] == "pending"
                and (kind is None or it["kind"] == kind)]

    def credits_total(self) -> float:
        return sum(it.get("credits_spent", 0.0) for it in self.data["items"].values())
