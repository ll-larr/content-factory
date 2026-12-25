"""Ручная дорожка v2, её медиа и локальные задачи панели."""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from factory import references, takes
from factory.ffmpeg_tools import FfmpegError, run_ffmpeg
from factory.manifest import Manifest, ManifestConflict
from factory.preprod import episode_ids
from factory.production import _safe
from factory.project import resolution_presets
from factory.providers.base import ProviderError
from factory.providers.local_state import (LockBusy, StateError, digest, file_digest, lock_file,
                                           read_record, write_atomic, write_record)
from factory.providers.wangp import WanGPProvider
from factory.safety import inside, is_safe_name


MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_PROMPT_CHARS = 2000
MAX_CLIPS = 80
MAX_CLIP_TICKS = 1200
MAX_TOTAL_TICKS = 18000
FPS = 30
DEFAULT_TICKS = 30
_STORE = ".timeline"
_ID = re.compile(r"[a-f0-9]{32}")
_SHA = re.compile(r"[a-f0-9]{64}")
_WORKER = Path(__file__).resolve().parents[1] / "timeline_worker.py"
_BAD_STORE = "Не удалось прочитать дорожку серии."


class TimelineError(ValueError):
    pass


class TimelineConflict(ManifestConflict):
    pass


def _matches(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _text(value, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise TimelineError(f"{label} должно содержать от 1 до {limit} символов.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise TimelineError(f"Поле «{label}» содержит недопустимые символы.") from None
    if "\x00" in value:
        raise TimelineError(f"Поле «{label}» содержит недопустимые символы.")
    return value.strip()


def _ticks(value) -> int:
    if type(value) not in (int, float):
        raise TimelineError("Укажите длительность кадра от 0,1 до 120 с.")
    if not 0.1 <= value <= MAX_CLIP_TICKS / 10:
        raise TimelineError("Укажите длительность кадра от 0,1 до 120 с.")
    ticks = Decimal(str(value)) * 10
    if ticks != ticks.to_integral_value():
        raise TimelineError("Задайте длительность с шагом в 0,1 с.")
    return int(ticks)


def _clip(clips: list[dict], clip_id) -> dict:
    row = next((row for row in clips if row["id"] == clip_id), None)
    if row is None:
        raise TimelineError("Кадр отсутствует на дорожке.")
    return row


def _validate_length(clips: list[dict]) -> None:
    if len(clips) > MAX_CLIPS:
        raise TimelineError(f"На дорожку можно добавить до {MAX_CLIPS} кадров.")
    if sum(row["ticks"] for row in clips) > MAX_TOTAL_TICKS:
        raise TimelineError("Дорожка может длиться до 30 минут.")


def _regular(root: Path, path: Path, *, directory: bool = False) -> bool:
    try:
        return references._plain_path(root, path, directory=directory)
    except references.ReferenceError:
        raise TimelineError("Недопустимый путь к материалам дорожки.") from None


def private_media(root: Path, relative: str) -> bool:
    """Индекс и черновые файлы не становятся доступны через общий /media."""
    root = root.resolve()
    lexical = PureWindowsPath(relative).parts
    try:
        path = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError):
        return True
    resolved = path.relative_to(root).parts if path.is_relative_to(root) else ()
    return any(parts and parts[0].partition(":")[0].rstrip(" .").casefold() == _STORE
               for parts in (lexical, resolved))


def _format(project) -> dict:
    aspect = project.aspect
    x, y = map(int, aspect.split(":"))
    if project.resolution in resolution_presets(2):
        length = int(project.resolution.removesuffix("p"))
        factor = length // min(x, y)
    else:
        short, long = sorted(map(int, project.resolution.split("x")))
        factor = min(short // min(x, y), long // max(x, y))
    # Чётные размеры нужны для H.264 yuv420p. Сохраняем точное соотношение сторон.
    factor = min(factor, 240) // 2 * 2
    return {"aspect": aspect, "width": x * factor, "height": y * factor, "fps": FPS}


def _asset_record(row) -> bool:
    return (isinstance(row, dict) and _matches(_ID, row.get("id"))
            and _matches(_SHA, row.get("sha256")) and type(row.get("size")) is int
            and row["size"] > 0 and type(row.get("mtime")) is int)


class Timeline:
    """Один индекс на серию. Файлы получают новые ID, индекс меняется атомарно."""

    def __init__(self, root: Path, episode: str):
        self.root = Path(root).resolve(strict=True)
        self.manifest = Manifest(self.root / "manifest.json")
        if not takes.is_versioned(self.manifest):
            raise TimelineError("Ручной монтаж доступен для проектов версии 2.")
        if (not isinstance(episode, str) or not re.fullmatch(r"ep[0-9]{2,}", episode)
                or episode not in episode_ids(self.root)):
            raise TimelineError("Такой серии нет в проекте.")
        self.episode = episode
        self._project = takes.load_episode_project(self.root, self.episode, self.manifest)
        self.storage = self.root / _STORE / episode
        self.index = self.storage / "index.json"
        self.lock = self.storage / "index.lock"

    def project(self):
        return self._project

    def read(self) -> dict:
        if (_regular(self.root, self.storage.parent, directory=True)
                and _regular(self.root, self.storage, directory=True) and _regular(self.root, self.index)):
            try:
                data = read_record(self.index)
            except StateError:
                raise TimelineError(_BAD_STORE) from None
            if data is not None:
                self._validate(data)
                return data
        return {"version": 1, "revision": 0, "clips": [], "build": None}

    @staticmethod
    def _validate(data: dict) -> None:
        revision, clips, build = data.get("revision"), data.get("clips"), data.get("build")
        if (data.get("version") != 1 or type(revision) is not int or revision < 0
                or not isinstance(clips, list) or len(clips) > MAX_CLIPS):
            raise TimelineError(_BAD_STORE)
        for clip in clips:
            if (not isinstance(clip, dict) or not _matches(_ID, clip.get("id"))
                    or clip.get("kind") not in ("prompt", "import", "source")
                    or not isinstance(clip.get("label"), str) or not isinstance(clip.get("prompt"), str)
                    or type(clip.get("ticks")) is not int or not 1 <= clip["ticks"] <= MAX_CLIP_TICKS
                    or (clip.get("asset") is not None and not _asset_record(clip["asset"]))):
                raise TimelineError(_BAD_STORE)
        if len({clip["id"] for clip in clips}) != len(clips):
            raise TimelineError(_BAD_STORE)
        _validate_length(clips)
        if build is not None and (not isinstance(build, dict) or not _asset_record(build.get("asset"))
                                  or not {"revision", "format", "duration_sec", "created_at"} <= build.keys()):
            raise TimelineError(_BAD_STORE)

    @contextmanager
    def edit(self, revision):
        if type(revision) is not int or revision < 0:
            raise TimelineError("Укажите версию дорожки.")
        _regular(self.root, self.storage.parent, directory=True)
        _regular(self.root, self.storage, directory=True)
        self.storage.mkdir(parents=True, exist_ok=True)
        _regular(self.root, self.lock)
        try:
            with lock_file(self.lock):
                data = self.read()
                self.check_revision(data, revision)
                yield data
        except LockBusy:
            raise TimelineConflict("Дорожка занята. Повторите действие.") from None

    @staticmethod
    def check_revision(data, revision) -> None:
        if type(revision) is not int or revision < 0:
            raise TimelineError("Укажите версию дорожки.")
        if data["revision"] != revision:
            raise TimelineConflict("Дорожка изменилась. Обновите её и повторите действие.")

    def save(self, data: dict, *, source: Path | None = None, asset: dict | None = None,
             suffix: str = ".png") -> None:
        self._validate(data)
        target = None
        published = False
        try:
            if source is not None:
                target = self.storage / f"{asset['id']}{suffix}"
                if _regular(self.root, target):
                    raise TimelineConflict("Этот медиафайл уже сохранён.")
                write_atomic(target, source, expected_sha=asset["sha256"])
                published = True
                asset["mtime"] = target.stat().st_mtime_ns
            write_record(self.index, data)
        except (OSError, StateError):
            if published:
                target.unlink(missing_ok=True)
            raise TimelineError("Не удалось записать дорожку на диск.") from None

    def asset_path(self, asset: dict | None, suffix: str) -> Path | None:
        if not _asset_record(asset):
            return None
        file = self.storage / f"{asset['id']}{suffix}"
        if not _regular(self.root, file):
            return None
        info = file.stat()
        return file if (info.st_size, info.st_mtime_ns) == (asset["size"], asset["mtime"]) else None

    def view(self, data: dict | None = None) -> dict:
        data = self.read() if data is None else data
        project = self.project()
        video_format = _format(project)
        clips = [{"id": row["id"], "kind": row["kind"], "label": row["label"], "prompt": row["prompt"],
                  "duration_sec": row["ticks"] / 10, "model": row.get("model"),
                  "image_id": row["asset"]["id"] if self.asset_path(row.get("asset"), ".png") else None}
                 for row in data["clips"]]
        ready_count = sum(bool(clip["image_id"]) for clip in clips)
        build = data.get("build")
        result = None
        if build and self.asset_path(build["asset"], ".mp4"):
            result = {key: build[key] for key in ("created_at", "format", "duration_sec")}
            result.update(id=build["asset"]["id"], fresh=build["revision"] == data["revision"]
                          and build["format"] == video_format and ready_count == len(clips))
        return {"revision": data["revision"], "clips": clips, "build": result, "format": video_format,
                "ready_count": ready_count, "duration_sec": sum(row["ticks"] for row in data["clips"]) / 10,
                "project_model": {"provider": project.image_provider, "model": project.image_model}}

    def sources(self) -> list[dict]:
        prefix = f"{self.episode}/storyboard/"
        units, items = (self.manifest.data.get(key, {}) for key in ("units", "items"))
        frames = []
        for item_id in sorted(units.keys() | items.keys()):
            if not isinstance(item_id, str) or not item_id.startswith(prefix):
                continue
            frame = item_id.removeprefix(prefix)
            if not is_safe_name(frame) or ":" in frame:
                continue
            row = takes.selected_item(self.manifest, item_id, episode=self.episode)
            if not row and item_id in units:
                candidates = takes.list_candidates(self.manifest, item_id, episode=self.episode)
                row = candidates[-1] if candidates else None
            if not row and (legacy := items.get(item_id, {})).get("status") == "generated":
                source = takes._legacy_source(self.root, item_id, legacy)
                if source and source.stat().st_size <= MAX_FILE_BYTES:
                    row = {"file": str(source), "sha256": file_digest(source)}
            if not row:
                continue
            path = Path(row["file"])
            if (not inside(self.root, path) or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
                    or path.stat().st_size > MAX_FILE_BYTES):
                continue
            frames.append({"id": item_id, "label": f"Кадр {frame}",
                           "file": path.resolve().relative_to(self.root).as_posix(), "sha256": row["sha256"]})
        return frames

    def edit_clips(self, options: dict) -> dict:
        action, clip_id = options.get("action"), options.get("clip_id")
        with self.edit(options.get("revision")) as data:
            clips = data["clips"]
            if action == "add":
                label = _text(options.get("prompt"), "Описание кадра", MAX_PROMPT_CHARS)
                clips.append(_new_clip("prompt", label, prompt=label))
            else:
                clip = _clip(clips, clip_id)
                if action == "remove":
                    clips.remove(clip)
                elif action == "move":
                    target = options.get("before_id")
                    if target == clip_id:
                        return self.view(data)
                    clips.remove(clip)
                    index = len(clips) if target is None else clips.index(_clip(clips, target))
                    clips.insert(index, clip)
                elif action == "edit":
                    before = clip.copy()
                    clip["ticks"] = _ticks(options.get("duration_sec", clip["ticks"] / 10))
                    if "prompt" in options:
                        if clip["kind"] != "prompt":
                            raise TimelineError("Описание меняется у кадров, созданных по запросу.")
                        prompt = _text(options["prompt"], "Описание кадра", MAX_PROMPT_CHARS)
                        if prompt != clip["prompt"]:
                            clip.update(prompt=prompt, label=prompt, asset=None, model=None)
                    if clip == before:
                        return self.view(data)
            data["revision"] += 1
            self.save(data)
        return self.view(data)

    def upload(self, name, contents: bytes, revision, *, kind: str = "import", clip_id=None) -> dict:
        name = _text(name, "Имя файла", 255)
        if not is_safe_name(name) or any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise TimelineError("Недопустимое имя файла.")
        previous = self.read()
        self.check_revision(previous, revision)
        if clip_id is not None:
            _clip(previous["clips"], clip_id)
        with tempfile.TemporaryDirectory(prefix="factory-timeline-image-") as temporary:
            output = normalize_image(contents, Path(temporary))
            asset = _asset(output)
            with self.edit(revision) as data:
                if clip_id is None:
                    data["clips"].append(_new_clip(kind, name, asset=asset))
                else:
                    clip = _clip(data["clips"], clip_id)
                    clip.update(asset=asset, model=None)
                    if clip["kind"] != "prompt":
                        clip.update(kind=kind, label=name)
                data["revision"] += 1
                self.save(data, source=output, asset=asset)
        return self.view(data)

    def use_source(self, options: dict) -> dict:
        source = next((row for row in self.sources() if row["id"] == options.get("source_id")), None)
        if not source or source["sha256"] != options.get("source_sha"):
            raise TimelineConflict("Кадр проекта изменился. Обновите список кадров.")
        with (self.root / source["file"]).open("rb") as file:
            contents = file.read(MAX_FILE_BYTES + 1)
        if hashlib.sha256(contents).hexdigest() != source["sha256"]:
            raise TimelineConflict("Кадр проекта изменился. Обновите список кадров.")
        return self.upload(source["label"], contents, options.get("revision"), kind="source",
                           clip_id=options.get("clip_id"))

    def media(self, kind, asset_id) -> tuple[Path, str]:
        if kind == "automatic":
            return self.automatic_media(asset_id), "video/mp4"
        if not _matches(_ID, asset_id):
            raise FileNotFoundError("Медиафайл дорожки недоступен.")
        data = self.read()
        if kind == "frame":
            assets = (row.get("asset") for row in data["clips"])
            suffix, mime = ".png", "image/png"
        elif kind == "build":
            assets = ((data.get("build") or {}).get("asset"),)
            suffix, mime = ".mp4", "video/mp4"
        else:
            raise FileNotFoundError("Медиафайл дорожки недоступен.")
        for asset in assets:
            if asset and asset["id"] == asset_id and (path := self.asset_path(asset, suffix)):
                return path, mime
        raise FileNotFoundError("Медиафайл дорожки недоступен.")

    def automatic_media(self, build_id) -> Path:
        from factory.montage import final_path

        if build_id in ("legacy-wide", "legacy-short"):
            aspect = "9x16" if build_id == "legacy-short" else "16x9"
            path = final_path(self.root / "episodes" / self.episode, aspect)
        elif _matches(_ID, build_id):
            record = next((row for row in takes.list_builds(self.root, self.episode)
                           if row["build_id"] == build_id), None)
            path = self.root / record["file"] if record else None
        else:
            path = None
        path = path.resolve() if path is not None else None
        if (path is not None and path.suffix.lower() == ".mp4" and inside(self.root, path)
                and not private_media(self.root, path.relative_to(self.root).as_posix())
                and path.is_file() and path.stat().st_size):
            return path
        raise FileNotFoundError("Видео серии недоступно.")


def _new_clip(kind: str, label: str, *, prompt: str = "", asset: dict | None = None) -> dict:
    return {"id": uuid4().hex, "kind": kind, "label": label, "prompt": prompt,
            "ticks": DEFAULT_TICKS, "asset": asset}


def _asset(path: Path) -> dict:
    info = path.stat()
    return {"id": uuid4().hex, "sha256": file_digest(path), "size": info.st_size, "mtime": info.st_mtime_ns}


def normalize_image(contents: bytes, work: Path) -> Path:
    if not 0 < len(contents) <= MAX_FILE_BYTES:
        raise TimelineError("Каждое изображение должно занимать до 32 МБ.")
    try:
        demuxer = references._format(contents)
    except references.ReferenceError:
        raise TimelineError("Загрузите статичное изображение PNG, JPEG или WebP.") from None
    if demuxer not in references._IMAGE_CODECS:
        raise TimelineError("Загрузите статичное изображение PNG, JPEG или WebP.")
    upload, output = work / "upload.bin", work / "frame.png"
    upload.write_bytes(contents)
    try:
        meta = references._probe(work, demuxer, "stream=width,height,codec_name")
        stream = next(iter(meta.get("streams", [])), {})
        if (stream.get("codec_name") != references._IMAGE_CODECS[demuxer]
                or not references._valid_size(stream.get("width"), stream.get("height"),
                                               references._MAX_EDGE, references._MAX_PIXELS)):
            raise TimelineError("Разрешение изображения слишком велико или не определяется.")
        input_options = [*references._input(demuxer)[:-1], str(upload)]
        scale = "scale='min(3840,iw)':'min(3840,ih)':force_original_aspect_ratio=decrease,setsar=1"
        run_ffmpeg(["-nostdin", "-xerror", "-max_alloc", "134217728", "-filter_threads", "1",
                    *input_options, "-map", "0:V:0", "-an", "-sn", "-dn", "-map_metadata", "-1",
                    "-map_chapters", "-1", "-frames:v", "1", "-vf", scale, "-pix_fmt", "rgba",
                    "-c:v", "png", "-threads", "1", "-f", "image2", "-update", "1", str(output)])
    except (references.ReferenceError, FfmpegError):
        raise TimelineError("Не удалось открыть изображение. Проверьте файл и наличие ffmpeg и ffprobe.") from None
    if not output.is_file() or not 0 < output.stat().st_size <= MAX_FILE_BYTES:
        raise TimelineError("Не удалось сохранить кадр в пределах 32 МБ.")
    return output


def local_models() -> dict:
    try:
        provider = WanGPProvider()
        status = provider.worker_status().get("status")
        if status != "idle":
            message = ("WanGP занят. Обновите модели после завершения задания." if status == "busy" else
                       "Откройте «Модели» и запустите WanGP для генерации кадров.")
            return {"models": [], "message": message}
        models = [{"id": row["model"], "name": _safe(row.get("name") or row["model"]),
                   "available": row.get("available") is True} for row in provider.list_models()
                  if "image" in row.get("roles", []) and isinstance(row.get("model"), str)]
        return {"models": models, "message": "" if any(row["available"] for row in models) else
                "Установите веса подходящей модели изображений в WanGP и обновите список."}
    except (ProviderError, StateError, OSError) as exc:
        return {"models": [], "message": _safe(exc)}


def _snapshot(timeline: Timeline, data: dict, project) -> dict:
    video_format = _format(project)
    if min(video_format["width"], video_format["height"]) < 18:
        raise TimelineError("Выберите большее разрешение в настройках проекта.")
    if not data["clips"]:
        raise TimelineError("Добавьте на дорожку хотя бы один кадр.")
    rows = []
    for row in data["clips"]:
        asset = row.get("asset")
        file = timeline.asset_path(asset, ".png")
        if not file:
            raise TimelineError("Для сборки нужны изображения у всех кадров дорожки.")
        rows.append({"path": str(file), "sha256": asset["sha256"], "ticks": row["ticks"]})
    return {"clips": rows, "format": video_format, "duration_sec": sum(row["ticks"] for row in rows) / 10}


def _generation_unit(timeline: Timeline, data: dict, project, options: dict) -> dict:
    clip = _clip(data["clips"], options.get("clip_id"))
    if clip["kind"] != "prompt":
        raise TimelineError("Создайте кадр с описанием для генерации.")
    model = _text(options.get("model"), "Название модели WanGP", 200)
    params = {"prompt": clip["prompt"], "aspect_ratio": project.aspect, "resolution": project.resolution}
    return {"item_id": f"{timeline.episode}/timeline/{clip['id']}", "kind": "image", "role": "image",
            "model": model, "input_sha": digest(params), "params": params}


def start_task(runner, timeline: Timeline, options: dict) -> dict:
    action, revision = options["action"], options.get("revision")
    data = timeline.read()
    timeline.check_revision(data, revision)
    project = timeline.project()
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise TimelineError("Для ручного монтажа установите ffmpeg и ffprobe.")
    job = {"action": action, "attempt": uuid4().hex}
    if action == "build":
        job.update(_snapshot(timeline, data, project))
        output_name, stage = "video.mp4", "Сборка видео с дорожки"
    else:
        job["unit"] = _generation_unit(timeline, data, project, options)
        output_name, stage = "frame.png", "Генерация кадра на дорожке"
    temporary = tempfile.TemporaryDirectory(prefix="factory-timeline-job-")
    work = Path(temporary.name)

    def finalize(success: bool) -> str | None:
        try:
            if not success:
                if action == "generate":
                    try:
                        provider = WanGPProvider()
                        if provider.job_id_for_attempt(job["attempt"]) is not None:
                            provider.cancel(job["attempt"])
                    except (ProviderError, StateError, OSError) as exc:
                        return _safe(exc)
                return None
            live = Timeline(timeline.root, timeline.episode)
            output = work / output_name
            asset = _asset(output)
            with live.edit(revision) as current:
                settings = live.project()
                if action == "build":
                    if _snapshot(live, current, settings) != {key: job[key] for key in
                                                             ("clips", "format", "duration_sec")}:
                        raise TimelineConflict("Дорожка или формат серии изменились. Соберите видео заново.")
                    current["build"] = {"asset": asset, "revision": revision, "format": job["format"],
                                        "duration_sec": job["duration_sec"],
                                        "created_at": datetime.now(timezone.utc).isoformat()}
                    live.save(current, source=output, asset=asset, suffix=".mp4")
                else:
                    if _generation_unit(live, current, settings, options) != job["unit"]:
                        raise TimelineConflict("Настройки кадра изменились. Повторите генерацию.")
                    clip = _clip(current["clips"], options["clip_id"])
                    clip.update(asset=asset, model=job["unit"]["model"])
                    current["revision"] += 1
                    live.save(current, source=output, asset=asset)
            return None
        except (TimelineError, TimelineConflict, OSError) as exc:
            return _safe(exc)
        finally:
            temporary.cleanup()

    try:
        write_record(work / "job.json", job)
        task = runner.start([sys.executable, "-I", "-X", "utf8", str(_WORKER), str(work)],
                            {"kind": "timeline", "project": timeline.root.name, "episode": timeline.episode,
                             "stage": stage, "timeline_action": action}, finalize=finalize)
        return {"task": task}
    except BaseException:
        temporary.cleanup()
        raise
