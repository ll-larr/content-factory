"""Озвучивание принятых MP4 через реестр аудиопроцессоров WanGP."""
from __future__ import annotations

from fractions import Fraction
from importlib import import_module
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

if __package__:
    from .local_state import StateError, attempt_key, digest, file_digest, private_directory, write_atomic
    from .wangp_request import RequestError, check_result, _facts, _number
else:
    from local_state import StateError, attempt_key, digest, file_digest, private_directory, write_atomic
    from wangp_request import RequestError, check_result, _facts, _number


_RUNTIME_MODULES = {
    "mmaudio": ("postprocessing.mmaudio.mmaudio",),
    "prismaudio": ("data_utils.v2a_utils.feature_utils_288", "PrismAudio.models"),
}
_MP4_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2"
_REMUX_FORMATS = {"mp4": _MP4_FORMATS, "mov": _MP4_FORMATS, "mkv": "matroska,webm"}
_MIN_SECONDS = 1.0
_MAX_VIDEO_FRAMES = 3000  # WanGP 13.141 обрезает вход edit_remux до этого числа кадров.
_DURATION_TOLERANCE = 0.10  # Округление модели и размер пакета кодека при ремультиплексировании.


def _local(path: Path) -> bool:
    return path.is_absolute() and not str(path).startswith(("\\\\", "//"))


def _required_files(handler) -> tuple[list[tuple[str, str, int, int]], list[str]]:
    """Читает манифест выбранной конфигурации через тот же локатор, что и WanGP."""
    files, missing = [], []
    for definition in handler.query_download_defs(enabled_only=True):
        folders, groups = definition["sourceFolderList"], definition["fileList"]
        targets = definition.get("targetFolderList") or [""] * len(folders)
        for folder, names, target in zip(folders, groups, targets, strict=True):
            if not names:
                raise ValueError("Не указан обязательный файл аудиопроцессора")
            for name in names:
                relative = Path(target or "") / folder / name
                if relative.anchor or ".." in relative.parts:
                    raise ValueError("Некорректный путь к компоненту аудиопроцессора")
                located = handler.files_locator.locate_file(relative.as_posix(), error_if_none=False)
                path = Path(located).absolute() if located is not None else None
                if path is not None and _local(path):
                    path = path.resolve()
                if path is None or not _local(path) or not path.is_file() or not os.access(path, os.R_OK):
                    missing.append(relative.as_posix())
                    continue
                stat = path.stat()
                if stat.st_size == 0:
                    missing.append(relative.as_posix())
                    continue
                files.append((relative.as_posix(), str(path), stat.st_size, stat.st_mtime_ns))
    if not files and not missing:
        raise ValueError("Не удалось получить список обязательных файлов аудиопроцессора")
    return files, missing


def _readiness(session, registry, model: str, meta: dict) -> tuple[str, str, dict]:
    handler = meta["handler"]
    soundtrack = getattr(registry, "AUDIO_PROCESSOR_TYPE_SOUNDTRACK", None)
    types = meta.get("types")
    if (not callable(getattr(session, "submit_audio_remux", None)) or soundtrack != "soundtrack"
            or not isinstance(types, (list, tuple)) or soundtrack not in types
            or meta.get("needs_prompt") is not True or meta.get("needs_audio_source") is not False):
        return "unsupported", "Текущий Python API WanGP не подтверждает озвучивание видео этим методом", {}
    try:
        if not registry.handler_enabled(handler):
            return "unavailable", "Аудиопроцессор отключён в конфигурации WanGP", {}
        config = handler.server_config
        container = config.get("video_container", "mp4")
        if container not in _REMUX_FORMATS:
            return "unsupported", "Формат вывода WanGP не подходит для получения WAV из озвученного видео", {}
        files, missing = _required_files(handler)
        if missing:
            detail = ", ".join(missing[:2])
            if len(missing) > 2:
                detail += f" и ещё {len(missing) - 2}"
            return "partial" if files else "missing", f"Не установлены компоненты {model} — {detail}", {}
        if any(shutil.which(tool) is None for tool in ("ffmpeg", "ffprobe")):
            return "unavailable", "Для проверки MP4 и сохранения WAV нужны локальные ffmpeg и ffprobe", {}
        if reason := registry.validate_method(model, soundtrack, duration=_MIN_SECONDS):
            return "unavailable", str(reason), {}
        for module in _RUNTIME_MODULES[model]:
            import_module(module)  # Импорт зависимостей. Процессор и веса не загружаются.
        installation_sha = digest({"files": files, "processor": handler.config(), "video_container": container,
                                   "audio_output_codec": config.get("audio_output_codec"),
                                   "audio_profile": config.get("audio_profile")})
    except (AttributeError, ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return "unavailable", "Не удалось проверить локальные файлы и зависимости аудиопроцессора WanGP", {}
    return "available", "", {"video_container": container, "installation_sha": installation_sha}


def _processor(session, model: str) -> tuple[dict | None, dict]:
    if model not in _RUNTIME_MODULES:
        return None, {}
    try:
        registry = import_module("postprocessing.audio_processors")
        meta = registry.method_metadata(model)
    except (ImportError, AttributeError, LookupError, NotImplementedError, ValueError):
        return None, {}  # В старой установке реестр или метод может отсутствовать.
    if not isinstance(meta, dict) or meta.get("handler") is None:
        return None, {}
    status, reason, installation = _readiness(session, registry, model, meta)
    try:
        name = meta["handler"].query_audio_processor_def().get("name")
    except (AttributeError, KeyError, NotImplementedError):
        name = None
    name = name or meta.get("label") or model
    return {"model": model, "provider": "wangp", "name": name, "roles": ["foley"],
            "available": status == "available", "availability_status": status, "reason": reason,
            "capabilities": {"supports_video_input": True, "supports_lora": False, "output_format": "wav",
                             "requires_prompt": True, "min_duration_s": _MIN_SECONDS}}, installation


def discover(session, *, version: str) -> list[dict]:
    """Возвращает зарегистрированные MMAudio и PrismAudio с их локальной доступностью."""
    return [{**row, "version": version} for model in _RUNTIME_MODULES
            if (row := _processor(session, model)[0]) is not None]


def _require_installation(session, model: str) -> dict:
    row, installation = _processor(session, model)
    if row is None:
        raise RequestError("Выбранный аудиопроцессор для фоли отсутствует в установленном WanGP")
    if not row["available"]:
        raise RequestError(f"WanGP/{model}: {row['reason']}")
    return installation


def _prompt(value) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise RequestError("Укажите подсказку для озвучивания видео")
    return value


def _source(value) -> Path:
    if isinstance(value, str) and "\x00" not in value:
        path = Path(value)
        if _local(path) and path.suffix.lower() == ".mp4":
            try:
                path = path.resolve()
                if _local(path) and path.suffix.lower() == ".mp4" and path.is_file():
                    return path
            except (OSError, RuntimeError):
                pass
    raise RequestError("Для фоли требуется принятый локальный MP4")


def _video_duration(source: Path) -> float:
    facts = _facts(source, "video")
    try:
        duration = float(facts["duration"])  # Нативный remux использует длительность видеопотока.
        fps = float(Fraction(facts["avg_frame_rate"]))
        count = facts.get("nb_frames")
        frames = round(duration * fps) if count in (None, "N/A") else int(count)
        if not math.isfinite(duration) or duration <= 0 or not math.isfinite(fps) or fps <= 0 or frames <= 0:
            raise ValueError
        if facts.get("disposition", {}).get("attached_pic"):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        raise RequestError("Не удалось подтвердить длительность и частоту кадров исходного MP4 для фоли") from None
    if duration < _MIN_SECONDS or frames < round(fps):
        raise RequestError("Для фоли нужен MP4 длительностью не менее 1 секунды")
    if frames > _MAX_VIDEO_FRAMES:
        raise RequestError(f"WanGP сокращает озвучивание до {_MAX_VIDEO_FRAMES} кадров. Разделите исходное видео")
    return duration


def prepare(session, unit: dict, attempt_id: str, *, version: str) -> dict:
    attempt_key(attempt_id)
    model = unit.get("model")
    if unit.get("role") != "foley" or not isinstance(model, str) or not model:
        raise RequestError("Выберите аудиопроцессор WanGP для фоли")
    if unit.get("version") not in (None, version):
        raise RequestError("Версия WanGP изменилась. Обновите выбор аудиопроцессора для фоли")
    params = unit.get("params")
    if not isinstance(params, dict):
        raise RequestError("Для фоли передайте исходное видео и подсказку")
    prompt = _prompt(params.get("prompt"))
    installation = _require_installation(session, model)
    raw = params.get("video")
    pending = unit.get("pending_media")
    source, sha = None, None
    if (raw is None and attempt_id == "preflight" and isinstance(pending, dict)
            and type(pending.get("video")) is int and pending["video"] == 1):
        duration = params.get("duration")
        if duration is not None and (not _number(duration) or duration < _MIN_SECONDS):
            raise RequestError("Запланируйте для фоли видео длительностью не менее 1 секунды")
    else:
        source = _source(raw)
        duration = _video_duration(source)
        sha = file_digest(source)
    settings = {**installation, "video_source": str(source) if source is not None else None,
                "video_sha256": sha, "postprocess_audio": model, "postprocess_audio_prompt": prompt}
    constraints = {"extension": ".wav"}
    if duration is not None:
        constraints.update(min_duration_s=duration - _DURATION_TOLERANCE,
                           max_duration_s=duration + _DURATION_TOLERANCE)
    return {"settings": settings, "media_constraints": constraints, "version": version,
            "request_sha": digest({"runtime": version, "attempt": attempt_id, "request": settings,
                                   "constraints": constraints})}


def _sandbox_directory(state: Path, name: str) -> Path:
    root = state.resolve()
    folder = root / name
    if not _local(root) or folder.resolve() != folder:
        raise RequestError("Рабочий каталог фоли должен находиться внутри локального каталога WanGP")
    return folder


def cleanup_input(state: Path, attempt_id: str) -> None:
    folder = _sandbox_directory(state, "foley")
    (folder / f"cf-{attempt_key(attempt_id)}_post.mp4").unlink(missing_ok=True)


def submit(session, settings: dict, *, callbacks, state: Path, attempt_id: str):
    attempt = attempt_key(attempt_id)
    sha = settings.get("video_sha256")
    model = settings.get("postprocess_audio")
    if (attempt == "preflight" or not isinstance(model, str) or not isinstance(sha, str)
            or not re.fullmatch(r"[a-f0-9]{64}", sha)):
        raise RequestError("Сначала подготовьте запрос фоли с принятым MP4")
    source = _source(settings.get("video_source"))
    prompt = _prompt(settings.get("postprocess_audio_prompt"))
    media = private_directory(_sandbox_directory(state, "media"))
    inputs = private_directory(_sandbox_directory(state, "foley"))
    # edit_remux игнорирует output_filename и формирует имя из basename входа.
    # Имя с _post не получает дополнительный суффикс ни при каком пути к рабочему каталогу.
    stem = f"cf-{attempt}_post"
    staged = inputs / f"{stem}.mp4"
    candidates = [staged, media / f"cf-{attempt}.wav", *(media / f"{stem}.{ext}" for ext in _REMUX_FORMATS)]
    if any(os.path.lexists(path) for path in candidates):
        raise RequestError("В рабочем каталоге уже есть файлы этой попытки фоли")
    try:
        write_atomic(staged, source, expected_sha=sha)
    except StateError as exc:
        raise RequestError("Исходное видео изменилось после подготовки фоли") from exc
    installation = _require_installation(session, model)
    if any(settings.get(key) != value for key, value in installation.items()):
        raise RequestError("Локальная конфигурация аудиопроцессора изменилась. Подготовьте новый запрос")
    return session.submit_audio_remux(
        str(staged), postprocess_audio=model, postprocess_audio_prompt=prompt, repeat_generation=1,
        client_id=f"cf-{attempt}", callbacks=callbacks,
        api_options={"suppress_source_audio": True, "suppress_metadata_images": True, "return_side_files": False},
    )


def stage_result(state: Path, attempt_id: str, files, prepared: dict) -> Path:
    """Сохраняет дорожку исключительно из единственного файла, подтверждённого API."""
    attempt = attempt_key(attempt_id)
    media = _sandbox_directory(state, "media")
    container = prepared["settings"]["video_container"]
    constraints = prepared["media_constraints"]
    source = media / f"cf-{attempt}_post.{container}"
    if (attempt == "preflight" or container not in _REMUX_FORMATS or constraints.get("extension") != ".wav"
            or not isinstance(files, (list, tuple)) or len(files) != 1 or not isinstance(files[0], (str, Path))
            or Path(files[0]) != source or source.is_symlink() or not source.is_file()):
        raise RequestError("Выходное видео WanGP не подтверждено для этой попытки фоли")
    output = media / f"cf-{attempt}.wav"
    if os.path.lexists(output):
        raise RequestError("В рабочем каталоге уже есть WAV этой попытки фоли")
    with TemporaryDirectory(prefix=".foley-", dir=media) as folder:
        temporary = Path(folder) / "audio.wav"
        try:
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror", "-n",
                            "-protocol_whitelist", "file", "-format_whitelist", _REMUX_FORMATS[container],
                            "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
                            "-c:a", "pcm_s16le", "-f", "wav", str(temporary)],
                           capture_output=True, check=True, timeout=120)
        except FileNotFoundError:
            raise RequestError("Для сохранения WAV установите локальный ffmpeg") from None
        except (OSError, subprocess.SubprocessError):
            raise RequestError("Не удалось извлечь звуковую дорожку из подтверждённого видео WanGP") from None
        check_result(temporary, constraints)
        write_atomic(output, temporary)
    try:
        source.unlink()
    except OSError:
        pass  # WAV уже записан, а исходник находится в отдельном каталоге.
    return output
