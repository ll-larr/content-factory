"""Локальные визуальные референсы проекта и их разборы."""
from __future__ import annotations

import json
import math
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from factory.manifest import Manifest, ManifestConflict, ManifestError
from factory.preprod import episode_ids
from factory.safety import inside, is_safe_name

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FILES = 4
MAX_PROMPT_CHARS = 2000
MAX_INSTRUCTIONS_CHARS = 6000
MAX_VIDEO_SECONDS = 120

_STORE = ".references"
_ID = re.compile(r"[0-9a-f]{32}")
_FRAME_NAME = re.compile(r"[0-9a-f]{32}-0[1-6]\.jpg")
_IMAGE_CODECS = {"jpeg_pipe": "mjpeg", "png_pipe": "png", "webp_pipe": "webp"}
_MAX_EDGE = 8192
_MAX_PIXELS = 32 * 1024 * 1024
_MAX_JPEG_BYTES = 4 * 1024 * 1024
_MAX_PROBE_BYTES = 4 * 1024 * 1024
_MAX_VIDEO_FRAMES = MAX_VIDEO_SECONDS * 120
_FRAMES_PER_VIDEO = 6
_IMAGE_EDGE, _VIDEO_EDGE = 1280, 896
_IMAGE_BRANDS = {b"avif", b"avis", b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
                 b"hevm", b"hevs", b"mif1", b"msf1", b"mif2", b"miaf"}
_TIME_PRECISION = 0.000002  # ffprobe округляет отдельно отметки кадров и их длительность.
_BAD_STORE = "Не удалось прочитать хранилище референсов."
_BAD_MEDIA = "Файл повреждён или его формат не поддерживается."
_BAD_PATH = "Недопустимый путь к файлу референса."


class ReferenceError(ValueError):
    pass


class ReferenceConflict(ReferenceError):
    pass


def _validate_id(ref_id: str) -> None:
    if not isinstance(ref_id, str) or not _ID.fullmatch(ref_id):
        raise ReferenceError("Недопустимый идентификатор референса.")


def _plain_path(root: Path, path: Path, *, directory: bool = False) -> bool:
    """Проверить место файла и отвергнуть ссылки, в том числе внутри проекта."""
    try:
        if not inside(root, path) or path.resolve() != path:
            raise ReferenceError(_BAD_PATH)
        info = path.lstat()
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        raise ReferenceError(_BAD_PATH) from None
    if directory:
        if not stat.S_ISDIR(info.st_mode) or path.is_junction():
            raise ReferenceError(_BAD_PATH)
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ReferenceError(_BAD_PATH)
    return True


def _frame_parts(rel: str) -> tuple[str, str]:
    parts = rel.split("/") if isinstance(rel, str) else []
    if len(parts) != 3 or parts[0] != _STORE or not _FRAME_NAME.fullmatch(parts[2]):
        raise ReferenceError(_BAD_PATH)
    _validate_id(parts[1])
    return parts[1], parts[2]


def _frame_path(root: Path, ref_id: str, rel: str) -> Path:
    owner, name = _frame_parts(rel)
    if owner != ref_id:
        raise ReferenceError(_BAD_PATH)
    return root / _STORE / owner / name


@contextmanager
def _store(root: Path, *, create: bool = False):
    """Общий lock и журнал для индекса и зарегистрированных JPEG."""
    in_store = True
    try:
        root = Path(root).resolve(strict=True)
        storage = root / _STORE
        if not _plain_path(root, storage, directory=True) and not create:
            in_store = False
            yield None
            return
        index = storage / "index.json"
        _plain_path(root, index)
        _plain_path(root, storage / "index.json.lock")
        journal = storage / ".index.json.transaction"
        if _plain_path(root, journal, directory=True):
            try:
                for entry in journal.iterdir():
                    _plain_path(root, entry)
                recovery = json.loads((journal / "journal.json").read_bytes())
            except FileNotFoundError:
                # Соседний процесс мог завершить и переместить журнал.
                pass
            else:
                for rel in recovery["paths"]:
                    _frame_parts(f"{_STORE}/{rel}")
        with Manifest(index).edit() as transaction:
            if not isinstance(transaction.data, dict) or not isinstance(transaction.data.get("items"), dict):
                raise ReferenceError(_BAD_STORE)
            in_store = False
            yield transaction
            in_store = True
    except ManifestConflict:
        if not in_store:
            raise
        raise ReferenceConflict("Референсы записывает другой процесс. Повторите действие.") from None
    except (ManifestError, OSError, UnicodeError, json.JSONDecodeError, KeyError, RuntimeError):
        if not in_store:
            raise
        raise ReferenceError(_BAD_STORE) from None


def _text(value: str, maximum: int, field: str) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ReferenceError(f"{field} должны содержать не более {maximum} символов.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ReferenceError(f"В поле «{field}» есть недопустимые символы.") from None
    return value.strip()


def validate_episode(root: Path, value: str | None) -> str | None:
    if value is not None:
        try:
            if not isinstance(value, str) or value not in episode_ids(root):
                raise ReferenceError("Такой серии нет в проекте.")
        except ReferenceError:
            raise
        except (ValueError, OSError, TypeError, AttributeError):
            raise ReferenceError("Не удалось определить серии проекта.") from None
    return value


def _optional_label(value: str | None) -> str | None:
    if value is None:
        return None
    return _text(value, 256, "Настройки модели") or None


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _valid_size(width, height, maximum: int, pixels: int) -> bool:
    return (type(width) is int and type(height) is int and 0 < width <= maximum
            and 0 < height <= maximum and width * height <= pixels)


def _record(record: dict, ref_id: str) -> dict:
    _validate_id(ref_id)
    if not isinstance(record, dict) or record.get("id") != ref_id:
        raise ReferenceError(_BAD_STORE)
    revision = record.get("revision")
    files = record.get("files")
    if (type(revision) is not int or revision < 1 or type(record.get("enabled")) is not bool
            or not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES):
        raise ReferenceError(_BAD_STORE)
    _text(record.get("instructions"), MAX_INSTRUCTIONS_CHARS, "Инструкции")
    _text(record.get("prompt"), MAX_PROMPT_CHARS, "Пояснения")
    for label in ("episode", "engine", "model", "effort"):
        _optional_label(record.get(label))
    paths = set()
    for media in files:
        if not isinstance(media, dict) or not isinstance(media.get("name"), str):
            raise ReferenceError(_BAD_STORE)
        kind, frames = media.get("kind"), media.get("frames")
        duration = media.get("duration_sec")
        if kind == "image" and duration is None:
            maximum, count = _IMAGE_EDGE, 1
        elif kind == "video" and type(duration) in (int, float) and 0 <= duration <= MAX_VIDEO_SECONDS:
            maximum, count = _VIDEO_EDGE, _FRAMES_PER_VIDEO
        else:
            raise ReferenceError(_BAD_STORE)
        if (not isinstance(frames, list) or not 1 <= len(frames) <= count
                or not _valid_size(media.get("width"), media.get("height"), maximum, maximum**2)):
            raise ReferenceError(_BAD_STORE)
        previous = -1.0
        for frame in frames:
            if not isinstance(frame, dict):
                raise ReferenceError(_BAD_STORE)
            rel, at = frame.get("path"), frame.get("at_sec")
            owner, _ = _frame_parts(rel)
            if owner != ref_id or rel in paths:
                raise ReferenceError(_BAD_PATH)
            if kind == "image":
                if at is not None:
                    raise ReferenceError(_BAD_STORE)
            else:
                if type(at) not in (int, float) or not previous < at <= duration:
                    raise ReferenceError(_BAD_STORE)
                previous = at
            paths.add(rel)
    return {field: record.get(field) for field in ("id", "revision", "prompt", "episode", "instructions",
                                                   "enabled", "engine", "model", "effort", "files")}


def _get(transaction: Manifest | None, ref_id: str, revision=None) -> dict:
    _validate_id(ref_id)
    if transaction is None or ref_id not in transaction.data["items"]:
        if revision is not None:
            raise ReferenceConflict("Референс уже удалён. Обновите список.")
        raise ReferenceError("Референс не найден.")
    record = _record(transaction.data["items"][ref_id], ref_id)
    if revision is not None and revision != record["revision"]:
        raise ReferenceConflict("Референс изменился. Обновите список и повторите действие.")
    return record


def _validate_revision(revision: int) -> None:
    if type(revision) is not int or revision < 1:
        raise ReferenceError("Укажите версию референса.")


def _save(transaction: Manifest, record: dict, **changes) -> dict:
    result = {**record, **changes, "revision": record["revision"] + 1}
    transaction.data["items"][result["id"]] = result
    return result


def list_references(root: Path) -> list[dict]:
    with _store(root) as transaction:
        if transaction is None:
            return []
        return [_record(record, ref_id) for ref_id, record in transaction.data["items"].items()]


def get_reference(root: Path, ref_id: str, *, revision: int | None = None) -> dict:
    if revision is not None:
        _validate_revision(revision)
    with _store(root) as transaction:
        return _get(transaction, ref_id, revision)


def _quicktime(data: bytes) -> bool:
    """Различить визуальные контейнеры ISO BMFF и старые MOV без ftyp."""
    if data[4:8] not in (b"ftyp", b"wide", b"mdat", b"moov", b"free", b"skip", b"pdin", b"pnot"):
        return False
    offset = 0
    movie = False
    for _ in range(32):
        if offset + 8 > len(data):
            break
        size = int.from_bytes(data[offset:offset + 4], "big")
        atom, header = data[offset + 4:offset + 8], 8
        if size == 1:
            header = 16
            size = int.from_bytes(data[offset + 8:offset + header], "big")
        size = size or len(data) - offset
        end = offset + size
        if size < header or end > len(data):
            return False
        if atom == b"ftyp":
            body = offset + header
            if not 8 <= end - body <= 4096 or (end - body) % 4:
                return False
            brands = {data[body:body + 4], *(data[i:i + 4] for i in range(body + 8, end, 4))}
            return not _IMAGE_BRANDS & brands
        movie |= atom == b"moov"
        offset = end
    return movie


def _format(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg_pipe"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        offset = 8
        while offset + 8 <= len(data):
            chunk = data[offset + 4:offset + 8]
            if chunk == b"acTL":
                raise ReferenceError("Загрузите статичное изображение или видео.")
            if chunk == b"IDAT":
                break
            offset += 12 + int.from_bytes(data[offset:offset + 4], "big")
        return "png_pipe"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X" and len(data) > 20 and data[20] & 2:
            raise ReferenceError("Загрузите статичное изображение или видео.")
        return "webp_pipe"
    if data.startswith(b"\x1a\x45\xdf\xa3") and b"\x42\x82\x84webm" in data[4:128]:
        return "matroska"
    if _quicktime(data):
        return "mov"
    raise ReferenceError("Поддерживаются JPG, PNG, WebP, MP4, MOV и WebM.")


def _run(command: list[str], work: Path, *, timeout: int, capture: bool = False) -> bytes:
    env = os.environ.copy()
    env.pop("FFREPORT", None)
    with tempfile.TemporaryFile(dir=work) as output:
        try:
            result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL,
                                    stdout=output if capture else subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=timeout, env=env,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise ReferenceError("Для загрузки референсов нужны ffmpeg и ffprobe.") from None
        except subprocess.TimeoutExpired:
            raise ReferenceError("Не удалось обработать файл за отведённое время.") from None
        if result.returncode:
            raise ReferenceError(_BAD_MEDIA)
        if capture:
            output.seek(0)
            payload = output.read(_MAX_PROBE_BYTES + 1)
            if len(payload) > _MAX_PROBE_BYTES:
                raise ReferenceError("В видео слишком много кадров.")
            return payload
    return b""


def _input(demuxer: str) -> list[str]:
    options = ["-protocol_whitelist", "file", "-threads", "2", "-max_pixels", str(_MAX_PIXELS),
               "-err_detect", "explode", "-f", demuxer]
    if demuxer == "mov":
        options += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    return options + ["-i", "upload.bin"]


def _probe(work: Path, demuxer: str, entries: str, *, timeout: int = 12) -> dict:
    payload = _run(["ffprobe", "-v", "error", "-max_alloc", "134217728", *_input(demuxer),
                    "-select_streams", "V:0", "-show_entries", entries, "-of", "json=compact=1"],
                   work, timeout=timeout, capture=True)
    try:
        return json.loads(payload)
    except (UnicodeError, json.JSONDecodeError):
        raise ReferenceError(_BAD_MEDIA) from None


def _sample(frames: list[tuple[int, float]]) -> list[tuple[int, float]]:
    if len(frames) <= _FRAMES_PER_VIDEO:
        return frames
    start, end = frames[0][1], frames[-1][1]
    selected = [0]
    for rank in range(1, _FRAMES_PER_VIDEO - 1):
        target = start + (end - start) * rank / (_FRAMES_PER_VIDEO - 1)
        stop = len(frames) - (_FRAMES_PER_VIDEO - rank) + 1
        selected.append(min(range(selected[-1] + 1, stop), key=lambda i: abs(frames[i][1] - target)))
    return [frames[index] for index in selected] + [frames[-1]]


def _timeline(work: Path, demuxer: str, stream: dict, format_duration) -> tuple[float, list]:
    reported = [_number(stream.get("duration")), _number(format_duration)]
    if any(value is not None and value > MAX_VIDEO_SECONDS + _TIME_PRECISION for value in reported):
        raise ReferenceError(f"Длительность видео ограничена {MAX_VIDEO_SECONDS} секундами.")
    decoded = _probe(work, demuxer,
                     "frame=width,height,best_effort_timestamp_time,duration_time,pkt_duration_time",
                     timeout=45).get("frames", [])
    if len(decoded) > _MAX_VIDEO_FRAMES:
        raise ReferenceError("В видео слишком много кадров.")
    frames = []
    tail = None
    for index, frame in enumerate(decoded):
        if not _valid_size(frame.get("width"), frame.get("height"), _MAX_EDGE, _MAX_PIXELS):
            raise ReferenceError("Разрешение видео слишком велико.")
        if (frame["width"], frame["height"]) != (stream["width"], stream["height"]):
            raise ReferenceError("Размер кадра меняется во время видео.")
        at = _number(frame.get("best_effort_timestamp_time"))
        if at is not None and (not frames or at > frames[-1][1]):
            frames.append((index, at))
            tail = _number(frame.get("duration_time") or frame.get("pkt_duration_time"))
    if not frames:
        raise ReferenceError("В видео нет кадров с определяемым временем.")
    start = frames[0][1]
    span = frames[-1][1] - start
    duration = span + tail if tail is not None and tail > 0 else max(span, *(d or 0 for d in reported))
    if duration > MAX_VIDEO_SECONDS + _TIME_PRECISION:
        raise ReferenceError(f"Длительность видео ограничена {MAX_VIDEO_SECONDS} секундами.")
    duration = min(MAX_VIDEO_SECONDS, round(duration, 6))
    return duration, [(index, min(duration, round(at - start, 6))) for index, at in _sample(frames)]


def _jpeg_size(path: Path, limit: int) -> tuple[int, int]:
    """Прочитать размер и проверить маркеры свежего JPEG без повторного декодирования."""
    if not 4 <= path.stat().st_size <= _MAX_JPEG_BYTES:
        raise ReferenceError(_BAD_MEDIA)
    with path.open("rb") as image:
        data = image.read(8192)
        image.seek(-2, os.SEEK_END)
        if not data.startswith(b"\xff\xd8") or image.read(2) != b"\xff\xd9":
            raise ReferenceError(_BAD_MEDIA)
    offset = 2
    while offset + 9 <= len(data) and data[offset] == 0xFF:
        length = int.from_bytes(data[offset + 2:offset + 4], "big")
        if length < 2:
            break
        if data[offset + 1] in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[offset + 5:offset + 7], "big")
            width = int.from_bytes(data[offset + 7:offset + 9], "big")
            if _valid_size(width, height, limit, limit**2):
                return width, height
            break
        if data[offset + 1] in (0xE1, 0xDA):
            break
        offset += length + 2
    raise ReferenceError(_BAD_MEDIA)


def _decode(work: Path, name: str, data: bytes, demuxer: str) -> tuple[dict, list[Path]]:
    (work / "upload.bin").write_bytes(data)
    meta = _probe(work, demuxer, "stream=index,width,height,codec_name,duration:format=duration")
    if not meta.get("streams"):
        raise ReferenceError("В файле нет изображения или видеодорожки.")
    stream = meta["streams"][0]
    if not _valid_size(stream.get("width"), stream.get("height"), _MAX_EDGE, _MAX_PIXELS):
        raise ReferenceError("Разрешение файла слишком велико или не определяется.")
    image = demuxer in _IMAGE_CODECS
    if image and stream.get("codec_name") != _IMAGE_CODECS[demuxer]:
        raise ReferenceError(_BAD_MEDIA)
    duration, frames = (None, [(0, None)]) if image else _timeline(
        work, demuxer, stream, meta.get("format", {}).get("duration"))
    limit = _IMAGE_EDGE if image else _VIDEO_EDGE
    select = "+".join(f"eq(n,{index})" for index, _ in frames)
    display_width = "iw*if(gt(sar,0),sar,1)"
    factor = f"min(1,{limit}/max(ih,{display_width}))"
    scale = f"scale='max(1,round({display_width}*{factor}))':'max(1,round(ih*{factor}))',setsar=1"
    _run(["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-xerror", "-n",
          "-max_alloc", "134217728", "-filter_threads", "1", *_input(demuxer),
          "-map", f"0:{stream['index']}", "-an", "-sn", "-dn", "-map_metadata", "-1",
          "-map_chapters", "-1", "-vf", f"select='{select}',{scale}", "-fps_mode", "passthrough",
          "-frames:v", str(len(frames)), "-c:v", "mjpeg", "-q:v", "3", "-pix_fmt", "yuvj444p",
          "-threads", "1", "-f", "image2", "output-%02d.jpg"], work, timeout=55)
    output = [work / f"output-{index:02d}.jpg" for index in range(1, len(frames) + 1)]
    if not all(path.is_file() for path in output):
        raise ReferenceError(_BAD_MEDIA)
    width, height = _jpeg_size(output[0], limit)
    if any(_jpeg_size(path, limit) != (width, height) for path in output[1:]):
        raise ReferenceError(_BAD_MEDIA)
    return {"name": name, "kind": "image" if image else "video", "width": width, "height": height,
            "duration_sec": duration, "frames": [{"at_sec": at} for _, at in frames]}, output


def _draft(record: dict, *, adding: bool = False) -> None:
    if record["instructions"].strip():
        raise ReferenceError("Файлы можно менять только в черновике референса.")
    if adding and len(record["files"]) >= MAX_FILES:
        raise ReferenceError(f"В один референс можно добавить до {MAX_FILES} файлов.")


def add_file(root: Path, name: str, data: bytes, ref_id=None, revision=None) -> dict:
    if (not isinstance(name, str) or not is_safe_name(name) or not name.strip()
            or len(name) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ReferenceError("Недопустимое имя файла.")
    _text(name, 255, "Имена файлов")
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_FILE_BYTES:
        raise ReferenceError("Размер каждого файла должен быть от 1 байта до 64 МБ.")
    demuxer = _format(data)
    root = Path(root).resolve()
    if ref_id is not None:
        _validate_revision(revision)
        with _store(root) as store:
            _draft(_get(store, ref_id, revision), adding=True)
    elif revision is not None:
        raise ReferenceError("Для нового референса версия не задаётся.")
    try:
        with tempfile.TemporaryDirectory(prefix="factory-reference-") as temporary:
            work = Path(temporary).resolve()
            if inside(root, work):
                raise ReferenceError("Временные файлы референса требуют каталог вне проекта.")
            media, sources = _decode(work, name, data, demuxer)
            with _store(root, create=True) as store:
                if ref_id is None:
                    ref_id = uuid4().hex
                    record = {"id": ref_id, "revision": 0, "prompt": "", "episode": None,
                              "instructions": "", "enabled": False, "engine": None, "model": None,
                              "effort": None, "files": []}
                else:
                    record = _get(store, ref_id, revision)
                    _draft(record, adding=True)
                directory = root / _STORE / ref_id
                _plain_path(root, directory, directory=True)
                stem = uuid4().hex
                for index, (source, frame) in enumerate(zip(sources, media["frames"], strict=True), 1):
                    target = directory / f"{stem}-{index:02d}.jpg"
                    _plain_path(root, target)
                    store.stage_file(target, source, expected_previous_sha=None)
                    frame["path"] = target.relative_to(root).as_posix()
                return _save(store, record, files=record["files"] + [media])
    except OSError:
        raise ReferenceError("Не удалось обработать или сохранить файл референса.") from None


def _paths(root: Path, record: dict) -> list[Path]:
    return [_stored_frame(root, record["id"], media, frame["path"])
            for media in record["files"] for frame in media["frames"]]


def _stored_frame(root: Path, ref_id: str, media: dict, rel: str) -> Path:
    path = _frame_path(root, ref_id, rel)
    if not _plain_path(root, path):
        raise ReferenceError("Кадр референса не найден.")
    limit = _IMAGE_EDGE if media["kind"] == "image" else _VIDEO_EDGE
    try:
        size = _jpeg_size(path, limit)
    except OSError:
        raise ReferenceError("Не удалось прочитать кадр референса.") from None
    if size != (media["width"], media["height"]):
        raise ReferenceError(_BAD_MEDIA)
    return path


def image_paths(root: Path, record: dict) -> list[Path]:
    root = Path(root).resolve()
    ref_id = record.get("id") if isinstance(record, dict) else None
    with _store(root) as store:
        current = _get(store, ref_id)
        if current["files"] != record.get("files"):
            raise ReferenceConflict("Состав файлов референса изменился. Обновите список.")
        return _paths(root, current)


def reference_media_path(root: Path, rel: str) -> Path:
    root = Path(root).resolve()
    ref_id, _ = _frame_parts(rel)
    with _store(root) as store:
        record = _get(store, ref_id)
        for media in record["files"]:
            if any(frame["path"] == rel for frame in media["frames"]):
                return _stored_frame(root, ref_id, media, rel)
    raise ReferenceError("Кадр референса не найден.")


def _remove_frames(store: Manifest, root: Path, ref_id: str, files: list[dict]) -> None:
    for media in files:
        for frame in media["frames"]:
            path = _frame_path(root, ref_id, frame["path"])
            if _plain_path(root, path):
                store.stage_file(path, None)


def remove_file(root: Path, ref_id: str, revision: int, index: int) -> dict:
    _validate_revision(revision)
    root = Path(root).resolve()
    with _store(root) as store:
        record = _get(store, ref_id, revision)
        _draft(record)
        files = record["files"][:]
        if type(index) is not int or not 0 <= index < len(files):
            raise ReferenceError("Файл референса не найден.")
        if len(files) == 1:
            raise ReferenceError("Чтобы убрать последний файл, удалите референс.")
        _remove_frames(store, root, ref_id, [files.pop(index)])
        return _save(store, record, files=files)


def delete_reference(root: Path, ref_id: str, revision: int) -> None:
    _validate_revision(revision)
    root = Path(root).resolve()
    with _store(root) as store:
        record = _get(store, ref_id, revision)
        _remove_frames(store, root, ref_id, record["files"])
        del store.data["items"][ref_id]
    try:
        (root / _STORE / ref_id).rmdir()
    except OSError:
        pass  # В каталоге могут лежать сторонние файлы.


def update_reference(root: Path, ref_id: str, revision: int, *, instructions=None,
                     enabled=None, episode=...) -> dict:
    _validate_revision(revision)
    changes = {}
    if instructions is not None:
        changes["instructions"] = _text(instructions, MAX_INSTRUCTIONS_CHARS, "Инструкции")
    if enabled is not None:
        if type(enabled) is not bool:
            raise ReferenceError("Для активности референса укажите true или false.")
        changes["enabled"] = enabled
    if episode is not ...:
        changes["episode"] = validate_episode(root, episode)
    with _store(root) as store:
        record = _get(store, ref_id, revision)
        if not changes.get("instructions", record["instructions"]).strip():
            if enabled is True:
                raise ReferenceError("Добавьте инструкции, прежде чем включать референс.")
            changes["enabled"] = False
        if changes.get("enabled", record["enabled"]):
            _paths(Path(root).resolve(), record)
        return _save(store, record, **changes)


def save_analysis(root: Path, ref_id: str, revision: int, *, instructions: str, prompt: str,
                  episode: str | None, engine: str | None, model: str | None,
                  effort: str | None = None) -> dict:
    _validate_revision(revision)
    instructions = _text(instructions, MAX_INSTRUCTIONS_CHARS, "Инструкции")
    if not instructions:
        raise ReferenceError("Разбор референса должен содержать инструкции.")
    prompt = _text(prompt, MAX_PROMPT_CHARS, "Пояснения")
    episode = validate_episode(root, episode)
    engine, model, effort = map(_optional_label, (engine, model, effort))
    with _store(root) as store:
        record = _get(store, ref_id, revision)
        _paths(Path(root).resolve(), record)
        return _save(store, record, instructions=instructions, prompt=prompt, episode=episode,
                     engine=engine, model=model, effort=effort, enabled=True)


def _active_records(root: Path, episode: str | None, store: Manifest | None) -> list[dict]:
    if store is None:
        return []
    result = []
    for ref_id, raw in store.data["items"].items():
        record = _record(raw, ref_id)
        if record["enabled"] and record["instructions"].strip() and record["episode"] in (None, episode):
            try:
                _paths(root, record)
            except ReferenceError:
                raise ReferenceError("У активного референса недоступен кадр. Проверьте файлы набора или отключите его.") from None
            result.append(record)
    return result


def active_guidance(root: Path, episode: str | None) -> list[dict]:
    root = Path(root).resolve()
    with _store(root) as store:
        return _active_records(root, episode, store)


@contextmanager
def guidance_snapshot(root: Path, episode: str | None):
    """Зафиксировать инструкции на время записи результата текстовой стадии."""
    root = Path(root).resolve()
    with _store(root, create=True) as store:
        yield _active_records(root, episode, store)
