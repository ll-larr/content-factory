"""История попыток, приёмка неизменяемых копий и версии сборок."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from factory.ffmpeg_tools import FfmpegError, _run
from factory.manifest import Manifest, ManifestConflict, ManifestError
from factory.project import Project, load_project
from factory.providers.media_input import IMAGE_FORMATS, local_input_options
from factory.safety import inside, is_safe_name

SCHEMA_VERSION = 2
ACCEPTED = {"done", "accepted_with_notes"}
ACTIVE = {"queued", "running", "unknown", "copy_failed", "cancel_requested"}
TERMINAL = {"failed", "cancelled", "published"}
DECISIONS = {"accept": "done", "done": "done",
             "accept-notes": "accepted_with_notes", "accepted_with_notes": "accepted_with_notes",
             "reject": "rejected", "rejected": "rejected"}
PLAN_FILES = ("script.md", "fact-check.md", "shots.json", "audio.json")
PROJECT_FIELDS = ("name", "type", "genre", "format", "visual_mode", "theme", "language",
                  "models", "quality_mode", "resolution")
PLAN_SETTINGS = set(PROJECT_FIELDS) | {
    "segment_seconds", "fps", "num_frames", "mix", "captions", "shorts", "target_lufs",
    "voice_profiles", "character_profiles", "voice_queue", "camera", "editorial", "stills", "style",
}


class TakeError(ManifestError):
    pass


class TakeConflict(ManifestConflict, TakeError):
    pass


class TakeMediaError(TakeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _root(manifest: Manifest) -> Path:
    return manifest.path.parent.resolve()


def _path(root: Path, relative: str) -> Path:
    path = root / relative
    if Path(relative).is_absolute() or not inside(root, path):
        raise TakeError(f"путь вне каталога проекта: {relative!r}")
    return path


def episode_asset_path(manifest: Manifest, episode: str, path: Path) -> Path:
    """Разрешает использованный сборкой общий файл внутри возвращённой серии."""
    root = _root(manifest)
    if not inside(root, path):
        raise TakeError(f"путь вне каталога проекта: {path.name!r}")
    restored = manifest.data.get("restored_project", {}).get(episode, {})
    name = path.relative_to(root).as_posix()
    entry = restored.get("assets", {}).get(name)
    return _checked_asset(manifest, entry) if entry else path


def _checked_asset(manifest: Manifest, entry: dict) -> Path:
    if entry["sha256"] is not None:
        return _checked_file(manifest, entry)
    path = _path(_root(manifest), entry["file"])
    if path.exists():
        raise TakeError(f"неожиданный файл в снимке: {entry['file']}")
    return path


def _episode_dir(root: Path, episode: str) -> Path:
    if not isinstance(episode, str) or not is_safe_name(episode) or ":" in episode:
        raise TakeError(f"некорректный ID серии: {episode!r}")
    return _path(root, f"episodes/{episode}")


def _brief(root: Path) -> dict:
    path = root / "project.json"
    return json.loads(path.read_bytes()) if path.is_file() else {}


def is_versioned(manifest: Manifest) -> bool:
    return (manifest.data.get("schema_version") == SCHEMA_VERSION
            or _brief(_root(manifest)).get("schema_version") == SCHEMA_VERSION)


def _legacy_source(root: Path, item_id: str, item: dict) -> Path | None:
    scope, _, unit = item_id.rpartition("/")
    series, _, track = scope.partition("/")
    folder = root / "episodes" / series / track
    candidates = []
    if item.get("file"):
        raw = Path(item["file"])
        if raw.is_absolute():
            candidates.append(raw)
        else:
            candidates.extend((root / raw, raw))
        # У старых проектов путь содержит имя старого каталога или старый cwd.
        for index, part in enumerate(raw.parts):
            if part in {"episodes", "bible"}:
                candidates.append(root.joinpath(*raw.parts[index:]))
        candidates.append(folder / raw.name)
    elif track == "storyboard":
        candidates.append(folder / f"{unit}.png")
    elif track == "segments":
        candidates.append(folder / f"{unit}.mp4")
    elif track == "lipsync":
        candidates.append(folder.parent / "segments" / f"{unit}-lipsync.mp4")
    return next((path.resolve() for path in candidates
                 if inside(root, path) and path.is_file()), None)


def _unit(manifest: Manifest, item_id: str) -> dict:
    return manifest.data.get("units", {}).get(item_id, {})


def _checked_file(manifest: Manifest, entry: dict) -> Path:
    path = _path(_root(manifest), entry["file"])
    try:
        if _sha(path) == entry["sha256"]:
            return path
    except OSError:
        pass
    raise TakeError(f"файл отсутствует или контрольная сумма изменилась: {entry['file']}")


def _selection_revision(unit: dict, episode: str | None) -> int:
    shared = unit.get("global_selection_revision", unit.get("selection_revision", 0))
    return max(shared, unit.get("episode_selection_revisions", {}).get(episode, 0))


def _bump_selection(unit: dict, episode: str | None = None) -> None:
    previous = unit["selection_revision"]
    unit["selection_revision"] = previous + 1
    if episode is not None:
        unit.setdefault("global_selection_revision", previous)
        unit.setdefault("episode_selection_revisions", {})[episode] = previous + 1
    elif "global_selection_revision" in unit:
        unit["global_selection_revision"] = previous + 1


def _take_view(manifest: Manifest, unit: dict, take: dict, *, episode: str | None = None) -> dict | None:
    try:
        path = _checked_file(manifest, take)
    except TakeError:
        return None
    return {**deepcopy(take), "file": str(path),
            "legacy": take["origin"] == "legacy",
            "selection_revision": _selection_revision(unit, episode)}


def _shared_selection(manifest: Manifest, episode: str | None, item_id: str) -> str | None:
    restored = manifest.data.get("restored_project", {}).get(episode, {})
    return restored.get("shared_selection", {}).get(item_id)


def selected_item(manifest: Manifest, item_id: str, *, episode: str | None = None,
                  input_sha: str | None = None) -> dict | None:
    """Выбранное ревью, независимо от хода пересъёмки. Не записывает на диск."""
    if item_id in manifest.data.get("migration_conflicts", {}):
        return None
    unit = _unit(manifest, item_id)
    if unit:
        restored = unit["takes"].get(_shared_selection(manifest, episode, item_id))
        selected = unit["takes"].get(unit["selected"])
        if input_sha:
            for take in (restored, selected):
                if take and take["input_sha"] == input_sha and take["status"] in ACCEPTED:
                    return _take_view(manifest, unit, take, episode=episode)
            accepted = [take for take in unit["takes"].values()
                        if take["status"] in ACCEPTED and take["input_sha"] == input_sha]
            accepted.sort(key=lambda take: take["reviews"][-1].get("at") or take["created_at"], reverse=True)
            for take in accepted:
                if (view := _take_view(manifest, unit, take, episode=episode)) is not None:
                    return view
        take = restored or selected
        return _take_view(manifest, unit, take, episode=episode) if take and take["status"] in ACCEPTED else None
    item = manifest.data["items"].get(item_id)
    if not item or item.get("status") not in ACCEPTED:
        return None
    path = _legacy_source(_root(manifest), item_id, item)
    if path is None:
        return None
    try:
        sha, size = _sha(path), path.stat().st_size
    except OSError:
        return None
    return {**deepcopy(item), "file": str(path), "take_id": None,
            "legacy": True, "input_sha": None, "sha256": sha,
            "properties": {"size_bytes": size}, "selection_revision": 0}


def list_candidates(manifest: Manifest, item_id: str, *, episode: str | None = None) -> list[dict]:
    unit = _unit(manifest, item_id)
    return [view for take in unit.get("takes", {}).values()
            if take["status"] == "generated"
            and (view := _take_view(manifest, unit, take, episode=episode)) is not None]


def item_history(manifest: Manifest, item_id: str, *, episode: str | None = None,
                 input_sha: str | None = None) -> dict:
    unit = _unit(manifest, item_id)
    return {"item_id": item_id, "selected": selected_item(manifest, item_id, episode=episode, input_sha=input_sha),
            "selection_revision": _selection_revision(unit, episode),
            "attempts": deepcopy(list(unit.get("attempts", {}).values())),
            "takes": [_take_view(manifest, unit, take, episode=episode) or
                      {**deepcopy(take), "available": False} for take in unit.get("takes", {}).values()],
            "reshoot": reshoot_requested(manifest, item_id, episode=episode, input_sha=input_sha),
            "migration_choices": manifest.data.get("migration_conflicts", {}).get(item_id, [])}


def active_attempt(manifest: Manifest, item_id: str) -> dict | None:
    return next((deepcopy(attempt) for attempt in _unit(manifest, item_id).get("attempts", {}).values()
                 if attempt["status"] in ACTIVE and not attempt.get("retry_authorized_at")), None)


def reshoot_requested(manifest: Manifest, item_id: str, *, episode: str | None = None,
                      input_sha: str | None = None) -> dict | None:
    reshoot = _unit(manifest, item_id).get("reshoot")
    if reshoot and episode is not None and (reshoot.get("episode") not in (None, episode)
                                           or reshoot.get("input_sha") not in (None, input_sha)):
        return None
    return deepcopy(reshoot)


# Только локальный файл известных форматов. ffprobe извлекает свойства,
# ffmpeg дочитывает и декодирует все данные, включая участок после заголовка.
_VIDEO_FORMATS = {".mp4": "mov,mp4,m4a,3gp,3g2,mj2"}
_AUDIO_FORMATS = {".wav": "wav", ".mp3": "mp3"}


def inspect_media(path: Path, kind: str) -> dict:
    path = Path(path).resolve()
    size = path.stat().st_size
    suffix = path.suffix.lower()
    image = kind in {"frame", "character_ref", "image", "portrait"}
    if image:
        formats, stream_type = IMAGE_FORMATS, "video"
    elif kind in {"segment", "lipsync", "video", "final"}:
        formats, stream_type = _VIDEO_FORMATS, "video"
    elif kind == "foley":
        formats, stream_type = {**_AUDIO_FORMATS, **_VIDEO_FORMATS}, "audio"
    elif kind == "audio_preview":
        formats, stream_type = {".aac": "aac", ".m4a": _VIDEO_FORMATS[".mp4"]}, "audio"
    else:
        formats, stream_type = _AUDIO_FORMATS, "audio"
    demuxers = formats.get(suffix)
    if not size or not demuxers:
        raise TakeError(f"{path.name}: пустой файл или неподходящий формат для {kind}")
    try:
        constraints = local_input_options(path, demuxers)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", *constraints, "-show_format", "-show_streams",
             "-of", "json", str(path)], capture_output=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        if probe.stderr:
            raise ValueError("ffprobe обнаружил повреждённые данные")
    except FileNotFoundError as exc:
        raise TakeError("ffprobe не найден в PATH") from exc
    except (subprocess.SubprocessError, ValueError) as exc:
        raise TakeError(f"{path.name}: ошибка декодирования {kind}") from exc
    streams = info.get("streams", [])
    artwork = [stream for stream in streams if (stream.get("disposition") or {}).get("attached_pic")]
    videos = [stream for stream in streams if stream.get("codec_type") == "video" and stream not in artwork]
    audios = [stream for stream in streams if stream.get("codec_type") == "audio"]
    count_video = (1,) if stream_type == "video" else (0, 1) if suffix == ".mp4" else (0,)
    count_audio = (0,) if image else (1,) if stream_type == "audio" else (0, 1)
    count_artwork = (0, 1) if suffix == ".mp3" else (0,)
    if (len(videos) not in count_video or len(audios) not in count_audio
            or len(artwork) not in count_artwork or len(streams) != len(videos) + len(audios) + len(artwork)):
        raise TakeError(f"{path.name}: неподходящий состав потоков для {kind} "
                        f"(видео: {len(videos)}, звук: {len(audios)}, всего: {len(streams)})")
    video = videos[0] if videos else {}
    audio = audios[0] if audios else {}
    if kind == "audio_preview" and audio.get("codec_name") != "aac":
        raise TakeError(f"{path.name}: в предпрослушке ожидается поток AAC")
    primary = video if stream_type == "video" else audio
    try:
        rate_text = video.get("avg_frame_rate", "0/0")
        fps = float(Fraction(rate_text)) if rate_text not in ("0/0", "N/A") else None
        duration = None
        if not image:
            duration = float(primary.get("duration") or info["format"]["duration"])
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("нет медиа данных")
        width, height = video.get("width"), video.get("height")
        if video and (not width or not height or not image and (not fps or fps <= 0)):
            raise ValueError("не определены размеры или частота видео")
        rotation = next((item["rotation"] for item in video.get("side_data_list", []) if "rotation" in item), 0)
        if abs(rotation) % 180 == 90:
            width, height = height, width
        rate = int(audio.get("sample_rate") or 0)
        channels = int(audio.get("channels") or 0)
        if audio and (rate <= 0 or channels <= 0):
            raise ValueError("нет частоты дискретизации или каналов")
        maps = [part for stream in videos + audios for part in ("-map", f"0:{stream['index']}")]
        video_flags = ["-fps_mode", "passthrough"] if video else []
        progress = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
                         "-err_detect", "explode", "-abort_on", "empty_output_stream", *constraints,
                         "-i", str(path), *maps, *video_flags, "-progress", "pipe:1", "-f", "null", "-"])
        counted = [int(value) for line in progress.splitlines() if line.startswith("frame=")
                   and (value := line.split("=", 1)[1].strip()).isdigit()]
        nb_frames = counted[-1] if counted and video else None
        header_frames = video.get("nb_frames")
        if video and (not nb_frames or image and nb_frames != 1
                      or str(header_frames).isdigit() and nb_frames != int(header_frames)):
            raise ValueError("число декодированных кадров не соответствует файлу")
    except (KeyError, TypeError, ValueError, ZeroDivisionError, FfmpegError) as exc:
        raise TakeError(f"{path.name}: ошибка декодирования {kind}") from exc
    return {"size_bytes": size, "duration_s": duration, "extension": suffix, "fps": fps or None,
            "nb_frames": nb_frames, "width": width, "height": height,
            "video_codec": video.get("codec_name"),
            "has_audio": bool(audio), "audio_codec": audio.get("codec_name"),
            "sample_rate": rate or None, "channels": channels or None}


def _check_constraints(properties: dict, constraints: dict) -> None:
    for key in ("extension", "width", "height", "sample_rate", "channels", "nb_frames"):
        if key in constraints and properties.get(key) != constraints[key]:
            raise TakeError(f"{key}: получено {properties.get(key)}, ожидалось {constraints[key]}")
    if "fps" in constraints and not math.isclose(properties.get("fps") or 0, constraints["fps"],
                                                 abs_tol=0.01):
        raise TakeError(f"fps: получено {properties.get('fps')}, ожидалось {constraints['fps']}")
    duration = properties.get("duration_s")
    below = "min_duration_s" in constraints and (duration is None or duration < constraints["min_duration_s"])
    above = "max_duration_s" in constraints and (duration is None or duration > constraints["max_duration_s"])
    if below or above:
        raise TakeError(f"длительность {duration} с не соответствует {constraints}")


def _copy_verified(source: Path, dest: Path) -> str:
    sha = _sha(source)
    shutil.copyfile(source, dest)
    if _sha(dest) != sha or _sha(source) != sha:
        raise TakeError(f"{source.name}: копия не совпадает с исходным файлом")
    return sha


def _new_unit(kind: str) -> dict:
    return {"kind": kind, "selected": None, "selection_revision": 0,
            "attempts": {}, "takes": {}, "reshoot": None}


def _record_take(live: Manifest, unit: dict, staged: Path, sha: str,
                 properties: dict, **fields) -> dict:
    take_id = uuid4().hex
    relative = f"take_media/{take_id}{staged.suffix.lower()}"
    live.stage_file(_path(_root(live), relative), staged, expected_sha=sha)
    take = {"take_id": take_id, "file": relative, "sha256": sha,
            "properties": properties, "created_at": _now(), **fields}
    unit["takes"][take_id] = take
    return take


def _migration_targets(root: Path) -> dict[str, list[str]]:
    targets = defaultdict(list)
    for path in (root / "episodes").glob("*/shots.json"):
        if not inside(root, path):
            continue
        try:
            shots = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(shots, dict):
            continue
        for track, key in (("storyboard", "frames"), ("segments", "segments"),
                           ("lipsync", "segments")):
            entries = shots.get(key) or []
            if not isinstance(entries, list):
                continue
            ids = Counter(entry.get("id") for entry in entries if isinstance(entry, dict)
                          and isinstance(entry.get("id"), str))
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                stable, number = entry.get("id"), entry.get("n")
                if (isinstance(stable, str) and is_safe_name(stable) and ":" not in stable
                        and ids[stable] == 1 and type(number) is int):
                    stem = f"{path.parent.name}/{track}"
                    targets[f"{stem}/{number:03d}"].append(f"{stem}/{stable}")
    profiles = _brief(root).get("character_profiles")
    for stable, profile in (profiles.items() if isinstance(profiles, dict) else ()):
        if not isinstance(profile, dict) or not is_safe_name(stable):
            continue
        aliases = profile.get("aliases", [])
        names = [profile.get("name"), *(aliases if isinstance(aliases, list) else [])]
        for name in dict.fromkeys(name for name in names if isinstance(name, str) and is_safe_name(name)):
            targets[f"bible/characters/{name}"].append(f"bible/characters/{stable}")
    return targets


def _migrate(live: Manifest, staging: Path) -> None:
    live.data["schema_version"] = SCHEMA_VERSION
    if live._disk is not None:
        live.data["legacy_manifest"] = _stage_backup(live, "migration/manifest-v1.json", live._disk)
    units = live.data.setdefault("units", {})
    targets = _migration_targets(_root(live))
    items = live.data["items"]
    for item_id, item in list(items.items()):
        status = item.get("status")
        if status not in ACCEPTED and status != "generated":
            continue
        source = _legacy_source(_root(live), item_id, item)
        if source is None or not source.stat().st_size:
            continue
        choices = targets.get(item_id, [item_id])
        canonical = choices[0] if len(choices) == 1 else item_id
        if len(choices) != 1 or (canonical != item_id and canonical in items):
            live.data.setdefault("migration_conflicts", {})[item_id] = choices
            canonical = item_id
        parts = canonical.split("/")
        kind = "audio_unit" if len(parts) == 3 and parts[1] == "audio" else item.get("kind", "legacy")
        unit = units.setdefault(canonical, _new_unit(kind))
        unit["legacy_metadata"] = {"item_id": item_id, "item": deepcopy(item)}
        staged = staging / f"{uuid4().hex}{source.suffix}"
        sha = _copy_verified(source, staged)
        take = _record_take(
            live, unit, staged, sha, {"size_bytes": source.stat().st_size},
            origin="legacy", source=source.relative_to(_root(live)).as_posix(),
            input_sha=None, attempt_id=None, status=status,
            reviews=[{"actor": item.get("accepted_by"), "at": None,
                      "reason": item.get("notes"), "status": status}] if status in ACCEPTED else [])
        if status in ACCEPTED:
            unit["selected"] = take["take_id"]
        if canonical != item_id:
            items[canonical] = items.pop(item_id)
        _mirror(live, canonical, unit)
    _archive_legacy_finals(live, staging)


@contextmanager
def _edit(manifest: Manifest):
    with ExitStack() as cleanup, manifest.edit() as live:
        version = live.data.get("schema_version")
        if version not in (None, 1, SCHEMA_VERSION):
            raise TakeError(f"неподдерживаемая версия манифеста {version!r}")
        if version != SCHEMA_VERSION:
            tmp = cleanup.enter_context(tempfile.TemporaryDirectory(dir=_root(live)))
            _migrate(live, Path(tmp))
        live.data.setdefault("units", {})
        yield live


def upgrade(manifest: Manifest) -> None:
    """Регистрирует существующие файлы без подмены оригиналов или брифа."""
    with _edit(manifest):
        pass


def _stage_backup(live: Manifest, relative: str, original: bytes) -> dict:
    path = _path(_root(live), relative)
    if path.exists():
        raise TakeConflict(f"{relative}: резервный файл уже существует")
    return _stage_bytes(live, relative, original)


def _migrate_plan(live: Manifest, path: Path, characters) -> None:
    from factory.audio_plan import REQUIRED_BY_LIST, load_audio_plan
    from factory.characters import CharacterError
    from factory.shots import entry_id, load_shots

    root = _root(live)
    episode = path.parent.name
    original = path.read_bytes()
    shots = load_shots(path, root, episode, check_ref_files=False)
    updated = json.loads(original)
    frames = {row["n"]: entry_id(row) for row in shots["frames"]}
    for group in ("frames", "segments"):
        for raw, row in zip(updated.get(group, []), shots[group], strict=True):
            raw.setdefault("id", entry_id(row))
            _migrate_cast(raw, characters)
            for field in ("start_frame", "end_frame") if group == "segments" else ():
                if field in row:
                    raw.setdefault(f"{field}_id", frames[row[field]])
    _stage_migrated_plan(live, path, original, updated)
    path = path.with_name("audio.json")
    if not path.is_file() or not inside(root, path):
        return
    original = path.read_bytes()
    audio = load_audio_plan(path, shots, schema_version=SCHEMA_VERSION, strict_legacy_lipsync=False)
    updated = json.loads(original)
    for group in REQUIRED_BY_LIST:
        for raw, row in zip(updated.get(group, []), audio[group], strict=True):
            raw.setdefault("segment_id", row["segment_id"])
            if group == "voice_lines" and "speaker" in raw and "speaker_id" not in raw:
                try:
                    raw["speaker_id"] = characters.resolve(raw["speaker"])
                except CharacterError:
                    pass  # Неоднозначное имя остаётся видимым для явной правки автора.
    _stage_migrated_plan(live, path, original, updated)


def _migrate_cast(row: dict, characters) -> None:
    from factory.characters import CharacterError, _CHARACTER_TOKEN

    def resolve(name):
        try:
            return characters.resolve(name)
        except CharacterError:
            return name

    def replace_token(token):
        stable = resolve(token[1])
        return token[0] if stable == token[1] else "{{char:" + stable + "}}"

    row["prompt"] = _CHARACTER_TOKEN.sub(replace_token, row["prompt"])
    if isinstance(row.get("characters"), list):
        row["characters"] = [resolve(name) for name in row["characters"]]
    if isinstance(row.get("refs"), list) and all(isinstance(path, str) for path in row["refs"]):
        refs = []
        for path in row["refs"]:
            try:
                character_id = characters.ref_character(path)
            except CharacterError:
                character_id = None
            refs.append(f"bible/characters/{character_id}-ref.png" if character_id else path)
        row["refs"] = refs


def _stage_migrated_plan(live: Manifest, path: Path, original: bytes, updated: dict) -> None:
    if updated == json.loads(original):
        return
    episode = path.parent.name
    backup = f"migration/episodes/{episode}/{path.name}"
    live.data.setdefault("legacy_plans", {}).setdefault(episode, {})[path.name] = _stage_backup(
        live, backup, original)
    live.stage_file(path, _json_bytes(updated), expected_previous_sha=hashlib.sha256(original).hexdigest())


def activate_project_v2(manifest: Manifest) -> None:
    """Явный переход автора. Старый бриф сохраняется побайтно в проекте."""
    from factory.audio_plan import AudioPlanError
    from factory.characters import Characters
    from factory.shots import ShotsError

    with _edit(manifest) as live:
        root = _root(live)
        path = _path(root, "project.json")
        original = path.read_bytes()
        data = json.loads(original)
        if data.get("schema_version", 1) == SCHEMA_VERSION and (
                not live.data.get("legacy_brief") or live.data.get("legacy_plans_migrated")):
            return
        if data.get("schema_version", 1) not in (1, None, SCHEMA_VERSION):
            raise TakeError("неподдерживаемая версия брифа")
        if live.data.get("legacy_brief") is None:
            live.data["legacy_brief"] = _stage_backup(live, "migration/project-v1.json", original)
        profiles = data.get("character_profiles")
        cast = Characters(root, profiles if isinstance(profiles, dict) else {})
        for plan in (root / "episodes").glob("*/shots.json"):
            if not inside(root, plan):
                continue
            try:
                _migrate_plan(live, plan, cast)
            except (ShotsError, AudioPlanError, json.JSONDecodeError, UnicodeError) as exc:
                live.data.setdefault("migration_plan_warnings", {})[plan.parent.name] = str(exc)
        live.data["legacy_plans_migrated"] = True
        if data.get("schema_version", 1) != SCHEMA_VERSION:
            data.update(schema_version=SCHEMA_VERSION, bypass_permission=False)
            live.stage_file(path, _json_bytes(data), expected_previous_sha=hashlib.sha256(original).hexdigest())


def _mirror(live: Manifest, item_id: str, unit: dict) -> None:
    """Краткое состояние для читателей items; источник выбора — units."""
    live.add(item_id, unit["kind"])
    item = live.get(item_id)
    item["kind"] = unit["kind"]
    selected = unit["takes"].get(unit["selected"])
    candidate = next((take for take in reversed(unit["takes"].values())
                      if take["status"] == "generated"), None)
    active = active_attempt(live, item_id)
    latest = next(iter(reversed(unit["takes"].values())), None)
    display = selected or candidate
    if not display and not active and not unit["reshoot"] and latest:
        display = latest if latest["status"] == "rejected" else None
    if display:
        review = display["reviews"][-1] if display["reviews"] else {}
        item.update(status=display["status"], file=display["file"],
                    reject_reason=review.get("reason") if display["status"] == "rejected" else None,
                    notes=review.get("reason") if display["status"] == "accepted_with_notes" else None,
                    accepted_by=review.get("actor"))
    else:
        item.update(status="generating" if active else "pending", file=None)


def _portable(root: Path, value):
    if isinstance(value, dict):
        return {key: _portable(root, child) for key, child in value.items()
                if str(key).lower() not in {"token", "api_key", "apikey", "secret",
                                           "authorization", "password"}}
    if isinstance(value, (list, tuple)):
        return [_portable(root, child) for child in value]
    if isinstance(value, Path):
        value = str(value)
    if isinstance(value, str) and Path(value).is_absolute():
        path = Path(value)
        return path.resolve().relative_to(root).as_posix() if inside(root, path) else path.name
    return value


def _episode(manifest: Manifest, item_id: str, requested: str | None) -> str | None:
    root = _root(manifest)
    scope = item_id.split("/", 1)[0]
    if scope != "bible":
        _episode_dir(root, scope)
        if requested is not None and requested != scope:
            raise TakeError(f"{item_id}: попытка относится к другой серии")
        return scope
    if requested:
        _episode_dir(root, requested)
        return requested
    episodes = [path.name for path in (root / "episodes").glob("*") if path.is_dir()]
    return episodes[0] if len(episodes) == 1 else None


def _require_current(manifest: Manifest, item_id: str, episode: str | None,
                     input_sha: str, plan_sha: str | None = None, *, plan: dict | None = None) -> tuple[dict, dict]:
    if not isinstance(input_sha, str) or not input_sha.strip():
        raise TakeError(f"{item_id}: нужен отпечаток входов")
    root = _root(manifest)
    if not (root / "project.json").is_file():
        return {"plan_sha": plan_sha}, {}  # Манифест можно использовать отдельно от планировщика.
    if episode is None:
        raise TakeError(f"{item_id}: укажите серию для проверки входов")
    from factory.production_plan import build_plan

    if plan is None:
        plan = build_plan(root, episode, manifest=manifest)
    current = next((unit for unit in plan["units"] if unit["item_id"] == item_id), {})
    if (current.get("input_sha") != input_sha or
            (plan_sha is not None and plan.get("plan_sha") != plan_sha)):
        raise TakeConflict(f"{item_id}: входы или версия плана изменились, обновите план")
    return plan, current.get("media_constraints") or {}


def begin_attempt(manifest: Manifest, item_id: str, kind: str,
                  input_sha: str, request: dict, *, attempt_id: str | None = None,
                  reserve=None, selection_revision: int | None = None) -> str:
    """Резервирует работу под блокировкой до первого обращения к исполнителю."""
    with _edit(manifest) as live:
        unit = live.data["units"].setdefault(item_id, _new_unit(kind))
        if unit["kind"] != kind:
            raise TakeError(f"{item_id}: тип единицы изменился")
        episode = _episode(live, item_id, request.get("episode"))
        if selection_revision is not None and selection_revision != _selection_revision(unit, episode):
            raise TakeConflict(f"{item_id}: выбор дубля изменился, обновите приёмку")
        if active_attempt(live, item_id):
            raise TakeConflict(f"{item_id}: уже есть незавершённая попытка")
        plan, constraints = _require_current(live, item_id, episode, input_sha, request.get("plan_sha"))
        if plan.get("units") and not any(unit_in_plan["item_id"] == item_id and unit_in_plan["kind"] == kind
                                         for unit_in_plan in plan["units"]):
            raise TakeConflict(f"{item_id}: тип результата отличается от плана")
        plan_sha = plan.get("plan_sha")
        selected = selected_item(live, item_id, episode=episode, input_sha=input_sha)
        reshoot = reshoot_requested(live, item_id, episode=episode, input_sha=input_sha)
        explicit = bool(reshoot or request.get("reshoot")
                        or request.get("origin") == "import")
        if not explicit and (selected and selected["input_sha"] == input_sha
                             or any(take["input_sha"] == input_sha for take in list_candidates(live, item_id))):
            raise TakeConflict(f"{item_id}: актуальный дубль уже есть, сначала запросите пересъёмку")
        attempt_id = attempt_id or uuid4().hex
        if any(attempt_id in row["attempts"] for row in live.data["units"].values()):
            raise TakeConflict(f"{item_id}: ID попытки уже использован")
        attempt = {
            "attempt_id": attempt_id, "item_id": item_id, "episode": episode,
            "input_sha": input_sha, "plan_sha": plan_sha,
            "provider": request.get("provider"), "model": request.get("model"),
            "version": request.get("version"), "estimate": request.get("estimate"),
            "request": _portable(_root(live), request), "status": "queued",
            "media_constraints": {**(request.get("media_constraints") or {}), **constraints},
            "started_at": _now(), "updated_at": _now(), "external_id": None,
            "credits_spent": 0.0, "take_id": None, "errors": [], "reshoot": reshoot,
        }
        if reserve is not None:
            reserve(live, attempt)
        attempt["plan_version_id"] = _record_plan_revision(live, episode, plan,
                                                            actor=request.get("actor") or "user")
        unit["attempts"][attempt_id] = attempt
        if reshoot:
            unit["reshoot"] = None
        _mirror(live, item_id, unit)
        item = live.get(item_id)
        item["attempts"] = item.get("attempts", 0) + 1
    return attempt_id


def _attempt(manifest: Manifest, item_id: str, attempt_id: str) -> tuple[dict, dict]:
    unit = _unit(manifest, item_id)
    attempt = unit.get("attempts", {}).get(attempt_id)
    if attempt is None:
        raise TakeError(f"{item_id}: неизвестная попытка {attempt_id}")
    return unit, attempt


def record_attempt(manifest: Manifest, item_id: str, attempt_id: str, *,
                   status: str | None = None, external_id: str | None = None,
                   credits_spent: float | None = None, error: str | None = None,
                   funds_status: str | None = None, progress: int | float | None = None) -> dict:
    """Обновляет состояние, номер заказа и накопленный расход одной попытки."""
    if status is not None and status not in (ACTIVE | TERMINAL) - {"published"}:
        raise TakeError(f"неизвестное состояние попытки: {status!r}")
    with _edit(manifest) as live:
        unit, attempt = _attempt(live, item_id, attempt_id)
        item = live.get(item_id)
        if status and status != attempt["status"] and attempt["status"] in TERMINAL:
            raise TakeConflict(f"{item_id}: попытка уже завершена")
        if external_id and attempt["external_id"] not in (None, external_id):
            raise TakeConflict(f"{item_id}: у попытки уже есть другой внешний ID")
        if credits_spent is not None:
            if not math.isfinite(credits_spent) or credits_spent < attempt["credits_spent"]:
                raise TakeError(f"{item_id}: расход попытки нельзя уменьшить")
            item["credits_spent"] = (item.get("credits_spent", 0.0)
                                     + (credits_spent - attempt["credits_spent"]))
            attempt["credits_spent"] = credits_spent
        if status:
            attempt["status"] = status
        if external_id:
            attempt["external_id"] = external_id
        if funds_status:
            attempt["funds_status"] = funds_status
        if progress is not None:
            attempt["progress"] = progress
        if error:
            attempt["errors"].append({"message": error, "at": _now()})
        attempt["updated_at"] = _now()
        _mirror(live, item_id, unit)
        return deepcopy(attempt)


def publish(manifest: Manifest, item_id: str, attempt_id: str, source: Path, *,
            input_sha: str) -> dict:
    """Проверяет и сохраняет локальный результат как кандидат. Выбор не меняется."""
    source = Path(source)
    snapshot = Manifest(manifest.path)
    unit, attempt = _attempt(snapshot, item_id, attempt_id)
    if attempt["input_sha"] != input_sha:
        raise TakeConflict(f"{item_id}: результат относится к другой версии входов")
    if attempt["status"] == "published":
        return _published(snapshot, unit, attempt, source)
    if attempt["status"] not in ACTIVE:
        raise TakeConflict(f"{item_id}: попытка уже завершена")
    with tempfile.TemporaryDirectory(dir=_root(snapshot)) as tmp:
        staged = Path(tmp) / ("media" + source.suffix.lower())
        try:
            sha = _copy_verified(source, staged)
            imported = attempt.get("import_copy")
            if imported and sha != imported["sha256"]:
                raise TakeError(f"{source.name}: изменился файл импорта")
        except (OSError, TakeError) as exc:
            _copy_error(manifest, item_id, attempt_id, f"{source.name}: не удалось скопировать результат")
            raise TakeError(f"{source.name}: результат не опубликован ({exc})") from exc
        try:
            properties = inspect_media(staged, unit["kind"])
            _check_constraints(properties, attempt.get("media_constraints", {}))
        except (OSError, TakeError) as exc:
            _copy_error(manifest, item_id, attempt_id, str(exc))
            raise TakeMediaError(f"{source.name}: результат не опубликован ({exc})") from exc
        try:
            with _edit(manifest) as live:
                unit, attempt = _attempt(live, item_id, attempt_id)
                if attempt["status"] == "published":
                    return _published(live, unit, attempt, source)
                if attempt["status"] not in ACTIVE:
                    raise TakeConflict(f"{item_id}: попытка уже завершена")
                origin = attempt["request"].get("origin") or "generation"
                take = _record_take(live, unit, staged, sha, properties, origin=origin,
                                    source=attempt["request"].get("source", source.name) if origin == "import" else None,
                                    input_sha=input_sha, attempt_id=attempt_id,
                                    status="generated", reviews=[])
                attempt.update(status="published", take_id=take["take_id"], updated_at=_now())
                _discard_import_copy(live, attempt)
                _mirror(live, item_id, unit)
        except OSError as exc:
            _copy_error(manifest, item_id, attempt_id, f"{source.name}: не удалось сохранить копию")
            raise TakeError(f"{source.name}: результат не сохранён") from exc
    view = _take_view(manifest, unit, take, episode=attempt["episode"])
    if view is None:
        raise TakeError(f"{item_id}: опубликованный дубль повреждён или отсутствует")
    return view


def _copy_error(manifest: Manifest, item_id: str, attempt_id: str, message: str) -> None:
    try:
        record_attempt(manifest, item_id, attempt_id, status="copy_failed", error=message)
    except TakeConflict:
        pass  # Параллельная публикация или отмена уже закрыла попытку.


def _published(manifest: Manifest, unit: dict, attempt: dict, source: Path) -> dict:
    take = unit["takes"][attempt["take_id"]]
    if source.is_file() and _sha(source) != take["sha256"]:
        raise TakeConflict(f"{attempt['item_id']}: попытка уже содержит другой файл")
    view = _take_view(manifest, unit, take, episode=attempt["episode"])
    if view is None:
        raise TakeError(f"{attempt['item_id']}: опубликованный дубль повреждён или отсутствует")
    return view


def import_take(manifest: Manifest, item_id: str, kind: str, source: Path, *,
                input_sha: str, actor: str = "user", episode: str | None = None,
                selection_revision: int | None = None) -> dict:
    source = Path(source)
    episode = _episode(manifest, item_id, episode)
    observed = _selection_revision(_unit(manifest, item_id), episode)
    if selection_revision is not None:
        observed = selection_revision
    attempt = active_attempt(Manifest(manifest.path), item_id)
    request = {"origin": "import", "source": source.name, "actor": actor, "episode": episode}
    if (attempt and attempt["input_sha"] == input_sha and attempt["status"] == "copy_failed"
            and attempt["request"].get("origin") == "import"):
        # Записи до появления локальной копии можно восстановить повторной загрузкой.
        attempt_id = attempt["attempt_id"]
        with _edit(manifest) as live:
            unit, current = _attempt(live, item_id, attempt_id)
            if (_selection_revision(unit, episode) != observed or current["status"] != "copy_failed"
                    or current["episode"] != _episode(live, item_id, episode)):
                raise TakeConflict(f"{item_id}: состояние импорта изменилось, обновите приёмку")
            _require_current(live, item_id, current["episode"], input_sha)
            if current.get("import_copy") is not None:
                raise TakeConflict(f"{item_id}: повторите копирование сохранённого файла или отмените импорт")
            current["request"]["source"] = source.name
            _stage_import_copy(live, current, source)
    else:
        attempt_id = begin_attempt(manifest, item_id, kind, input_sha, request,
                                   selection_revision=observed,
                                   reserve=lambda live, row: _stage_import_copy(live, row, source))
    _, take = retry_import(manifest, episode, item_id, attempt_id)
    if take is None:
        raise TakeConflict(f"{item_id}: импорт уже завершён без кандидата")
    return take


def _stage_import_copy(live: Manifest, attempt: dict, source: Path) -> None:
    name = f".production-imports/{attempt['attempt_id']}{source.suffix.lower()}"
    sha = _sha(source)
    live.stage_file(_path(_root(live), name), source, expected_sha=sha)
    attempt["import_copy"] = {"file": name, "sha256": sha}


def _discard_import_copy(live: Manifest, attempt: dict) -> None:
    entry = attempt.pop("import_copy", None)
    if entry:
        live.stage_file(_path(_root(live), entry["file"]), None)


def _import_attempt(manifest: Manifest, episode: str | None, item_id: str, attempt_id: str) -> tuple[dict, dict]:
    unit, attempt = _attempt(manifest, item_id, attempt_id)
    if (_episode(manifest, item_id, episode) != attempt["episode"]
            or attempt["request"].get("origin") != "import"):
        raise TakeError(f"{item_id}: нет такой попытки импорта для этой серии")
    return unit, attempt


def retry_import(manifest: Manifest, episode: str | None, item_id: str, attempt_id: str) -> tuple[dict, dict | None]:
    snapshot = Manifest(manifest.path)
    unit, attempt = _import_attempt(snapshot, episode, item_id, attempt_id)
    if attempt["status"] in TERMINAL:
        take = unit["takes"].get(attempt["take_id"])
        return deepcopy(attempt), _take_view(snapshot, unit, take, episode=attempt["episode"]) if take else None
    entry = attempt.get("import_copy")
    if entry is None:
        raise TakeError(f"{item_id}: повторно загрузите исходный файл")
    try:
        source = _checked_file(snapshot, entry)
        take = publish(manifest, item_id, attempt_id, source, input_sha=attempt["input_sha"])
    except TakeError as exc:
        reopened = Manifest(manifest.path)
        updated_unit, updated = _import_attempt(reopened, episode, item_id, attempt_id)
        if updated["status"] == "published":
            return deepcopy(updated), _take_view(reopened, updated_unit, updated_unit["takes"][updated["take_id"]],
                                                 episode=updated["episode"])
        if isinstance(exc, TakeMediaError):
            _finish_import(manifest, episode, item_id, attempt_id, "failed")
        raise
    return deepcopy(_import_attempt(Manifest(manifest.path), episode, item_id, attempt_id)[1]), take


def _finish_import(manifest: Manifest, episode: str | None, item_id: str, attempt_id: str, status: str) -> dict:
    with _edit(manifest) as live:
        unit, attempt = _import_attempt(live, episode, item_id, attempt_id)
        if attempt["status"] in ACTIVE:
            attempt.update(status=status, updated_at=_now())
            _discard_import_copy(live, attempt)
            _mirror(live, item_id, unit)
        return deepcopy(attempt)


def cancel_import(manifest: Manifest, episode: str, item_id: str, attempt_id: str) -> dict:
    return _finish_import(manifest, episode, item_id, attempt_id, "cancelled")


def request_reshoot(manifest: Manifest, item_id: str, *, reason: str = "",
                    actor: str = "user", selection_revision: int | None = None,
                    input_sha: str | None = None, episode: str | None = None) -> None:
    episode = _episode(manifest, item_id, episode)
    observed = _selection_revision(_unit(manifest, item_id), episode)
    with _edit(manifest) as live:
        if item_id not in live.data["items"]:
            raise TakeError(f"unknown item_id: {item_id!r}")
        units = live.data["units"]
        unit = units.setdefault(item_id, _new_unit(live.get(item_id)["kind"]))
        if (observed if selection_revision is None else selection_revision) != _selection_revision(unit, episode):
            raise TakeConflict(f"{item_id}: выбор дубля изменился, обновите приёмку")
        if input_sha is not None:
            _require_current(live, item_id, episode, input_sha)
        if active_attempt(live, item_id):
            raise TakeConflict(f"{item_id}: уже есть незавершённая попытка")
        unit["reshoot"] = {"reason": reason, "actor": actor, "at": _now(),
                           "episode": episode, "input_sha": input_sha}
        _mirror(live, item_id, unit)


def _apply_decision(live: Manifest, item_id: str, take_id: str, decision: str, *,
                    input_sha: str | None, actor: str, reason: str,
                    selection_revision: int, confirm: bool = False,
                    episode: str | None = None, run_id: str | None = None,
                    plan_sha: str | None = None, auto_plan: dict | None = None) -> tuple[dict, dict]:
    status = DECISIONS.get(decision)
    if status is None:
        raise TakeError(f"неизвестное решение: {decision!r}")
    if status == "rejected" and not reason.strip():
        raise TakeError(f"{item_id}: отклонение требует причину")
    unit = _unit(live, item_id)
    take = unit.get("takes", {}).get(take_id)
    if take is None:
        raise TakeError(f"{item_id}: неизвестный дубль {take_id}")
    attempt = unit["attempts"].get(take["attempt_id"], {})
    review_episode = episode or attempt.get("episode")
    restored = live.data.get("restored_project", {}).get(review_episode, {})
    if selection_revision != _selection_revision(unit, review_episode):
        raise TakeConflict(f"{item_id}: выбор дубля изменился, обновите приёмку")
    if run_id is not None:
        if actor != "auto" or status != "done" or confirm:
            raise TakeConflict(f"{item_id}: недопустимое автоматическое решение")
        auto_plan = _check_auto_decision(live, item_id, unit, take, run_id, plan_sha, review_episode, auto_plan)
    if take_id == unit["selected"] and take["status"] == status and not confirm:
        if take["input_sha"] != input_sha:
            raise TakeConflict(f"{item_id}: изменились входы дубля")
        _require_current(live, item_id, _episode(live, item_id, review_episode),
                         input_sha, plan_sha, plan=auto_plan)
        _checked_file(live, take)
        if restored.get("shared_selection", {}).pop(item_id, None):
            _bump_selection(unit, review_episode)
        return unit, take
    allowed_legacy = (confirm and take["origin"] == "legacy" and take["input_sha"] is None
                      and take["status"] in ACCEPTED | {"generated"})
    if take["status"] != "generated" and not allowed_legacy:
        raise TakeConflict(f"{item_id}: по дублю уже принято решение")
    if take["input_sha"] != input_sha and not allowed_legacy:
        raise TakeConflict(f"{item_id}: изменились входы кандидата")
    plan_version_id = None
    if status in ACCEPTED:
        review_episode = _episode(live, item_id, review_episode)
        plan, constraints = _require_current(live, item_id, review_episode, input_sha, plan_sha, plan=auto_plan)
        file = _checked_file(live, take)
        if allowed_legacy:
            take["properties"] = inspect_media(file, unit["kind"])
            plan_version_id = _record_plan_revision(live, review_episode, plan, actor=actor)
        _check_constraints(take["properties"], constraints)
        take["input_sha"] = input_sha
        episode_selection = restored.get("shared_selection", {}).pop(item_id, None)
        if unit["selected"] != take_id or allowed_legacy or episode_selection:
            unit["selected"] = take_id
            _bump_selection(unit)
        if reshoot_requested(live, item_id, episode=review_episode, input_sha=input_sha):
            unit["reshoot"] = None
    else:
        item = live.get(item_id)
        item["reject_count"] = item.get("reject_count", 0) + 1
    take["status"] = status
    review = {"actor": actor, "at": _now(), "reason": reason, "status": status}
    if allowed_legacy:
        review.update(plan_version_id=plan_version_id, input_sha=input_sha, legacy_confirmation=True)
    if run_id is not None:
        review.update(run_id=run_id, mode="full")
    take["reviews"].append(review)
    _mirror(live, item_id, unit)
    return unit, take


def _check_auto_decision(live: Manifest, item_id: str, unit: dict, take: dict,
                         run_id: str, plan_sha: str | None, episode: str | None, plan: dict | None) -> dict:
    from factory.production import _check_acceptance, _check_import_selection, _check_unit_scope, _run
    from factory.production_plan import build_plan

    run = _run(live, run_id)
    attempt = unit["attempts"].get(take["attempt_id"], {})
    source_run_id = attempt.get("run_id")
    same_run = source_run_id == run_id
    if (run["mode"] != "full" or not plan_sha or episode not in run["episodes"]
            or attempt.get("episode") != episode or attempt.get("item_id") != item_id
            or attempt.get("status") != "published" or attempt.get("take_id") != take["take_id"]
            or attempt.get("input_sha") != take["input_sha"] or not (same_run or run["bypass_permission"])):
        raise TakeConflict(f"{item_id}: дубль не относится к автоматической приёмке этого прогона")
    if attempt.get("cancel_requested_at"):
        raise TakeConflict(f"{item_id}: попытка была отменена")
    imported = take["origin"] == "import" and not source_run_id and attempt["request"].get("origin") == "import"
    if not same_run and not imported:
        source = live.data.get("runs", {}).get(source_run_id, {})
        if (take["origin"] != "generation" or episode not in source.get("episodes", ())
                or source.get("status") not in {"active", "finished", "stopped"}):
            raise TakeConflict(f"{item_id}: исходный прогон дубля отменён или вне согласованной серии")
    root = _root(live)
    if plan is None:
        plan = build_plan(root, episode, manifest=live)
    _check_acceptance(root, run, attempt, plan)
    planned = next((row for row in plan["units"] if row["item_id"] == item_id), None)
    if not planned or not planned["required"] or planned["kind"] != unit["kind"]:
        raise TakeConflict(f"{item_id}: материал вне согласованного плана")
    _check_unit_scope(run, planned)
    if imported:
        _check_import_selection(live, attempt, plan)
    if run["bypass_permission"]:
        approved_reshoot = run["bindings"][episode].get("reshoots", {}).get(item_id)
        if planned["status"] != "review" or (planned["current"] and not (
                same_run and approved_reshoot and approved_reshoot == attempt.get("reshoot"))):
            raise TakeConflict(f"{item_id}: есть актуальный выбор или дубль больше не ожидает приёмки")
    elif needs_manual_review(unit["kind"], planned["selected"], take["input_sha"]):
        raise TakeConflict(f"{item_id}: требуется решение автора")
    return plan


def is_manual_review(take: dict | None) -> bool:
    if not take:
        return False
    reviews = take.get("reviews") or []
    if reviews:
        last = reviews[-1]
        auto = last.get("actor") in {"auto", "autopilot"}
        return not (auto and (last.get("run_id") or take.get("legacy") and not last.get("at")))
    return take.get("accepted_by") not in {"auto", "autopilot"} or not take.get("legacy")


def needs_manual_review(kind: str, selected: dict | None, input_sha: str | None) -> bool:
    first = kind in {"character_ref", "voice_sample"} and (
        not input_sha or not selected or selected.get("input_sha") != input_sha)
    return first or is_manual_review(selected)


def decide_many(manifest: Manifest, decisions: list[dict]) -> list[dict]:
    """Проводит несколько решений одним commit. Ревизия берётся из снимка ревьюера."""
    results = []
    with _edit(manifest) as live:
        for decision in decisions:
            item_id = decision["item_id"]
            snapshot = _unit(manifest, item_id)
            attempt_id = snapshot.get("takes", {}).get(decision["take_id"], {}).get("attempt_id")
            episode = decision.get("episode") or snapshot.get("attempts", {}).get(attempt_id, {}).get("episode")
            revision = decision.get("selection_revision")
            if revision is None:
                revision = _selection_revision(snapshot, episode)
            unit, take = _apply_decision(
                live, item_id, decision["take_id"], decision["decision"],
                input_sha=decision["input_sha"], actor=decision.get("actor", "user"),
                reason=decision.get("reason", ""), selection_revision=revision,
                confirm=decision.get("confirm", False), episode=episode,
                run_id=decision.get("run_id"), plan_sha=decision.get("plan_sha"))
            results.append(_take_view(live, unit, take, episode=episode) or deepcopy(take))
    return results


def decide(manifest: Manifest, item_id: str, take_id: str, decision: str, *,
           input_sha: str, actor: str = "user", reason: str = "",
           selection_revision: int | None = None, run_id: str | None = None,
           plan_sha: str | None = None, episode: str | None = None) -> dict:
    return decide_many(manifest, [{"item_id": item_id, "take_id": take_id,
                                   "decision": decision, "input_sha": input_sha,
                                   "actor": actor, "reason": reason,
                                   "selection_revision": selection_revision,
                                   "run_id": run_id, "plan_sha": plan_sha, "episode": episode}])[0]


def confirm_legacy(manifest: Manifest, item_id: str, *, input_sha: str,
                   actor: str = "user", episode: str | None = None,
                   take_id: str | None = None, selection_revision: int | None = None,
                   previous_id: str | None = None, plan_sha: str | None = None) -> dict:
    if manifest.data.get("schema_version") != SCHEMA_VERSION:
        upgrade(manifest)
    episode = _episode(manifest, item_id, episode)
    observed = _selection_revision(_unit(manifest, previous_id or item_id), episode)
    with _edit(manifest) as live:
        if previous_id is not None:
            _bind_legacy(live, previous_id, item_id, actor)
        if item_id in live.data.get("migration_conflicts", {}):
            raise TakeConflict(f"{item_id}: сначала уточните соответствие постоянному ID")
        unit = _unit(live, item_id)
        chosen = take_id or unit.get("selected")
        take = unit.get("takes", {}).get(chosen, {})
        decision = "accepted_with_notes" if take.get("status") == "accepted_with_notes" else "done"
        reviews = take.get("reviews") or [{}]
        unit, take = _apply_decision(live, item_id, chosen, decision, input_sha=input_sha,
                                     actor=actor, reason=reviews[-1].get("reason") or "",
                                     confirm=True, episode=episode, plan_sha=plan_sha,
                                     selection_revision=observed if selection_revision is None else selection_revision)
    return _take_view(manifest, unit, take, episode=episode)


def bind_legacy(manifest: Manifest, item_id: str, target_id: str, *, actor: str = "user") -> dict:
    """Фиксирует выбранное человеком соответствие при неоднозначной миграции."""
    with _edit(manifest) as live:
        return deepcopy(_bind_legacy(live, item_id, target_id, actor))


def _bind_legacy(live: Manifest, item_id: str, target_id: str, actor: str) -> dict:
    conflicts = live.data.get("migration_conflicts", {})
    if target_id not in conflicts.get(item_id, []):
        raise TakeError(f"{item_id}: {target_id} не входит в список соответствий")
    units, items = live.data["units"], live.data["items"]
    existing = units[item_id]
    if target_id != item_id:
        if target_id in units or target_id in items:
            raise TakeConflict(f"{target_id}: единица уже содержит историю, импортируйте вручную")
        units[target_id] = units.pop(item_id)
        items[target_id] = items.pop(item_id)
    conflicts.pop(item_id)
    existing["legacy_binding"] = {"item_id": item_id, "target_id": target_id,
                                  "actor": actor, "at": _now()}
    return existing["legacy_binding"]


def _project_settings(project: Project) -> dict:
    return {"fields": {name: getattr(project, name) for name in PROJECT_FIELDS},
            "raw": {name: project.raw[name] for name in sorted(PLAN_SETTINGS) if name in project.raw}}


def _restored_profiles(before: dict, current: dict, saved: dict, *, merge_fields: bool) -> dict:
    profiles = {}
    for identity in before.keys() | current.keys() | saved.keys():
        old, new, snapshot = before.get(identity), current.get(identity), saved.get(identity)
        if new == old and ((identity in current) == (identity in before)):
            if identity in saved:
                profiles[identity] = deepcopy(snapshot)
        elif merge_fields and isinstance(new, dict) and isinstance(old, dict):
            # Правка имени в общей карточке не меняет возвращённые внешность, LoRA и голос.
            row = deepcopy(snapshot if isinstance(snapshot, dict) else {})
            for field in old.keys() | new.keys():
                if new.get(field) != old.get(field) or ((field in new) != (field in old)):
                    if field in new:
                        row[field] = deepcopy(new[field])
                    else:
                        row.pop(field, None)
            profiles[identity] = row
        elif identity in current:
            profiles[identity] = deepcopy(new)
    return profiles


def load_episode_project(project_dir: Path, episode: str,
                         manifest: Manifest | None = None) -> Project:
    """После возврата настройки действуют только для этой серии. Правки брифа
    после возврата имеют приоритет над сохранёнными значениями серии.
    """
    root = Path(project_dir)
    project = load_project(root / "project.json")
    manifest = manifest if manifest is not None else Manifest(root / "manifest.json")
    restored = manifest.data.get("restored_project", {}).get(episode)
    if not restored:
        return project
    snapshot, baseline = restored["settings"], restored["baseline"]
    raw = deepcopy(project.raw)
    for key in PLAN_SETTINGS:
        if key in {"voice_profiles", "character_profiles"}:
            old_value, new_value, saved_value = (data.get(key) or {} for data in
                                                 (baseline["raw"], project.raw, snapshot["raw"]))
            if all(isinstance(value, dict) for value in (old_value, new_value, saved_value)):
                values = _restored_profiles(old_value, new_value, saved_value,
                                            merge_fields=key == "character_profiles")
                if values or key in snapshot["raw"] or key in project.raw:
                    raw[key] = values
                continue
        if raw.get(key) != baseline["raw"].get(key) or ((key in raw) != (key in baseline["raw"])):
            continue
        if key in snapshot["raw"]:
            raw[key] = deepcopy(snapshot["raw"][key])
        else:
            raw.pop(key, None)
    fields = {key: deepcopy(snapshot["fields"][key]) for key in PROJECT_FIELDS
              if getattr(project, key) == baseline["fields"][key]}
    return replace(project, raw=raw, **fields)


def restored_format(manifest: Manifest, episode: str) -> str | None:
    restored = manifest.data.get("restored_project", {}).get(episode)
    if not restored:
        return None
    project = load_project(_root(manifest) / "project.json")
    if project.format == restored["baseline"]["fields"]["format"]:
        return restored["format"]
    return None


def capture_plan_files(project_dir: Path, episode: str) -> dict[str, bytes | None]:
    root = Path(project_dir).resolve()
    folder = _episode_dir(root, episode)
    files = {}
    for name in PLAN_FILES:
        path = _path(root, f"{folder.relative_to(root).as_posix()}/{name}")
        files[name] = path.read_bytes() if path.is_file() else None
    return files


def _build_metadata(manifest: Manifest, episode: str) -> dict:
    return manifest.data.get("builds", {}).get(episode, {})


def list_builds(project_dir: Path, episode: str) -> list[dict]:
    root = Path(project_dir).resolve()
    _episode_dir(root, episode)
    manifest = Manifest(root / "manifest.json")
    active = manifest.data.get("active_builds", {}).get(episode)
    return [{**deepcopy(build), "active": build["build_id"] == active}
            for build in reversed(_build_metadata(manifest, episode).values())]


def active_build(project_dir: Path, episode: str) -> dict | None:
    root = Path(project_dir).resolve()
    _episode_dir(root, episode)
    manifest = Manifest(root / "manifest.json")
    build = _build_metadata(manifest, episode).get(manifest.data.get("active_builds", {}).get(episode))
    if not build:
        return None
    try:
        _checked_file(manifest, build)
    except TakeError:
        return None
    return deepcopy(build)


def _archive_legacy_finals(live: Manifest, staging: Path) -> None:
    from factory.montage import final_path

    root = _root(live)
    for episode_dir in (root / "episodes").glob("*"):
        if not inside(root, episode_dir) or not episode_dir.is_dir():
            continue
        for fmt in ("16x9", "9x16"):
            source = final_path(episode_dir, fmt)
            if not inside(root, source) or not source.is_file() or not source.stat().st_size:
                continue
            build_id = uuid4().hex
            staged = staging / f"{build_id}.mp4"
            sha = _copy_verified(source, staged)
            rel = f"episodes/{episode_dir.name}/builds/{build_id}/final.mp4"
            live.stage_file(_path(root, rel), staged, expected_sha=sha)
            builds = live.data.setdefault("builds", {}).setdefault(episode_dir.name, {})
            builds[build_id] = {"build_id": build_id, "episode": episode_dir.name, "format": fmt,
                                "file": rel, "sha256": sha, "created_at": _now(),
                                "legacy": True, "restorable": False}


def _selected_ids(manifest: Manifest, episode: str) -> dict[str, str]:
    return {item_id: unit["selected"] for item_id, unit in manifest.data.get("units", {}).items()
            if item_id.startswith(f"{episode}/") and unit["selected"] is not None}


def _plan_selection(plan: dict, episode: str) -> dict[str, str]:
    return {unit["item_id"]: unit["selected"]["take_id"] for unit in plan["units"]
            if unit["item_id"].startswith((f"{episode}/", "bible/voices/", "bible/characters/")) and unit.get("current")
            and unit.get("selected", {}).get("take_id")}


def _check_edit_list(live: Manifest, edit_list: dict, selection: dict) -> None:
    for track in ("segments", "stills", "voice", "music", "sfx", "ambience", "foley"):
        for source in edit_list[track]:
            item_id, take_id = source.get("itemId"), source.get("takeId")
            take = _unit(live, item_id).get("takes", {}).get(take_id)
            if (not take or selection.get(item_id) != take_id or source.get("file") != take["file"]
                    or source.get("sha256") != take["sha256"]):
                raise TakeConflict(f"{item_id}: монтажный лист ссылается на другой дубль")


def _json_bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _stage_bytes(live: Manifest, rel: str, contents: bytes) -> dict:
    live.stage_file(_path(_root(live), rel), contents)
    return {"file": rel, "sha256": hashlib.sha256(contents).hexdigest()}


def _archive_input(live: Manifest, name: str, sha: str | None, contents: Path | bytes | None) -> dict:
    root = _root(live)
    if contents is None:
        version = hashlib.sha256(name.encode("utf-8")).hexdigest()
        entry = {"file": f"plan_media/absent/{version}", "sha256": None}
        _checked_asset(live, entry)
        return entry
    entry = {"file": f"plan_media/{sha}{Path(name).suffix.lower()}", "sha256": sha}
    path = _path(root, entry["file"])
    if path.exists():
        _checked_file(live, entry)
    else:
        live.stage_file(path, contents, expected_sha=sha)
    return entry


def _archive_assets(live: Manifest, episode: str, plan: dict) -> dict:
    assets = {}
    for name, sha in plan.get("archive_assets", {}).items():
        source = episode_asset_path(live, episode, _path(_root(live), name))
        if (source.is_file() != (sha is not None)) or (sha is not None and _sha(source) != sha):
            raise TakeConflict(f"{name}: файл изменился во время сохранения версии плана")
        assets[name] = _archive_input(live, name, sha, source if sha is not None else None)
    return assets


def _record_plan_revision(live: Manifest, episode: str | None, plan: dict, *, actor: str,
                          plan_files: dict | None = None, assets: dict | None = None) -> str | None:
    if episode is None or not plan.get("plan_sha") or "units" not in plan:
        return None
    root = _root(live)
    files = capture_plan_files(root, episode) if plan_files is None else plan_files
    versions = {name: hashlib.sha256(contents).hexdigest() if contents is not None else None
                for name, contents in files.items()}
    units = [{"item_id": unit["item_id"], "kind": unit["kind"], "inputs": unit["deps"],
              "input_sha": unit["input_sha"], "take_id": (unit["selected"] or {}).get("take_id")}
             for unit in plan["units"]]
    settings = _project_settings(load_episode_project(root, episode, live))
    identity = {"project": settings["fields"]["name"], "episode": episode, "plan_sha": plan["plan_sha"],
                "files": versions, "assets": plan.get("archive_assets", {}), "settings": settings,
                "scenes": [scene["id"] for scene in plan["segments"]], "units": units}
    serialized = json.dumps(identity, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    version_id = hashlib.sha256(serialized).hexdigest()
    revisions = live.data.setdefault("plan_versions", {}).setdefault(episode, {})
    if version_id not in revisions:
        revisions[version_id] = {**identity, "version_id": version_id,
                                 "approval": _plan_approval(files, actor),
                                 "files": {name: _archive_input(live, name, versions[name], contents)
                                           for name, contents in files.items()},
                                 "assets": _archive_assets(live, episode, plan) if assets is None else assets}
    return version_id


def _stage_final(live: Manifest, episode: str, fmt: str, source: Path, signature: str,
                 sha: str) -> None:
    from factory.montage import final_path

    root = _root(live)
    relative = final_path(_episode_dir(root, episode), fmt).relative_to(root)
    dest = _path(root, relative.as_posix())
    if not dest.is_file() or _sha(dest) != sha:
        live.stage_file(dest, source, expected_sha=sha)
        stat = source.stat()
    else:
        stat = dest.stat()
    marker = _path(root, relative.with_suffix(".render.json").as_posix())
    data = _json_bytes({"signature": signature, "output": [stat.st_size, stat.st_mtime_ns], "sha256": sha})
    if not marker.is_file() or marker.read_bytes() != data:
        live.stage_file(marker, data)


def verify_build_run(manifest: Manifest, episode: str, plan: dict, fmt: str, run_id: str) -> dict:
    from factory.montage import format_for
    from factory.production import _check_run, _check_selection, _run

    root = _root(manifest)
    run = _run(manifest, run_id)
    _check_run(root, run, episode, plan)
    if run["mode"] == "checkpoints" and (run.get("stage") != "render" or run.get("item_id") is not None):
        raise TakeConflict(f"{episode}: монтаж вне согласованной стадии прогона")
    expected_format = restored_format(manifest, episode) or format_for(load_episode_project(root, episode, manifest))
    if fmt != expected_format:
        raise TakeConflict(f"{episode}: согласован формат {expected_format}, запрошен {fmt}")
    _check_selection(run, episode, plan)
    return run


def verify_build_inputs(live: Manifest, episode: str, project: Project, production_plan: dict,
                        edit_list: dict, plan_files: dict) -> tuple[dict, dict, dict]:
    from factory.production_plan import build_plan

    root = _root(live)
    if (edit_list.get("episode") != episode or edit_list.get("planSha") != production_plan.get("plan_sha")
            or edit_list.get("assemblySha") != production_plan["assembly"]["input_sha"]):
        raise TakeConflict(f"{episode}: монтажный лист относится к другой версии плана")
    latest = build_plan(root, episode, manifest=live)
    selection = _plan_selection(latest, episode)
    settings = _project_settings(project)
    if (latest.get("plan_sha") != production_plan.get("plan_sha")
            or latest.get("assembly", {}).get("input_sha") != production_plan["assembly"]["input_sha"]
            or _plan_selection(production_plan, episode) != selection
            or latest.get("archive_assets", {}) != production_plan.get("archive_assets", {})
            or settings != _project_settings(load_episode_project(root, episode, live))
            or capture_plan_files(root, episode) != plan_files):
        raise TakeConflict(f"{episode}: входы изменились во время монтажа")
    for item_id, take_id in selection.items():
        _checked_file(live, _unit(live, item_id)["takes"][take_id])
    _check_edit_list(live, edit_list, selection)
    return latest, selection, settings


def record_build(manifest: Manifest, episode: str, project: Project, production_plan: dict,
                 edit_list: dict, output: Path, *, plan_files: dict[str, bytes | None],
                 signature: str, actor: str = "user", run_id: str | None = None) -> dict:
    """Фиксирует только завершённый монтаж с теми же входами, что на старте."""
    root = _root(manifest)
    _episode_dir(root, episode)
    fmt = edit_list.get("format")
    assembly_sha = production_plan.get("assembly", {}).get("input_sha")
    if fmt not in {"16x9", "9x16"} or not assembly_sha:
        raise TakeError(f"{episode}: нет согласованного формата или входов сборки")
    output = Path(output)
    properties = inspect_media(output, "final")
    sha = _sha(output)
    with _edit(manifest) as live:
        latest, selection, settings = verify_build_inputs(live, episode, project, production_plan,
                                                          edit_list, plan_files)
        audit = {}
        if run_id is not None:
            run = verify_build_run(live, episode, latest, fmt, run_id)
            if run["mode"] == "full":
                actor = "auto"
            audit = {"run_id": run_id, "mode": run["mode"],
                     "reason": f"Монтаж по принятому плану прогона {run_id}"}
        build_id = uuid4().hex
        folder = f"episodes/{episode}/builds/{build_id}"
        final = f"{folder}/final.mp4"
        live.stage_file(_path(root, final), output, expected_sha=sha)
        files = {name: (_stage_bytes(live, f"{folder}/plan/{name}", contents)
                        if contents is not None else None) for name, contents in plan_files.items()}
        sheet = _stage_bytes(live, f"{folder}/edit-list.json", _json_bytes(edit_list))
        approval = _plan_approval(plan_files, actor)
        assets = _archive_assets(live, episode, latest)
        plan_version_id = _record_plan_revision(live, episode, latest, actor=actor,
                                                plan_files=plan_files, assets=assets)
        snapshot = {"episode": episode, "build_id": build_id, "project": project.name,
                    "plan_sha": production_plan["plan_sha"], "assembly_sha": assembly_sha,
                    "selection": selection, "files": files, "edit_list": sheet, "settings": settings,
                    "assets": assets, "plan_version_id": plan_version_id,
                    "format": fmt, "render_signature": signature, "approval": approval, **audit}
        record = {"build_id": build_id, "episode": episode, "format": fmt,
                  "file": final, "sha256": sha, "properties": properties,
                  "plan_sha": snapshot["plan_sha"], "assembly_sha": assembly_sha, "plan_version_id": plan_version_id,
                  "render_signature": signature,
                  "created_at": _now(), "actor": actor, "restorable": True,
                  "snapshot": _stage_bytes(live, f"{folder}/snapshot.json", _json_bytes(snapshot)), **audit}
        live.data.setdefault("builds", {}).setdefault(episode, {})[build_id] = record
        live.data.setdefault("active_builds", {})[episode] = build_id
        _stage_final(live, episode, fmt, output, signature, sha)
    return deepcopy(record)


def _plan_approval(plan_files: dict[str, bytes | None], actor: str) -> dict:
    from factory.artifact import ArtifactError, split_frontmatter

    script = plan_files.get("script.md")
    if script:
        try:
            meta, _ = split_frontmatter(script.decode("utf-8").replace("\r\n", "\n"), "script.md")
            return {"author": meta.get("approved_by", actor),
                    "at": str(meta.get("approved_at") or _now())}
        except (ArtifactError, UnicodeError):
            pass
    return {"author": actor, "at": _now()}


def restore_build(project_dir: Path, episode: str, build_id: str) -> dict:
    """Восстанавливает входы серии и финал из проверенного снимка."""
    from factory.production_plan import build_plan

    root = Path(project_dir).resolve()
    folder = _episode_dir(root, episode)
    manifest = Manifest(root / "manifest.json")
    with _edit(manifest) as live:
        build = _build_metadata(live, episode).get(build_id)
        if not build or not build.get("restorable"):
            raise TakeError(f"{episode}: нет проверяемой сборки {build_id!r}")
        final = _checked_file(live, build)
        snapshot = json.loads(_checked_file(live, build["snapshot"]).read_bytes())
        if (snapshot["episode"] != episode or snapshot["build_id"] != build_id
                or snapshot["plan_sha"] != build["plan_sha"] or snapshot["format"] != build["format"]
                or snapshot["assembly_sha"] != build["assembly_sha"]):
            raise TakeError(f"{episode}: снимок не соответствует сборке {build_id}")
        assets = snapshot.get("assets", {})
        for entry in assets.values():
            _checked_asset(live, entry)
        sheet = json.loads(_checked_file(live, snapshot["edit_list"]).read_bytes())
        existing_plan = capture_plan_files(root, episode)
        for name in PLAN_FILES:
            file = snapshot["files"][name]
            # В памяти держим проверенные байты плана, чтобы вернуть ровно их.
            contents = _checked_file(live, file).read_bytes() if file else None
            previous = existing_plan[name]
            if contents != previous:
                live.stage_file(folder / name, contents, expected_sha=file["sha256"] if file else None,
                                expected_previous_sha=hashlib.sha256(previous).hexdigest() if previous is not None else None)
        selection = snapshot["selection"]
        _check_edit_list(live, sheet, selection)
        for item_id, take_id in selection.items():
            take = _unit(live, item_id).get("takes", {}).get(take_id)
            if (not item_id.startswith((f"{episode}/", "bible/voices/", "bible/characters/"))
                    or not take or take["status"] not in ACCEPTED):
                raise TakeError(f"{item_id}: выбранный дубль сборки недоступен")
            _checked_file(live, take)
        current = build_plan(root, episode, manifest=live)
        _record_plan_revision(live, episode, current, actor="user", plan_files=existing_plan)
        own = {item_id: take_id for item_id, take_id in selection.items() if item_id.startswith(f"{episode}/")}
        for item_id in own.keys() | _selected_ids(live, episode).keys():
            unit = _unit(live, item_id)
            if unit["selected"] != own.get(item_id):
                unit["selected"] = own.get(item_id)
                _bump_selection(unit)
                _mirror(live, item_id, unit)
        shared = {key: value for key, value in selection.items() if key not in own}
        per_episode = live.data.setdefault("restored_project", {})
        prior = per_episode.get(episode, {})
        prior_shared = prior.get("shared_selection", {})
        for item_id in shared.keys() | prior_shared.keys():
            unit = _unit(live, item_id)
            if unit and prior_shared.get(item_id, unit["selected"]) != shared.get(item_id, unit["selected"]):
                _bump_selection(unit, episode)
        restored = {"build_id": build_id, "settings": snapshot["settings"], "format": snapshot["format"],
                    "assets": assets, "shared_selection": shared,
                    "baseline": _project_settings(load_project(root / "project.json"))}
        if restored != {key: value for key, value in prior.items() if key != "at"}:
            per_episode[episode] = {**restored, "at": _now()}
        for run in live.data.get("runs", {}).values():
            if run["status"] == "active" and episode in run["episodes"]:
                run.update(status="stopped", finished_at=_now(), reason=f"Восстановлена версия серии {episode}")
        live.data.setdefault("active_builds", {})[episode] = build_id
        _stage_final(live, episode, build["format"], final, snapshot["render_signature"], build["sha256"])
    return {**deepcopy(build), "active": True}
