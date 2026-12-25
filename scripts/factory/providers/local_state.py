"""Журнал локальных исполнителей. Медиа и параметры остаются на машине."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

PENDING = {"queued", "running", "cancelling"}


class StateError(ValueError):
    pass


def state_directory(provider: str) -> Path:
    default = Path.home() / ".local" / "state"
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME")
    return (Path(base) if base else default) / "ContentFactory" / provider


def private_directory(path: Path) -> Path:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.is_symlink() or (os.name != "nt" and (
            path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077)):
        raise StateError("Каталог локального исполнителя должен быть доступен только владельцу")
    return path


def read_record(path: Path) -> dict | None:
    deadline = time.monotonic() + 1
    while True:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if os.name == "nt" and time.monotonic() < deadline:
                time.sleep(0.01)
                continue
            raise StateError("Журнал локального исполнителя не читается. Проверьте его состояние") from None
        except (OSError, ValueError):
            raise StateError("Журнал локального исполнителя не читается. Проверьте его состояние") from None
    if not isinstance(record, dict):
        raise StateError("Повреждена запись локального исполнителя")
    return record


def _encoded(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def digest(value: dict) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def file_digest(path: Path) -> str:
    hash_ = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            hash_.update(chunk)
    return hash_.hexdigest()


def write_atomic(path: Path, contents: bytes | Path, *, expected_sha: str | None = None) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as attempt:
        temporary = Path(attempt.name)
        try:
            if isinstance(contents, Path):
                with contents.open("rb") as source:
                    shutil.copyfileobj(source, attempt)
            else:
                attempt.write(contents)
            attempt.flush()
            os.fsync(attempt.fileno())
            attempt.close()
            if expected_sha and file_digest(temporary) != expected_sha:
                raise StateError("Контрольная сумма результата изменилась во время копирования")
            deadline = time.monotonic() + 1
            while True:
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    # Обычный читающий дескриптор Windows может временно запретить замену.
                    if os.name != "nt" or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
        finally:
            attempt.close()
            temporary.unlink(missing_ok=True)


def write_record(path: Path, payload: dict) -> None:
    write_atomic(path, _encoded(payload))


class LockBusy(StateError):
    pass


@contextmanager
def lock_file(path: Path, timeout: float = 10, *, create: bool = True):
    """ОС освобождает блокировку при выходе процесса, в том числе аварийном."""
    deadline = time.monotonic() + timeout
    with path.open("a+b" if create else "rb") as lock:
        if os.name == "nt":
            import msvcrt

            def acquire():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockBusy("Локальный исполнитель занят другой операцией") from None
                time.sleep(0.025)
        yield  # Закрытие дескриптора снимает блокировку на обеих системах.


def lock_is_held(path: Path) -> bool:
    try:
        with lock_file(path, timeout=0, create=False):
            return False
    except LockBusy:
        return True
    except FileNotFoundError:
        return False


def attempt_key(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value):
        raise StateError("Ожидался ID попытки локального исполнителя")
    return value
