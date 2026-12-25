"""Действия автора для панели и CLI. Планирование и исполнение остаются в ядре."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import tempfile
from copy import deepcopy
from pathlib import Path, PurePosixPath, PureWindowsPath

from factory import production, takes
from factory.audio_plan import load_audio_plan
from factory.camera import normalize_camera, video_prompt
from factory.characters import Characters
from factory.manifest import Manifest, ManifestConflict, ManifestError
from factory.montage import _caption_policy, captions_on, format_for
from factory.preprod import episode_ids, episode_ref_ids
from factory.production_plan import (VOICE_PROFILE_FIELDS, build_plan, original_captions, resolve_segment_sync,
                                     wangp_voice_problem)
from factory.project import load_project
from factory.providers.base import ProviderError
from factory.safety import inside
from factory.shots import entry_id, is_plan_id, load_shots

MAX_UPLOAD_BYTES = 47 * 1024 * 1024
READ_ACTIONS = {"edits", "history", "builds", "worker", "loras"}
WRITE_ACTIONS = {"edit", "decide", "reshoot", "import", "restore", "migrate", "confirm-legacy",
                 "reconcile", "repeat-copy", "cancel-attempt", "worker"}

_FRAME_FIELDS = {"prompt", "camera", "action", "lora_exception"}
_SEGMENT_FIELDS = _FRAME_FIELDS | {"sync", "voice_line_id", "fps", "num_frames", "duration", "sound"}
_VOICE_FIELDS = {"text", "speaker_id", "direction", "offset", "segment_id", "allow_cross_cut"}
_CHARACTER_FIELDS = {"name", "appearance", "approved", "aliases", "loras"}
_PROFILE_FIELDS = set(VOICE_PROFILE_FIELDS)
_LORA_FIELDS = {"id", "file", "sha256", "version", "strength", "trigger", "required", "stage", "stages", "models", "group"}


class AuthorError(ManifestError):
    pass


def _name(value, label: str) -> str:
    if not is_plan_id(value) or PureWindowsPath(value).is_reserved():
        raise AuthorError(f"некорректное имя {label}")
    return value


def _id(value, label: str) -> str:
    if not is_plan_id(value):
        raise AuthorError(f"укажите ID {label}")
    return value


def _object(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise AuthorError(f"{label}: требуется объект")
    return value


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthorError(f"{label}: требуется непустой текст")
    return value


def _number(value, label: str, *, minimum: float = 0, strictly: bool = False) -> float:
    if (type(value) not in {int, float} or not math.isfinite(value)
            or value < minimum or (strictly and value == minimum)):
        raise AuthorError(f"{label}: некорректное число")
    return value


def _only(value: dict, fields: set[str], label: str) -> None:
    if unknown := set(value) - fields:
        raise AuthorError(f"{label}: недоступны поля {', '.join(sorted(unknown))}")


def _project(projects_root: Path, value) -> Path:
    root = Path(projects_root).resolve()
    project = root / _name(value, "проекта")
    brief = project / "project.json"
    if not inside(root, project) or not inside(project, brief) or not brief.is_file():
        raise AuthorError("проект не найден")
    return project.resolve()


def _check_episode(root: Path, value) -> tuple[str, Path]:
    episode = _name(value, "серии")
    folder = takes._episode_dir(root, episode)
    if episode not in episode_ids(root):
        raise AuthorError("нет такой серии проекта")
    return episode, folder


def _manifest(root: Path) -> Manifest:
    return Manifest(takes._path(root, "manifest.json"))


def _episode_item(root: Path, episode: str, value) -> str:
    if not isinstance(value, str):
        raise AuthorError("нужен идентификатор единицы")
    parts = value.split("/")
    if len(parts) != 3 or not all(is_plan_id(part) for part in parts):
        raise AuthorError("некорректный идентификатор единицы")
    scope, kind, _ = parts
    if scope == episode and kind in {"storyboard", "segments", "lipsync", "audio", "foley"}:
        return value
    if scope == "bible" and kind in {"characters", "voices"}:
        shared = {unit["item_id"] for unit in build_plan(root, episode)["units"]}
        shared.update(episode_ref_ids(root, episode))
        choices = _manifest(root).data.get("migration_conflicts", {}).get(value, [])
        if value in shared or any(choice in shared for choice in choices):
            return value
    raise AuthorError("единица не относится к этой серии")


def _read_edit_files(root: Path, episode: str) -> tuple[dict[str, Path], dict, dict]:
    paths = {"project": takes._path(root, "project.json"),
             "shots": takes._path(root, f"episodes/{episode}/shots.json"),
             "audio": takes._path(root, f"episodes/{episode}/audio.json")}
    data = {key: path.read_bytes() if path.is_file() else None for key, path in paths.items()}
    documents = {key: _object(json.loads(value), key) if value is not None else {} for key, value in data.items()}
    sums = {key: hashlib.sha256(value).hexdigest() if value is not None else None
            for key, value in data.items()}
    return paths, documents, sums


def _revision(sums: dict, manifest: Manifest, episode: str) -> str:
    restored = manifest.data.get("restored_project", {}).get(episode, {})
    return hashlib.sha256(takes._json_bytes({**sums, "restored_at": restored.get("at")})).hexdigest()


def _view_fields(source: dict, allowed: set[str]) -> dict:
    return {key: deepcopy(source[key]) for key in source.keys() & allowed}


def _characters(root: Path, episode: str, manifest: Manifest, profiles: dict) -> Characters:
    return Characters(root, profiles, asset_path=lambda path: takes.episode_asset_path(manifest, episode, path))


def _edits(root: Path, episode: str) -> dict:
    _, documents, sha = _read_edit_files(root, episode)
    manifest = _manifest(root)
    raw = takes.load_episode_project(root, episode, manifest).raw
    frames = [{"id": entry_id(row), "n": row["n"], **_view_fields(row, _FRAME_FIELDS)}
              for row in documents["shots"].get("frames", [])]
    segments = [{"id": entry_id(row), "n": row["n"], **_view_fields(row, _SEGMENT_FIELDS)}
                for row in documents["shots"].get("segments", [])]
    numbers = {row["n"]: row["id"] for row in (segments or frames)}
    voices = [{"id": row["id"], "speaker_id": row.get("speaker_id", row.get("speaker")),
               "segment_id": row.get("segment_id", numbers.get(row.get("segment"), row.get("segment"))),
               **_view_fields(row, _VOICE_FIELDS)} for row in documents["audio"].get("voice_lines", [])]
    cast = _characters(root, episode, manifest, raw.get("character_profiles") or {})
    character_ids = set(cast.profiles)
    shared = set()
    if takes.is_versioned(manifest):
        plan = build_plan(root, episode)
        character_ids.update(unit["item_id"].rsplit("/", 1)[-1] for unit in plan["units"]
                             if unit["kind"] == "character_ref")
        shared = {unit["item_id"] for unit in plan["units"]} | episode_ref_ids(root, episode)
    characters = {key: _view_fields(cast.card(key), _CHARACTER_FIELDS) for key in sorted(character_ids)}
    return {"revision": _revision(sha, manifest, episode), "episode": episode, "versioned": takes.is_versioned(manifest),
            "voice_lines": voices, "frames": frames, "segments": segments, "characters": characters,
            "migration_conflicts": {key: targets for key, targets in manifest.data.get("migration_conflicts", {}).items()
                                    if key.startswith(f"{episode}/") or key in shared
                                    or any(target in shared for target in targets)},
            "voice_profiles": {key: _view_fields(value, _PROFILE_FIELDS)
                               for key, value in (raw.get("voice_profiles") or {}).items() if isinstance(value, dict)},
            "voice_queue": [_view_fields(value, _PROFILE_FIELDS)
                            for value in (raw.get("voice_queue") or []) if isinstance(value, dict)]}


def _safe_data(value):
    if isinstance(value, str):
        return production._redact(value)
    if isinstance(value, list):
        return [_safe_data(entry) for entry in value]
    if isinstance(value, dict):
        return {key: _safe_data(entry) for key, entry in value.items()
                if key.lower() not in {"key", "api_key", "token", "authorization", "password", "secret"}}
    return value


def _media(root: Path, row: dict | None) -> dict | None:
    if not row:
        return row
    row = deepcopy(row)
    if row.get("file"):
        path = root / row["file"]
        row["file"] = path.resolve().relative_to(root).as_posix() if inside(root, path) and path.is_file() else None
    return _safe_data(row)


def _history(root: Path, episode: str, item_id: str) -> dict:
    manifest = _manifest(root)
    plan = build_plan(root, episode, manifest=manifest)
    unit_in_plan = next((unit for unit in plan["units"] if unit["item_id"] == item_id), {})
    info = takes.item_history(manifest, item_id, episode=episode, input_sha=unit_in_plan.get("input_sha"))
    info["plan_sha"] = plan.get("plan_sha")
    if info["migration_choices"] and info["selected"] is None:
        unit = takes._unit(manifest, item_id)
        old = unit.get("takes", {}).get(unit.get("selected"))
        if old is not None:
            info["selected"] = takes._take_view(manifest, unit, old, episode=episode)
    attempts = {attempt["attempt_id"]: attempt for attempt in info["attempts"]}

    def show(take):
        if not take:
            return None
        attempt = attempts.get(take.get("attempt_id"), {})
        return _media(root, {**take, "input_versions": attempt.get("request", {}).get("inputs", []),
                             "request_params": attempt.get("request", {}).get("params", {}),
                             "lora_omitted": attempt.get("request", {}).get("lora_omitted", []),
                             "warnings": attempt.get("request", {}).get("warnings", []),
                             "plan_sha": attempt.get("plan_sha")})

    info["selected"] = show(info["selected"])
    info["candidates"] = [show(take) for take in takes.list_candidates(manifest, item_id, episode=episode)]
    info["takes"] = [show(take) for take in info["takes"]]
    info["attempts"] = _safe_data(info["attempts"])
    return info


def _worker(operation: str | None = None) -> dict:
    from factory.providers import wangp

    try:
        if operation is None:
            return _safe_data(wangp.worker_status())
        if operation == "start":
            return _safe_data(wangp.start_worker())
        if operation == "stop":
            return _safe_data(wangp.stop_worker())
    except ProviderError as exc:
        raise AuthorError(production._safe(exc)) from exc
    raise AuthorError("для WanGP укажите действие start или stop")


def _known_wangp_models(project) -> set[str]:
    return {model for role in ("image", "video")
            if getattr(project, f"{role}_provider") == "wangp"
            and isinstance(model := getattr(project, f"{role}_model"), str) and model}


def _loras(root: Path, episode: str, model) -> list[dict]:
    from factory.providers import wangp

    if not isinstance(model, str) or model not in _known_wangp_models(takes.load_episode_project(root, episode)):
        raise AuthorError("выберите назначенную проекту модель WanGP")
    try:
        return _safe_data(wangp.list_loras(model))
    except ProviderError as exc:
        raise AuthorError(production._safe(exc)) from exc


def read_action(root: Path, episode: str, action: str, values: dict) -> dict:
    root = Path(root).resolve()
    _check_episode(root, episode)
    if action == "edits":
        return _safe_data(_edits(root, episode))
    if action == "builds":
        return {"builds": [_media(root, row) for row in takes.list_builds(root, episode)]}
    if action == "history":
        return _history(root, episode, _episode_item(root, episode, values.get("item_id")))
    if action == "worker":
        return _worker()
    if action == "loras":
        return {"loras": _loras(root, episode, values.get("model"))}
    raise AuthorError("нет такого действия просмотра")


def get(projects_root: Path, action: str, query: dict) -> dict:
    return read_action(_project(projects_root, query.get("project")), query.get("episode"), action, query)


def _safe_rel(value: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise AuthorError(f"{label}: укажите путь из каталога адаптеров")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if windows.anchor or posix.anchor or ".." in posix.parts or ":" in value:
        raise AuthorError(f"{label}: путь должен находиться в локальном каталоге адаптеров")
    return posix.as_posix()


def _validate_loras(root: Path, episode: str, entries, before: list) -> list[dict]:
    if not isinstance(entries, list):
        raise AuthorError("LoRA: нужен список привязок")
    known = None
    result = []
    identities = set()
    for row in entries:
        entry = _object(row, "привязка LoRA")
        _only(entry, _LORA_FIELDS, "привязка LoRA")
        adapter = _id(entry.get("id"), "LoRA")
        file = _safe_rel(entry.get("file", adapter), "LoRA")
        sha = entry.get("sha256")
        version = entry.get("version")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha) or not (
                type(version) in {int, str} and str(version).strip()):
            raise AuthorError(f"LoRA {adapter}: подтвердите версию и SHA-256")
        stages = entry.get("stages", [entry.get("stage")])
        if (not isinstance(stages, list) or not stages or
                any(stage not in ("portrait", "image", "video") for stage in stages)):
            raise AuthorError(f"LoRA {adapter}: укажите стадии portrait, image или video")
        if any((adapter, stage) in identities for stage in stages):
            raise AuthorError(f"LoRA {adapter}: повтор стадии")
        identities.update((adapter, stage) for stage in stages)
        if "required" in entry and type(entry["required"]) is not bool:
            raise AuthorError("LoRA: required должен быть true или false")
        if "strength" in entry:
            _number(entry["strength"], "сила LoRA")
        if entry.get("trigger") is not None:
            _text(entry["trigger"], "триггер LoRA")
        binding = {**entry, "file": file, "sha256": sha.lower(), "stages": stages}
        binding.pop("stage", None)
        existing = any(isinstance(old, dict) and all(old.get(key) == binding[key]
                       for key in ("id", "file", "sha256", "version")) for old in before)
        if not existing:
            if known is None:
                models = _known_wangp_models(takes.load_episode_project(root, episode))
                known = [row for model in models for row in _loras(root, episode, model)]
            matches = [row for row in known if all(row.get(key) == binding[key]
                        for key in ("id", "file", "sha256", "version"))]
            if not matches:
                raise AuthorError(f"LoRA {adapter}: выберите файл и версию из каталога WanGP")
            binding["models"] = sorted({model for match in matches for model in match["models"]})
        result.append(binding)
    return result


def _profile(value, models) -> dict:
    profile = _object(value, "профиль голоса")
    _only(profile, _PROFILE_FIELDS, "профиль голоса")
    provider = profile.get("provider", "voicestudio")
    if provider not in ("voicestudio", "wangp"):
        raise AuthorError("выберите локальный профиль VoiceStudio или пресет WanGP")
    for name in ("engine", "profile_id"):
        _text(profile.get(name), name)
    version = profile.get("revision")
    if type(version) not in {int, str} or not str(version).strip():
        raise AuthorError("укажите ревизию сохранённого профиля")
    if "engine_version" in profile:
        version = profile["engine_version"]
        if type(version) not in {int, str} or not str(version).strip():
            raise AuthorError("укажите версию движка сохранённого профиля")
    if "supports_direction" in profile and type(profile["supports_direction"]) is not bool:
        raise AuthorError("признак поддержки ремарки должен быть true или false")
    if profile.get("profile_sha") is not None and (not isinstance(profile["profile_sha"], str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", profile["profile_sha"])):
        raise AuthorError("укажите SHA-256 сохранённого профиля")
    if "sample_text" in profile:
        _text(profile["sample_text"], "текст пробы")
    if provider == "wangp" and (issue := wangp_voice_problem(profile, models)):
        raise AuthorError(issue)
    return profile


def _update(row: dict, changes: dict) -> None:
    for key, value in changes.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value


def _entry(rows, key: str, *, numbered: bool = True) -> dict:
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise AuthorError("план содержит неверный список единиц")
    row = next((row for row in rows if (entry_id(row) if numbered else row.get("id")) == key), None)
    if row is None:
        raise AuthorError(f"в плане нет единицы {key!r}")
    return row


def _scene_voices(row: dict, voices: list[dict]) -> list[dict]:
    if not isinstance(voices, list) or not all(isinstance(voice, dict) and is_plan_id(voice.get("id"))
                                              for voice in voices):
        raise AuthorError("план содержит неверный список реплик")
    return [voice for voice in voices if voice.get("segment_id", voice.get("segment")) in (entry_id(row), row["n"])]


def _validate_link(row: dict, voices: list[dict]) -> None:
    _, _, problems = resolve_segment_sync(row, _scene_voices(row, voices))
    if problems:
        raise AuthorError(problems[0])


def _validate_exception(root: Path, episode: str, scope: str, item: dict, shots: dict) -> None:
    value = item.get("lora_exception")
    if value is None:
        return
    exception = _object(value, "исключение LoRA")
    _only(exception, {"stage", "omit", "confirmed", "scope_sha"}, "исключение LoRA")
    stage = "image" if scope == "frame" else "video"
    omitted = exception.get("omit")
    item_id = f"{episode}/{'storyboard' if scope == 'frame' else 'segments'}/{entry_id(item)}"
    unit = next((unit for unit in build_plan(root, episode, shots_override=shots)["units"]
                 if unit["item_id"] == item_id), {})
    characters = unit.get("characters", [])
    if (exception.get("stage") != stage or exception.get("confirmed") is not True
            or not isinstance(omitted, list) or not omitted or not all(is_plan_id(key) for key in omitted)
            or len(characters) < 2):
        raise AuthorError("подтвердите исключение конкретных LoRA для общей сцены и этой стадии")
    manifest = _manifest(root)
    project = takes.load_episode_project(root, episode, manifest)
    cast = _characters(root, episode, manifest, project.raw.get("character_profiles") or {})
    known = {binding.get("id") for character in characters for binding in cast.card(character).get("loras", [])
             if isinstance(binding, dict) and stage in binding.get("stages", [binding.get("stage")])}
    if set(omitted) - known or not unit.get("lora_scope_sha"):
        raise AuthorError("исключение должно ссылаться на назначенные этой сцене LoRA")
    exception["scope_sha"] = unit["lora_scope_sha"]


def _validate_sound(root: Path, episode: str, manifest: Manifest, row: dict, shots: dict, audio: dict) -> None:
    sound = _object(row.get("sound"), "звук отрезка")
    _only(sound, {"mode", "take_id", "confirmed", "replace", "volume", "subtitles", "captions"}, "звук отрезка")
    mode = sound.get("mode")
    if mode == "project":
        row["sound"] = {"mode": "project"}
        return
    if mode not in ("original", "background"):
        raise AuthorError("выберите режим звука project, original или background")
    project = takes.load_episode_project(root, episode, manifest)
    plan = build_plan(root, episode, project_override=project, shots_override=shots,
                      audio_override=audio, manifest=manifest)
    current = next((scene for scene in plan["segments"] if scene["id"] == entry_id(row)), None)
    if current is None:
        raise AuthorError("сначала выберите видео для текущего способа съёмки")
    effective = current["sound"]
    if effective["mode"] != mode:
        raise AuthorError(effective.get("reason", "режим звука не подтверждён"))
    if mode == "original":
        captions = sound.get("captions", [])
        if isinstance(captions, list):
            for caption in captions:
                _only(_object(caption, "субтитр"), {"text", "offset", "duration"}, "субтитр")
        try:
            knowledge = production.KNOWLEDGE_DIR
            original_captions(sound, current["duration"], displayed=captions_on(project, format_for(project), knowledge),
                              required=_caption_policy(project, knowledge) == "always")
        except ValueError as exc:
            raise AuthorError(str(exc)) from exc
    row["sound"] = effective


def _validate_documents(root: Path, episode: str, documents: dict, changed: str) -> tuple[dict, dict] | None:
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        if changed == "project":
            file = temp / "project.json"
            file.write_bytes(takes._json_bytes(documents["project"]))
            load_project(file)
            return
        file = temp / "shots.json"
        file.write_bytes(takes._json_bytes(documents["shots"]))
        shots = load_shots(file, root, episode, check_ref_files=False)
        file = temp / "audio.json"
        file.write_bytes(takes._json_bytes(documents["audio"]))
        audio = load_audio_plan(file, shots, schema_version=documents["project"].get("schema_version", 1),
                                strict_legacy_lipsync=False)
        return shots, audio


def _edit_plan(root: Path, episode: str, documents: dict, scope: str,
               key: str, changes: dict) -> tuple[str, ...]:
    if scope == "voice_line":
        _only(changes, _VOICE_FIELDS, "реплика")
        row = _entry(documents["audio"].get("voice_lines", []), key, numbered=False)
        _update(row, changes)
        _text(row.get("text"), "текст реплики")
        speaker = _id(row.get("speaker_id", row.get("speaker")), "говорящего")
        if "allow_cross_cut" in row and (type(row["allow_cross_cut"]) is not bool
                                         or (row["allow_cross_cut"] and speaker != "narrator")):
            raise AuthorError("переход между сценами разрешён только диктору")
        if row.get("direction") is not None:
            _text(row["direction"], "ремарка")
        if "offset" in row:
            _number(row["offset"], "смещение реплики")
        if "segment_id" in row:
            _id(row["segment_id"], "отрезка")
        for segment in documents["shots"].get("segments", []):
            if segment.get("voice_line_id") == key:
                if row.get("allow_cross_cut") and segment.get("sync") in {"lipsync", "audio_driven"}:
                    raise AuthorError("синхронизируемая реплика не может переходить между сценами")
                _validate_link(segment, documents["audio"]["voice_lines"])
        return ("audio",)
    _only(changes, _FRAME_FIELDS if scope == "frame" else _SEGMENT_FIELDS, "сцена")
    rows = documents["shots"].get("frames" if scope == "frame" else "segments", [])
    row = _entry(rows, key)
    _update(row, changes)
    action = row.get("action", row.get("character_action"))
    if action is not None:
        _text(action, "действие героя")
    _text(row.get("prompt"), "подсказка")
    camera = normalize_camera(row.get("camera"), still=scope == "frame")
    changed = ("shots",)
    if scope == "segment":
        video_prompt(row["prompt"], action, camera)
        if changes.keys() & {"sync", "voice_line_id"}:
            voices = documents["audio"].get("voice_lines", [])
            marked = [voice for voice in _scene_voices(row, voices) if voice.get("lipsync") is True]
            if changes.get("sync") == "none" and changes.get("voice_line_id") is None:
                row.pop("voice_line_id", None)
                for voice in marked:
                    voice.pop("lipsync")
            elif (changes.get("sync") == "audio_driven" and len(marked) == 1
                  and marked[0]["id"] == row.get("voice_line_id")):
                marked[0].pop("lipsync")
            if any("lipsync" not in voice for voice in marked):
                changed = ("shots", "audio")
            _validate_link(row, voices)
        for name in ("fps", "duration"):
            if name in row:
                _number(row[name], name, strictly=True)
        if "num_frames" in row and (type(row["num_frames"]) is not int or row["num_frames"] <= 0):
            raise AuthorError("num_frames: нужно положительное целое число")
        if {"fps", "duration", "num_frames"} <= row.keys() and abs(
                row["duration"] - row["num_frames"] / row["fps"]) > 0.5 / row["fps"] + 1e-9:
            raise AuthorError("число кадров не соответствует FPS и длительности")
    if "lora_exception" in changes:
        _validate_exception(root, episode, scope, row, documents["shots"])
    return changed


def _edit_project(root: Path, episode: str, live: Manifest, raw: dict, scope: str, key: str | None,
                  changes: dict) -> None:
    restored = live.data.get("restored_project", {}).get(episode)
    effective = takes.load_episode_project(root, episode, live).raw if restored else raw
    setting = {"voice_profile": "voice_profiles", "voice_queue": "voice_queue", "character": "character_profiles"}[scope]
    if scope == "voice_profile":
        profiles = _object(raw.setdefault(setting, {}), "профили голосов")
        if changes == {"profile": None}:
            profiles.pop(key, None)
        else:
            profiles[key] = _profile(changes, effective.get("models"))
    elif scope == "voice_queue":
        _only(changes, {"profiles"}, "очередь голосов")
        value = changes.get("profiles")
        if not isinstance(value, list):
            raise AuthorError("очередь голосов: нужен список профилей")
        queue = [_profile(row, effective.get("models")) for row in value]
        identities = {(row.get("provider", "voicestudio"), row["engine"], row["profile_id"]) for row in queue}
        if len(identities) != len(queue):
            raise AuthorError("один профиль повторяется в очереди голосов")
        raw[setting] = queue
    else:
        _only(changes, _CHARACTER_FIELDS, "карточка персонажа")
        cast = _object(raw.setdefault(setting, {}), "карточки персонажей")
        row = _object(cast.setdefault(key, {}), "карточка персонажа")
        prior = row
        if restored:
            prior = _characters(root, episode, live, effective.get(setting) or {}).card(key)
            changes = {name: value for name, value in changes.items() if value != prior.get(name)}
        if "loras" in changes:
            previous = prior.get("loras", [])
            changes["loras"] = _validate_loras(root, episode, changes["loras"], previous)
        for name in ("name", "appearance"):
            if name in changes:
                _text(changes[name], name)
        if "approved" in changes and type(changes["approved"]) is not bool:
            raise AuthorError("для утверждения внешности нужен true или false")
        if "aliases" in changes and (not isinstance(changes["aliases"], list)
                                     or not all(is_plan_id(name) for name in changes["aliases"])):
            raise AuthorError("псевдонимы должны быть списком допустимых имён")
        if changes.get("appearance") and changes["appearance"] != prior.get("appearance"):
            changes["appearance_revision"] = hashlib.sha256(changes["appearance"].encode()).hexdigest()
        _update(row, changes)
    if not restored:
        return
    saved, baseline = restored["settings"]["raw"], restored["baseline"]["raw"]
    if scope == "voice_queue":
        saved[setting] = deepcopy(raw[setting])
        baseline[setting] = deepcopy(raw[setting])
    else:
        saved_profiles = saved.setdefault(setting, {})
        baseline_profiles = baseline.setdefault(setting, {})
        if key in raw[setting]:
            if scope == "character":
                merged = deepcopy((effective.get(setting) or {}).get(key, {}))
                _update(merged, changes)
                saved_profiles[key] = merged
            else:
                saved_profiles[key] = deepcopy(raw[setting][key])
            baseline_profiles[key] = deepcopy(raw[setting][key])
        else:
            saved_profiles.pop(key, None)
            baseline_profiles.pop(key, None)
    restored["at"] = takes._now()


def _edit(root: Path, episode: str, manifest: Manifest, values: dict) -> dict:
    scope = values.get("scope")
    if scope not in ("voice_line", "frame", "segment", "character", "voice_profile", "voice_queue"):
        raise AuthorError("неизвестная область редактирования")
    key = _id(values.get("id"), "единицы") if scope != "voice_queue" else None
    changes = deepcopy(_object(values.get("changes"), "изменения"))
    with manifest.edit() as live:
        paths, documents, sums = _read_edit_files(root, episode)
        if _revision(sums, live, episode) != values.get("revision"):
            raise ManifestConflict("план изменился, обновите форму")
        if not takes.is_versioned(live):
            raise AuthorError("прежний проект доступен для просмотра. Для редактирования сначала перенесите его")
        if scope in {"voice_line", "frame", "segment"}:
            changed = _edit_plan(root, episode, documents, scope, key, changes)
        else:
            _edit_project(root, episode, live, documents["project"], scope, key, changes)
            changed = ("project",)
        parsed = _validate_documents(root, episode, documents, changed[0])
        if scope == "segment" and changes.get("sound") is not None:
            _validate_sound(root, episode, live, _entry(documents["shots"]["segments"], key), *parsed)
        for name in changed:
            live.stage_file(paths[name], takes._json_bytes(documents[name]), expected_previous_sha=sums[name])
    return read_action(root, episode, "edits", {})


def _selection_revision(values: dict, *, required: bool = True) -> int | None:
    value = values.get("selection_revision")
    if value is None and not required:
        return None
    if type(value) is not int or value < 0:
        raise AuthorError("укажите ревизию выбранного дубля")
    return value


def import_path(root: Path, episode: str, item_id: str, source: Path, *, input_sha: str,
                selection_revision: int | None = None) -> dict:
    """Локальный CLI передаёт путь, HTTP использует собственную временную копию."""
    root = Path(root).resolve()
    _check_episode(root, episode)
    item_id = _episode_item(root, episode, item_id)
    manifest = _manifest(root)
    if not takes.is_versioned(manifest):
        raise AuthorError("сначала перенесите прежний проект")
    unit = next((unit for unit in build_plan(root, episode, manifest=manifest)["units"]
                 if unit["item_id"] == item_id), None)
    if not unit or not input_sha or unit.get("input_sha") != input_sha:
        raise ManifestConflict("входы для импорта изменились, обновите план")
    take = takes.import_take(manifest, item_id, unit["kind"], source, input_sha=input_sha, episode=episode,
                             selection_revision=selection_revision)
    return _media(root, take)


def _upload(root: Path, episode: str, item_id: str, values: dict) -> dict:
    _only(values, {"project", "episode", "item_id", "input_sha", "name", "data", "selection_revision"}, "импорт")
    name = _name(values.get("name"), "файла")
    if not Path(name).suffix:
        raise AuthorError("укажите расширение файла")
    raw = values.get("data")
    limit_message = f"загрузите файл размером до {MAX_UPLOAD_BYTES // (1024 * 1024)} МиБ"
    if not isinstance(raw, str) or not raw or len(raw) > (MAX_UPLOAD_BYTES + 2) // 3 * 4:
        raise AuthorError(limit_message)
    try:
        content = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error):
        raise AuthorError("не удалось прочитать данные загружаемого файла") from None
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise AuthorError(limit_message)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / name
        source.write_bytes(content)
        return import_path(root, episode, item_id, source, input_sha=values.get("input_sha"),
                           selection_revision=_selection_revision(values, required=False))


def write_action(root: Path, episode: str, action: str, values: dict) -> dict:
    root = Path(root).resolve()
    _check_episode(root, episode)
    manifest = _manifest(root)
    if action == "edit":
        return _edit(root, episode, manifest, values)
    if action == "worker":
        return _worker(_text(values.get("operation"), "действие WanGP"))
    if action == "restore":
        return _media(root, takes.restore_build(root, episode, _id(values.get("build_id"), "сборки")))
    if action == "migrate":
        takes.activate_project_v2(manifest)
        return {"versioned": True, "builds": [_media(root, build) for build in takes.list_builds(root, episode)],
                "migration_conflicts": deepcopy(manifest.data.get("migration_conflicts", {}))}
    if action not in WRITE_ACTIONS:
        raise AuthorError("нет такого действия автора")
    if not takes.is_versioned(manifest):
        raise AuthorError("сначала перенесите прежний проект")
    item_id = _episode_item(root, episode, values.get("item_id"))
    if action == "import":
        return _upload(root, episode, item_id, values)
    if action == "reshoot":
        takes.request_reshoot(manifest, item_id, reason=str(values.get("reason") or ""),
                              selection_revision=_selection_revision(values, required=False),
                              input_sha=values.get("input_sha"), episode=episode)
        return _history(root, episode, item_id)
    if action == "decide":
        decision = values.get("decision")
        if decision not in ("accept", "accept-notes", "reject"):
            raise AuthorError("укажите решение по дублю")
        input_sha = values.get("input_sha")
        if decision != "reject" or input_sha is not None:
            _text(input_sha, "отпечаток входов")
        if "input_sha" not in values:
            raise AuthorError("укажите отпечаток входов")
        take = takes.decide(manifest, item_id, _id(values.get("take_id"), "дубля"), decision,
                            reason=str(values.get("reason") or ""), input_sha=input_sha,
                            selection_revision=_selection_revision(values), episode=episode)
        return _media(root, take)
    if action == "confirm-legacy":
        target = values.get("target_id")
        if target is not None:
            target = _episode_item(root, episode, target)
        take_id = _id(values["take_id"], "дубля") if values.get("take_id") is not None else None
        take = takes.confirm_legacy(manifest, target or item_id, episode=episode,
                                    input_sha=_text(values.get("input_sha"), "отпечаток входов"),
                                    take_id=take_id, previous_id=item_id if target is not None else None,
                                    selection_revision=_selection_revision(values, required=False),
                                    plan_sha=values.get("plan_sha"))
        return _media(root, take)
    attempt_id = _id(values.get("attempt_id"), "попытки")
    _, attempt = takes._attempt(manifest, item_id, attempt_id)
    if attempt["episode"] != episode:
        raise AuthorError("попытка относится к другой серии")
    if attempt.get("request", {}).get("origin") == "import":
        if action == "cancel-attempt":
            return _safe_data(takes.cancel_import(manifest, episode, item_id, attempt_id))
        if action == "reconcile" and values.get("outcome"):
            raise AuthorError("у импорта нет внешнего заказа или списания")
        updated, take = takes.retry_import(manifest, episode, item_id, attempt_id)
        return _safe_data({**updated, "take": _media(root, take)})
    if action == "cancel-attempt":
        updated = production.cancel_attempt(root, episode, item_id, attempt_id)
    elif action == "reconcile" and values.get("outcome"):
        params = {"outcome": values["outcome"], "external_id": values.get("external_id"),
                  "actual_cost_usd": values.get("actual_cost_usd")}
        if values["outcome"] == "allow_retry":
            if values.get("acknowledge_duplicate") is not True:
                raise AuthorError("подтвердите возможность повторного заказа и списания")
            params["acknowledge_duplicate"] = True
        updated = production.resolve_unknown(root, episode, item_id, attempt_id, **params)
    else:
        updated = production.reconcile_attempt(root, episode, item_id, attempt_id)
    return _safe_data({**updated, "take": _media(root, updated.get("take"))})


def post(projects_root: Path, action: str, body: dict) -> dict:
    return write_action(_project(projects_root, body.get("project")), body.get("episode"), action, body)
