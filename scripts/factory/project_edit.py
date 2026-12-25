"""Бриф и жизненный цикл проекта в панели."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from time import sleep
import unicodedata
from uuid import uuid4

from factory.artifact import ArtifactError, load_artifact
from factory.genres import GenreError, load_genre
from factory.manifest import Manifest, ManifestConflict
from factory.project import (DEFAULT_PROVIDER_BY_TYPE, DEFAULT_RETENTION_MODE, FORMAT_ASPECT, LANGUAGES,
                             Project, checked_retention_mode, load_project, normalize_format, type_for,
                             unconfigured_models)
from factory.providers.local_state import LockBusy, lock_file, lock_is_held
from factory.safety import inside, is_safe_name

MAX_EPISODES = 200
MAX_DURATION_SEC = 3 * 60 * 60
ACTIVE_RUN_STATES = {"active", "cancelling", "cancel_requested"}
_TIMING_FIELDS = {"episodes", "episode_duration_sec", "duration_sec"}
_FORM_FIELDS = {"name", "theme", "genre", "format", "language", "audience",
                "visual_mode", "retention_mode"} | _TIMING_FIELDS
_STORY_FIELDS = {"theme", "genre", "format", "language", "audience", "episode_duration_sec", "duration_sec"}
_DELETE_PREFIX = ".project-delete-"
_DELETE_DIRECTORY = re.compile(r"\.project-delete-[a-z0-9_]+")
_DELETE_RETRY_DELAYS = (0.05, 0.15)
_GENERATION_BUSY = "В проекте идёт генерация. Дождитесь её окончания или остановите её."
_DRIVER_LOCK = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{32}\.batch)\.lock")
_WINDOWS_BUSY = {5, 32, 33}  # Access denied, sharing violation, lock violation.
_REPARSE_NAME_SURROGATE = 0x20000000


class BriefError(ValueError):
    """Некорректные данные формы или недоступный проект."""


def json_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def positive_int(value, field: str, limit: int) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            pass
    if type(value) is not int or not 1 <= value <= limit:
        raise BriefError(f"{field}: укажите целое число от 1 до {limit}")
    return value


def _title(raw: dict, fallback: str) -> str:
    name = raw.get("name")
    return name if isinstance(name, str) and name.strip() else fallback


def _safe_key(key) -> bool:
    return isinstance(key, str) and is_safe_name(key) and not re.search(r'[<>:"|?*\x00-\x1f]', key)


def _project_dir(root: Path, key: str) -> Path:
    if not _safe_key(key):
        raise BriefError("Недопустимый идентификатор проекта")
    directory = root / key
    brief = directory / "project.json"
    if (key.casefold().startswith(_DELETE_PREFIX) or directory.is_symlink() or directory.is_junction()
            or directory.resolve() != directory
            or directory.resolve().name != key or brief.resolve() != brief or not brief.is_file()):
        raise BriefError(f"Проект {key!r} недоступен")
    return directory


def _raw_brief(contents: bytes) -> dict:
    try:
        raw = json.loads(contents.decode("utf-8"))
    except ValueError as exc:
        raise BriefError(f"Не удалось прочитать бриф: {exc}") from None
    if not isinstance(raw, dict):
        raise BriefError("В брифе ожидается объект JSON")
    return raw


def project_names(projects_root: Path | str) -> dict[str, str]:
    """Стабильный идентификатор папки и название, видимое человеку."""
    root = Path(projects_root).resolve()
    if not root.is_dir():
        return {}
    result = {}
    for entry in sorted(root.iterdir()):
        try:
            directory = _project_dir(root, entry.name)
        except (BriefError, OSError, RuntimeError):
            continue
        try:
            result[entry.name] = _title(_raw_brief((directory / "project.json").read_bytes()), entry.name)
        except (BriefError, OSError):
            result[entry.name] = entry.name
    return result


def _name_identity(name: str) -> str:
    return unicodedata.normalize("NFC", name.strip().casefold())


def _check_name(root: Path, name: str, *, current: str | None = None) -> None:
    folded = _name_identity(name)
    for key, title in project_names(root).items():
        if key != current and folded in {_name_identity(key), _name_identity(title)}:
            raise BriefError(f"Название {name!r} уже занято")
    if current is None and (root / name).exists():
        raise BriefError(f"Каталог {name!r} уже существует")


@contextmanager
def _registry(root: Path):
    """Создание, переименование и удаление согласуют реестр имён между процессами."""
    path = root / ".projects.lock"
    if path.resolve() != path:
        raise BriefError("Блокировка списка проектов должна находиться в его каталоге")
    try:
        with lock_file(path):
            yield
    except LockBusy as exc:
        raise ManifestConflict("Список проектов занят другой операцией. Повторите попытку.") from exc


def _text(data: dict, field: str, default: str = "") -> str:
    value = data.get(field, default)
    if not isinstance(value, str):
        raise BriefError(f"{field}: укажите текст")
    return value.strip()


def _validate_fields(data: dict, knowledge_dir, previous: dict | None = None) -> tuple[dict, str]:
    name = _text(data, "name")
    original_name = (previous or {}).get("name")
    if data.get("name") == original_name and original_name is not None:
        name = original_name
    elif (not _safe_key(name) or name.startswith(".") or name.endswith(".")
          or PureWindowsPath(name).is_reserved()):
        raise BriefError("Укажите название без служебных символов и точек по краям")
    theme = _text(data, "theme")
    if not theme:
        raise BriefError("Укажите тему проекта")
    genre = _text(data, "genre")
    try:
        card = load_genre(knowledge_dir, genre)
    except GenreError as exc:
        raise BriefError(str(exc)) from None
    fmt = normalize_format(_text(data, "format"))
    if fmt not in FORMAT_ASPECT:
        raise BriefError(f"Неизвестный формат {fmt!r}")
    language = _text(data, "language", "ru")
    if language not in LANGUAGES:
        raise BriefError(f"Неизвестный язык {language!r}")
    audience = _text(data, "audience")
    ptype = type_for(card, fmt)
    if ptype == "animated_series" and not audience:
        raise BriefError("Укажите аудиторию, например «6–9» или «12+»")
    mode = _text(data, "visual_mode") or card["default_visual_mode"]
    if mode not in card["visual_modes"]:
        raise BriefError(f"Видеоряд {mode!r} недоступен для жанра {card['label']!r}")
    retention_mode = checked_retention_mode(data.get("retention_mode", DEFAULT_RETENTION_MODE))
    fields = {"name": name, "theme": theme, "genre": genre, "format": fmt,
              "language": language, "audience": audience, "visual_mode": mode, "retention_mode": retention_mode}
    timing = ({"episodes": ("Количество серий", MAX_EPISODES),
               "episode_duration_sec": ("Длительность серии", MAX_DURATION_SEC)}
              if fmt == "wide_16x9" else {"duration_sec": ("Длительность", MAX_DURATION_SEC)})
    for key, (label, limit) in timing.items():
        before = (previous or {}).get(key)
        fields[key] = (before if type(before) is int and before > 0 and data.get(key) == before
                       and type(data.get(key)) is int else positive_int(data.get(key), label, limit))
    return fields, ptype


def _load(raw: dict, knowledge_dir) -> Project:
    with tempfile.TemporaryDirectory() as temporary:
        probe = Path(temporary) / "project.json"
        probe.write_bytes(json_bytes({**raw, "_knowledge": str(knowledge_dir)}))
        return load_project(probe)


def _form(project: Project, key: str) -> dict:
    raw = project.raw
    fields = {"name": _title(raw, key), "theme": str(project.theme or "").strip(),
              "genre": project.genre, "format": project.format, "language": project.language,
              "audience": str(raw.get("audience") or "").strip(), "visual_mode": project.visual_mode,
              "retention_mode": project.retention_mode}
    duration = raw.get("duration_sec") or raw.get("episode_duration_sec")
    if project.format == "wide_16x9":
        fields.update(episodes=int(raw.get("episodes", 1)),
                      episode_duration_sec=int(raw.get("episode_duration_sec") or duration))
    else:
        fields["duration_sec"] = int(duration)
    return fields


def _snapshot(directory: Path) -> tuple[bytes, str]:
    with (directory / "project.json").open("rb") as file:
        contents = file.read()
        info = os.fstat(file.fileno())
    digest = hashlib.sha256()
    digest.update(f"{directory.name}:{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}\n".encode("utf-8"))
    digest.update(contents)
    return contents, digest.hexdigest()


def edit_form(projects_root: Path | str, key: str, knowledge_dir) -> dict:
    directory = _project_dir(Path(projects_root).resolve(), key)
    contents, revision = _snapshot(directory)
    project = _load(_raw_brief(contents), knowledge_dir)
    return {"project": key, "revision": revision, "fields": _form(project, key)}


def _deletion_target(directory: Path, key: str) -> dict:
    contents, revision = _snapshot(directory)
    try:
        title = _title(_raw_brief(contents), key)
    except BriefError:
        title = key
    return {"project": key, "revision": revision, "name": title}


def deletion_info(projects_root: Path | str, key: str, *, task_busy: bool = False) -> dict:
    directory = _project_dir(Path(projects_root).resolve(), key)
    target = _deletion_target(directory, key)
    busy = task_busy or _generation_is_active(directory)
    return {**target, "busy": busy, "reason": _GENERATION_BUSY if busy else None}


def _record(value) -> dict:
    return value if isinstance(value, dict) else {}


def _generation_attempts(directory: Path) -> list[dict]:
    path = directory / "manifest.json"
    try:
        if path.resolve() != path:
            raise BriefError("Манифест должен находиться внутри проекта")
    except RuntimeError:
        raise BriefError("Манифест должен находиться внутри проекта") from None
    try:
        data = _record(json.loads(path.read_bytes()))
    except (OSError, ValueError):
        return []  # Фоновую задачу нельзя подтвердить по недоступному манифесту.
    return [attempt for unit in _record(data.get("units")).values()
            for attempt in _record(_record(unit).get("attempts")).values()
            if isinstance(attempt, dict) and attempt.get("status") in
            ("queued", "running", "cancel_requested", "unknown")]


def _generation_lock_held(path: Path) -> bool:
    try:
        return path.resolve() == path and path.is_file() and lock_is_held(path)
    except (OSError, RuntimeError):
        return False


def _driver_is_active(directory: Path) -> bool:
    locks = directory / ".production-runs"
    try:
        return locks.resolve() == locks and any(_DRIVER_LOCK.fullmatch(path.name) and _generation_lock_held(path)
                                               for path in locks.glob("*.lock"))
    except (OSError, RuntimeError):
        return False


def _generation_is_active(directory: Path) -> bool:
    from factory import production

    if _driver_is_active(directory):
        return True
    attempts = _generation_attempts(directory)
    for attempt in attempts:
        attempt_id = attempt.get("attempt_id")
        if (isinstance(attempt_id, str) and re.fullmatch(r"[0-9a-f]{32}", attempt_id)
                and _generation_lock_held(directory / "attempt_media" / attempt_id / "dispatch.lock")):
            return True
    return production.active_provider_job(attempts) or _driver_is_active(directory)


def check_no_active_run(manifest: Manifest) -> None:
    if any(run.get("status") in ACTIVE_RUN_STATES for run in manifest.data.get("runs", {}).values()):
        raise ManifestConflict("У проекта есть незавершённый прогон. Завершите или остановите его.")


def check_idle(manifest: Manifest) -> None:
    from factory.takes import ACTIVE

    check_no_active_run(manifest)
    if any(attempt.get("status") in ACTIVE for unit in manifest.data.get("units", {}).values()
           for attempt in unit.get("attempts", {}).values()):
        raise ManifestConflict("У проекта есть незавершённые попытки. Сверьте их состояние в разделе производства.")


def _manifest(directory: Path) -> Manifest:
    for name in ("manifest.json", "manifest.json.lock", ".manifest.json.transaction"):
        path = directory / name
        if path.resolve() != path:
            raise BriefError("Манифест и его служебные файлы должны находиться внутри проекта")
    return Manifest(directory / "manifest.json")


def _brief_after(raw: dict, current: Project, fields: dict, changed: set[str], ptype: str) -> dict:
    result = {**raw, **{key: fields[key] for key in changed - _TIMING_FIELDS}}
    if changed & (_TIMING_FIELDS | {"genre", "format"}):
        count = fields.get("episodes")
        legacy_film = current.type in {"film", "animated_film"} and count == 1
        result = {key: value for key, value in result.items() if key not in _TIMING_FIELDS}
        if legacy_film:
            ptype = "animated_film" if ptype == "animated_series" else "film"
            result["duration_sec"] = fields["episode_duration_sec"]
        else:
            result.update({key: fields[key] for key in fields.keys() & _TIMING_FIELDS})
        result.update(type=ptype, format=fields["format"], genre=fields["genre"])
    old_default = DEFAULT_PROVIDER_BY_TYPE[current.type]
    new_default = DEFAULT_PROVIDER_BY_TYPE[result["type"]]
    if old_default != new_default:
        models = dict(result["models"])
        for role in ("image", "video"):
            entry = models[role]
            if isinstance(entry, str) or (entry is None and current.schema_version == 1):
                models[role] = {"model": entry, "provider": old_default}
            elif isinstance(entry, dict) and "provider" not in entry:
                models[role] = {**entry, "provider": old_default}
        result["models"] = models
    return result


def _source_documents(directory: Path, changed: set[str]) -> dict[str, str]:
    from factory.preprod import project_artifacts

    story = bool(changed & _STORY_FIELDS)
    if not story and "visual_mode" not in changed:
        return {}
    paths = list((directory / "episodes").glob("*/shots.json"))
    paths.extend((directory / "episodes").glob("*/audio.json"))
    if story:
        paths.extend(project_artifacts(directory))
        paths.append(directory / "bible" / "craft-notes.md")
        paths.extend((directory / "episodes").glob("*/fact-check.md"))
    result = {}
    for path in sorted(set(paths)):
        if not path.is_file():
            continue
        if not inside(directory, path) or path.resolve() != path:
            raise BriefError("Исходник для архива должен находиться внутри проекта")
        if path.suffix == ".md":
            try:
                artifact = load_artifact(path)
            except ArtifactError:
                pass  # В архив попадают и исходники, написанные без frontmatter.
            else:
                if not artifact.body and artifact.meta == {"kind": artifact.meta.get("kind"), "status": "draft"}:
                    continue
        with path.open("rb") as file:
            result[path.relative_to(directory).as_posix()] = hashlib.file_digest(file, "sha256").hexdigest()
    return result


def _episode_directories(directory: Path, count: int) -> None:
    paths = [directory / "episodes" / f"ep{index:02d}" for index in range(1, count + 1)]
    for path in paths:
        if path.resolve() != path or (path.exists() and not path.is_dir()):
            raise BriefError(f"Серия {path.name} должна находиться внутри проекта")
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)


def edit(projects_root: Path | str, key: str, changes: dict, revision: str,
         knowledge_dir, *, confirm_archive: str | None = None) -> dict:
    if not isinstance(changes, dict) or set(changes) - _FORM_FIELDS:
        raise BriefError("Форма содержит неизвестные поля")
    root = Path(projects_root).resolve()
    _project_dir(root, key)
    with _registry(root):
        directory = _project_dir(root, key)
        path = directory / "project.json"
        with _manifest(directory).edit() as live:
            check_idle(live)
            contents, current_revision = _snapshot(directory)
            if revision != current_revision:
                raise ManifestConflict("Бриф изменился. Откройте настройки проекта заново.")
            raw = _raw_brief(contents)
            current = _load(raw, knowledge_dir)
            before = _form(current, key)
            form = {**before, **changes}
            if form["genre"] != before["genre"] and "visual_mode" not in changes:
                form["visual_mode"] = ""
            fields, ptype = _validate_fields(form, knowledge_dir, before)
            changed = {field for field in fields if fields[field] != before.get(field)}
            response = {"project": key, "name": fields["name"], "retention_mode": fields["retention_mode"],
                        "warnings": []}
            if not changed:
                return response
            if "name" in changed:
                _check_name(root, fields["name"], current=key)
            updated = _brief_after(raw, current, fields, changed, ptype)
            _load(updated, knowledge_dir)
            sources = _source_documents(directory, changed)
            if sources:
                token = hashlib.sha256(json_bytes({"revision": revision, "fields": fields, "files": sources})).hexdigest()
                if confirm_archive != token:
                    return {**response, "review": {"files": list(sources), "confirm_archive": token}}
                archive = directory / "brief-history" / uuid4().hex[:12]
                live.stage_file(archive / "project.json", contents, expected_previous_sha=None)
                for rel, digest in sources.items():
                    source = directory / rel
                    live.stage_file(archive / rel, source, expected_sha=digest, expected_previous_sha=None)
                    live.stage_file(source, None, expected_previous_sha=digest)
                response["archive"] = archive.relative_to(directory).as_posix()
            elif confirm_archive is not None:
                raise ManifestConflict("Состав исходников изменился. Проверьте проект и сохраните снова.")
            count = int(updated.get("episodes", 1))
            if count < int(raw.get("episodes", 1)):
                response["warnings"].append("Скрытые серии сохранятся. Увеличьте число серий, чтобы открыть их снова.")
            if count > int(raw.get("episodes", 1)):
                _episode_directories(directory, count)
            live.stage_file(path, json_bytes(updated), expected_previous_sha=hashlib.sha256(contents).hexdigest())
    return response


def create(projects_root: Path | str, data: dict, knowledge_dir) -> dict:
    from factory.preprod import scaffold_project

    fields, ptype = _validate_fields(data, knowledge_dir)
    name = fields["name"]
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    brief = {**fields, "type": ptype, "schema_version": 2, "models": unconfigured_models(),
             "autonomy": "checkpoints", "bypass_permission": False, "character_profiles": {},
             "voice_profiles": {}, "voice_queue": []}
    if not brief["audience"]:
        del brief["audience"]
    if not data.get("visual_mode"):
        del brief["visual_mode"]
    _load(brief, knowledge_dir)
    with _registry(root):
        _check_name(root, name)
        with tempfile.TemporaryDirectory(prefix=".project-create-", dir=root) as staging:
            project = Path(staging) / "project"
            project.mkdir()
            (project / "project.json").write_bytes(json_bytes(brief))
            (project / "manifest.json").write_bytes(json_bytes({"schema_version": 2, "items": {}}))
            created = scaffold_project(project)
            project.rename(root / name)
    return {"project": name, "type": ptype, "genre": fields["genre"], "format": fields["format"],
            "retention_mode": fields["retention_mode"], "created": ["project.json", "manifest.json"] + created}


def _delete_link(info: os.stat_result) -> bool:
    # OneDrive cloud reparse points refer to the item itself. Junctions and
    # other name surrogates can redirect an operation to a different item.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & _REPARSE_NAME_SURROGATE)


def _check_delete_path(path: Path) -> None:
    try:
        if path.resolve(strict=True) == path:
            return
    except RuntimeError:
        pass  # Link loop.
    raise BriefError("Не удалось подтвердить границы каталога удаления.")


def _check_delete_directory(path: Path, expected: os.stat_result | None = None) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or _delete_link(info)
            or expected is not None and not os.path.samestat(info, expected)):
        raise BriefError("Каталог удаления изменился.")
    _check_delete_path(path)
    return info


def _retry_windows_delete(operation) -> None:
    for delay in _DELETE_RETRY_DELAYS:
        try:
            operation()
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in _WINDOWS_BUSY:
                raise
            sleep(delay)
    operation()


def _retry_readonly_delete(operation, path: Path, scope: Path, error: OSError) -> None:
    if (getattr(error, "winerror", None) != 5 or operation not in (os.unlink, os.rmdir)
            or not path.is_relative_to(scope)):
        raise error
    info = path.lstat()
    regular = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if (_delete_link(info) or not (regular or stat.S_ISDIR(info.st_mode))
            or not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY):
        raise error
    _check_delete_path(path)
    path.chmod(info.st_mode | stat.S_IWRITE)
    operation(path)


def delete(projects_root: Path | str, key: str, *, confirm: str, revision: str | None) -> dict:
    root = Path(projects_root).resolve()
    _project_dir(root, key)
    root_info = _check_delete_directory(root)
    with _registry(root):
        _check_delete_directory(root, root_info)
        directory = _project_dir(root, key)
        directory_info = _check_delete_directory(directory)
        current = _deletion_target(directory, key)
        if revision is not None and revision != current["revision"]:
            raise ManifestConflict("Бриф изменился. Откройте подтверждение удаления заново.")
        if confirm != current["name"]:
            raise BriefError(f"Для удаления введите полное название проекта — {current['name']!r}")

        temporary = Path(tempfile.mkdtemp(prefix=_DELETE_PREFIX, dir=root))
        if temporary.parent != root or not _DELETE_DIRECTORY.fullmatch(temporary.name):
            raise BriefError("Недопустимый путь к служебной папке удаления.")
        temporary_info = _check_delete_directory(temporary)
        target = temporary / "project"

        def check_temporary() -> None:
            _check_delete_directory(root, root_info)
            _check_delete_directory(temporary, temporary_info)

        def move_project() -> None:
            check_temporary()
            _check_delete_directory(directory, directory_info)
            if _generation_is_active(directory):
                raise ManifestConflict(_GENERATION_BUSY)
            check_temporary()
            _check_delete_directory(directory, directory_info)
            if _deletion_target(_project_dir(root, key), key)["revision"] != current["revision"]:
                raise ManifestConflict("Бриф изменился. Откройте подтверждение удаления заново.")
            if target.exists(follow_symlinks=False):
                raise BriefError("Служебная папка удаления уже занята.")
            directory.rename(target)

        def remove_temporary() -> None:
            check_temporary()
            try:
                os.rmdir(temporary)
            except PermissionError as exc:
                _retry_readonly_delete(os.rmdir, temporary, temporary, exc)

        try:
            _retry_windows_delete(move_project)
        except (OSError, ValueError):
            try:
                _retry_windows_delete(remove_temporary)
            except (OSError, BriefError):
                pass  # Preserve the failure that prevented the move.
            raise

        def check_target() -> None:
            check_temporary()
            _check_delete_directory(target, directory_info)

        def remove_readonly(operation, path, error) -> None:
            path = Path(path)
            if isinstance(error, FileNotFoundError) and path != target:
                return
            check_target()
            _retry_readonly_delete(operation, path, target, error)

        def remove_project() -> None:
            check_target()
            shutil.rmtree(target, onexc=remove_readonly)

        result = {"deleted": key, "name": current["name"]}
        try:
            _retry_windows_delete(remove_project)
            _retry_windows_delete(remove_temporary)
        except (OSError, BriefError):
            result.update(cleanup_pending=True, warning=(
                "Не удалось удалить часть файлов или папок проекта. "
                f"Служебная папка — «{temporary.name}»."
            ))
    return result
