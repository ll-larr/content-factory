"""План материалов серии и проверка актуальности по фактическим входам."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from factory.artifact import ArtifactError, canonical_block, load_artifact
from factory.audio_plan import AudioPlanError, load_audio_plan
from factory.camera import CameraError, normalize_camera, video_prompt
from factory.characters import CharacterError, Characters, file_sha, select_loras, with_triggers
from factory.manifest import Manifest, ManifestError
from factory.models import MODEL_DIRS, all_cards
from factory.preprod import episode_cast
from factory.project import ProjectError, WAVESPEED_AUTO_MODELS
from factory.prompts import PLACEHOLDER_ANY, PromptError
from factory.providers.wavespeed import WaveSpeedProvider
from factory.safety import inside
from factory.scene_models import choose_scene_model, with_pending_media
from factory.shots import ShotsError, entry_id, is_plan_id, load_shots, stills_mode
from factory.takes import (active_attempt, episode_asset_path, inspect_media, is_versioned, list_candidates,
                           load_episode_project, reshoot_requested, selected_item)


_ROLES = {"voice_lines": "tts", "music_cues": "music", "sfx": "sfx", "foley": "foley"}
_VISUAL = {"image", "video"}
_MEDIA = {"start_frame", "end_frame", "video", "audio"}
_REPLACE_TRACKS = {"music", "sfx", "ambience", "foley"}
_SYNC = {"none", "lipsync", "audio_driven"}
_EPSILON = 1e-6
VOICE_PROFILE_FIELDS = ("provider", "engine", "engine_version", "profile_id", "revision", "sample_text",
                        "supports_direction", "profile_sha")
_INTENT_FIELDS = ("type", "genre", "format", "visual_mode", "language", "models", "resolution",
                  "quality_mode", "fps", "num_frames", "segment_seconds", "voice_profiles", "character_profiles",
                  "mix", "target_lufs", "captions", "shorts", "editorial", "stills", "style", "schema_version")
_CAPABILITIES = {
    "supports_start_frame", "supports_end_frame", "supports_start_end", "supports_start_end_frame",
    "supports_refs", "supports_audio_input", "supports_video_input", "supports_lora", "max_loras",
    "lora_groups", "lora_strength_range", "allowed_durations", "allowed_frame_counts",
    "max_clip_seconds", "fps", "resolutions", "supports_direction",
}
_VOICE_ALIASES = {"alloy", "ash", "ballad", "coral", "default", "echo", "fable", "nova", "onyx",
                  "sage", "shimmer", "verse"}


@lru_cache(maxsize=4)
def _catalog(knowledge: Path, revision: tuple) -> list[dict]:
    return all_cards(knowledge)


def _sha(data) -> str:
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                         default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _number(value, *, zero: bool = False) -> bool:
    if type(value) not in (int, float) or not (value >= 0 if zero else value > 0):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _revision(value) -> bool:
    return type(value) is int or _text(value)


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _frame_links(segment: dict) -> dict:
    return {field: segment.get(f"{field}_id", segment.get(field))
            for field in ("start_frame", "end_frame") if field in segment or f"{field}_id" in segment}


def _spoken_line(line: dict) -> bool:
    speaker = line.get("speaker_id", line.get("speaker"))
    return line.get("lipsync") is True or (
        _text(speaker) and speaker.casefold().strip() not in
        {"narrator", "voiceover", "voice-over", "narration", "диктор", "рассказчик", "закадровый голос"}
    )


def wangp_voice_problem(profile: dict, models: dict) -> str | None:
    selected = _object(_object(_object(models).get("audio")).get("tts"))
    if selected.get("provider") != "wangp" or not _text(selected.get("model")):
        return "Выберите модель озвучки WanGP в разделе «Модели»"
    if profile.get("engine") != selected["model"]:
        return "Движок пресета WanGP отличается от выбранной модели озвучки"
    version = selected.get("version")
    if not _revision(version) or any(type(profile.get(field)) is not type(version) or profile[field] != version
                                     for field in ("engine_version", "revision")):
        return "Выберите пресет заново для текущей версии модели WanGP"
    capabilities = _object(selected.get("capabilities"))
    voices = capabilities.get("voices")
    if (not isinstance(voices, list) or not _text(profile.get("profile_id"))
            or profile["profile_id"] not in voices):
        return "Укажите точный ID из списка пресетов выбранной модели WanGP"
    direction = capabilities.get("supports_direction")
    if type(direction) is not bool or profile.get("supports_direction") is not direction:
        return "Поддержка ремарки должна совпадать с возможностями модели WanGP"
    if profile.get("profile_sha") is not None:
        return "Ревизию пресета WanGP подтверждает версия выбранной модели"
    return None


def _overshoot(offset: float, length: float | None, duration: float | None) -> str | None:
    if length is None or duration is None:
        return None
    excess = offset + length - duration
    if excess > _EPSILON:
        return (f"Речь длится {length:g} с с началом на {offset:g} с и выходит за отрезок "
                f"{duration:g} с на {excess:.3g} с. Измените текст, смещение или длительность "
                "либо разделите сцену")
    return None


def effective_segment_sound(sound: dict | None, selected: dict | None) -> dict:
    """Встроенная дорожка действует только для явно утверждённого дубля со звуком."""
    sound = _object(sound)
    mode = sound.get("mode", "project")
    if mode == "project":
        return {"mode": "project"}
    if mode not in ("original", "background"):
        return {"mode": "project", "reason": "неизвестный режим звука"}
    if not selected or not selected.get("take_id") or selected["take_id"] != sound.get("take_id"):
        return {"mode": "project", "reason": "оригинал не выбран для текущего дубля"}
    if sound.get("confirmed") is not True:
        return {"mode": "project", "reason": "подтвердите встроенный звук текущего дубля"}
    if _object(selected.get("properties")).get("has_audio") is not True:
        return {"mode": "project", "reason": "у текущего видео нет проверенной звуковой дорожки"}
    volume = sound.get("volume", 0.2 if mode == "background" else 1.0)
    if not _number(volume, zero=True) or volume > 2:
        return {"mode": "project", "reason": "проверьте громкость встроенной дорожки"}
    result = {"mode": mode, "take_id": selected["take_id"], "confirmed": True, "volume": float(volume)}
    if mode == "background":
        replace = sound.get("replace", [])
        if (not isinstance(replace, list) or not all(isinstance(track, str) and track in _REPLACE_TRACKS
                                                     for track in replace)):
            return {"mode": "project", "reason": "проверьте заменяемые дорожки фона"}
        result["replace"] = list(dict.fromkeys(replace))
    if mode == "original":
        result.update({k: sound[k] for k in ("subtitles", "captions") if k in sound})
    return result


def original_captions(sound: dict, duration: float | None, *, displayed: bool, required: bool) -> list[dict]:
    """Проверить авторское решение о субтитрах для оригинала выбранного видео."""
    status = sound.get("subtitles")
    entries = sound.get("captions", [])
    if status not in (None, "off", "confirmed") or not isinstance(entries, list):
        raise ValueError("Укажите режим и параметры субтитров оригинала")
    if status != "confirmed":
        if required or (displayed and status != "off") or (status is None and entries):
            raise ValueError("Подтвердите текст и тайминг субтитров оригинала")
        return []
    if not entries:
        raise ValueError("Подтвердите текст и тайминг субтитров оригинала")
    checked = []
    for entry in entries:
        if not isinstance(entry, dict) or not _text(entry.get("text")):
            raise ValueError("У субтитра оригинала должен быть текст")
        start, length = entry.get("offset"), entry.get("duration")
        if not _number(start, zero=True) or not _number(length):
            raise ValueError("Укажите неотрицательное начало и положительную длительность субтитра")
        if duration is not None and start + length > duration + _EPSILON:
            raise ValueError("Субтитр выходит за границы выбранного отрезка")
        checked.append({"text": entry["text"], "offset": float(start), "duration": float(length)})
    return checked if displayed else []


@dataclass(frozen=True)
class _Model:
    provider: str | None = None
    name: str | None = None
    version: str | int | None = None
    tier: str | None = None
    card: dict | None = None
    capabilities: dict | None = None
    problem: str | None = None
    auto: str | None = None
    reason: str | None = None


class _Planner:
    def __init__(self, root: Path, episode: str, project, manifest: Manifest):
        self.root, self.episode = root, episode
        self.project, self.manifest = project, manifest
        self.directory = root / "episodes" / episode
        self.v2 = project.raw.get("schema_version") == 2
        self.versioned = is_versioned(manifest)
        self.units: dict[str, dict] = {}
        self.problems: list[str] = []
        self.warnings: list[str] = []
        self.digests: dict[str, str] = {}
        self.assets: dict[str, str] = {}
        self.archive_assets: dict[str, str | None] = {}
        self.models: dict[str, _Model] = {}
        self.cards: list[dict] | None = None
        self.media: dict[str, dict] = {}
        self.voice_profiles = _object(project.raw.get("voice_profiles"))
        self.voices_used: dict[str, dict | None] = {}
        self.legacy_speakers: set[str] = set()
        self.knowledge = Path(__file__).resolve().parents[2] / "knowledge"
        self.wavespeed = WaveSpeedProvider(self.knowledge)
        self.cast = Characters(root, project.raw.get("character_profiles", {}), asset_path=self.archivable_path)
        self.style_path = root / "bible" / "style-guide.md"
        self.style_digest: str | None = None

    def model(self, role: str) -> _Model:
        if role not in self.models:
            self.models[role] = self._model(role)
        return self.models[role]

    def _model(self, role: str) -> _Model:
        models = self.project.models
        if role in _VISUAL:
            entry = models.get(role)
            default = getattr(self.project, f"{role}_provider")
            key = f"models.{role}"
        else:
            entry = _object(models.get("audio")).get(role)
            default = self.project.AUDIO_DEFAULT_PROVIDER
            key = f"models.audio.{role}"
        choices = _object(entry)
        name, provider = choices.get("model", entry), choices.get("provider", default)
        if not _text(name) or not _text(provider):
            return _Model(provider=provider if _text(provider) else None,
                          problem=f"Выберите исполнителя и модель для {key}")
        if name in WAVESPEED_AUTO_MODELS.values():
            if self.v2 and provider == "wavespeed" and name == WAVESPEED_AUTO_MODELS.get(role):
                return _Model(provider=provider, auto=name, problem="Для автоподбора WaveSpeed нужны данные сцены")
            return _Model(problem=f"{key}: автоподбор WaveSpeed недоступен для этой роли или версии проекта")
        return self._card_model(role, provider, name, choices)

    def _card_model(self, role: str, provider: str, name: str, choices: dict,
                    *, auto: str | None = None, reason: str | None = None) -> _Model:
        card = self._card(provider, name)
        variants = _object(card.get("providers"))
        variant = _object(variants.get(provider))
        declared = _object(choices.get("capabilities"))
        capabilities = {k: v for source in (card, variant, declared) for k, v in source.items()
                        if k in _CAPABILITIES}
        problem = None
        expected = role if role in _VISUAL else "audio"
        if (card and card.get("type") != expected
                or expected == "audio" and card.get("audio_kind", role) != role):
            problem = f"{provider}/{name}: модель не предназначена для роли {role}"
        elif variants and provider not in variants:
            problem = f"{provider}/{name}: пара провайдера и модели отсутствует в каталоге"
        elif card.get("status") == "skeleton":
            problem = f"{provider}/{name}: возможности модели ещё не проверены"
        version = choices.get("version", variant.get("version", card.get("version")))
        return _Model(provider, name, version if type(version) in (int, str) else None,
                      choices.get("tier") if _text(choices.get("tier")) else None,
                      card, capabilities, problem, auto, reason)

    def scene_model(self, role: str, params: dict, media_dependencies: dict | None = None, **context) -> _Model:
        model = self.model(role)
        if model.auto is None:
            return model
        future = {field: [key for key in dependencies if not self.source(key)]
                  for field, dependencies in (media_dependencies or {}).items()}
        request = with_pending_media(self.images(model, params), future)
        choice = choose_scene_model(self.wavespeed, self._card, role, self.project, request, **context)
        if choice.card is None:
            return _Model(provider="wavespeed", auto=model.auto, problem=choice.problem)
        return self._card_model(role, "wavespeed", choice.card["id"], {}, auto=model.auto, reason=choice.reason)

    def _card(self, provider: str, name: str) -> dict:
        if provider in {"wangp", "voicestudio"}:
            return {}  # Эти возможности поставляет локальный каталог выбранного адаптера.
        if self.cards is None:
            try:
                revision = tuple((path, path.stat().st_mtime_ns) for path in self.knowledge.rglob("*.md")
                                 if path.parent.name in MODEL_DIRS)
                self.cards = _catalog(self.knowledge, revision)
            except OSError:
                self.cards = []
        matches = [card for card in self.cards if card["id"] == name]
        return next((card for card in matches if provider in _object(card.get("providers"))),
                    matches[0] if matches else {})

    def archivable_path(self, path: Path) -> Path:
        relative = path.relative_to(self.root).as_posix()
        source = episode_asset_path(self.manifest, self.episode, path).resolve()
        if source.is_file() and str(source) not in self.digests:
            self.digests[str(source)] = file_sha(source)
        self.archive_assets[relative] = self.digests.get(str(source))
        return source

    def asset(self, value) -> str:
        if not _text(value) or Path(value).anchor or not inside(self.root, self.root / value):
            raise ValueError("медиавход должен быть относительным путём внутри проекта")
        original = self.root / value
        try:
            path = self.archivable_path(original)
            self.assets[original.relative_to(self.root).as_posix()] = self.digests[str(path)]
        except (OSError, KeyError):
            raise ValueError(f"Не найден или не читается референс {value!r}") from None
        return str(path)

    def _file_params(self, params: dict) -> dict:
        # Пути нужны исполнителю, а для актуальности значимы переданные байты.
        values = dict(params)
        for key in _MEDIA & params.keys():
            if params[key] is not None:
                values[key] = {"sha256": self.digests[params[key]]}
        if "refs" in params:
            values["refs"] = [{"sha256": self.digests[path]} for path in params["refs"]]
        return values

    def add(self, item_id: str, kind: str, role: str, params: dict, *, model: _Model | None = None,
            deps=(), problems=(), warnings=(), generation_problems=(), bindings: dict | None = None,
            media_dependencies: dict | None = None, **metadata) -> dict:
        if item_id in self.units:
            raise ValueError(f"Неповторяемый ID {item_id!r} использован дважды")
        deps = list(dict.fromkeys(deps))
        issues = list(problems)
        warnings = list(warnings)
        waiting = []
        for dep in deps:
            if dep not in self.units:
                issues.append(f"Не найден вход {dep!r}. Проверьте ссылку и порядок зависимостей")
            elif not self.units[dep]["current"]:
                waiting.append(dep)

        model = self.model(role) if model is None else model
        generation = list(generation_problems)
        if model.problem:
            generation.append(model.problem)
        identity = {"provider": model.provider, "model": model.name, "version": model.version}
        input_sha = None if issues or waiting else _sha({
            **identity, "role": role, "kind": kind, "params": self._file_params(params), "bindings": bindings,
        })
        selected = selected_item(self.manifest, item_id, episode=self.episode, input_sha=input_sha)
        if selected and selected.get("file") and selected.get("sha256"):
            self.digests[selected["file"]] = selected["sha256"]
        current = bool(input_sha and selected and selected.get("sha256") and (
            selected.get("input_sha") == input_sha or not self.versioned and selected.get("legacy")))
        attempt = active_attempt(self.manifest, item_id)
        reshoot = reshoot_requested(self.manifest, item_id, episode=self.episode, input_sha=input_sha)
        candidates = [candidate for candidate in list_candidates(self.manifest, item_id)
                      if input_sha and (candidate.get("input_sha") == input_sha
                                        or not self.versioned and candidate.get("legacy"))]
        if selected and not current:
            warnings.append("Выбранный дубль относится к другой версии входов")
        legacy_status = None if self.versioned else self.manifest.data.get("items", {}).get(item_id, {}).get("status")
        if issues:
            status = "blocked"
        elif attempt or legacy_status == "generating":
            status = "unknown" if attempt and attempt.get("status") in ("unknown", "copy_failed") else "running"
            if status == "unknown":
                issues.append("Разрешите исход незавершённой попытки перед повторным запуском")
        elif waiting:
            status = "waiting"
            issues.append("Ожидаются актуальные принятые входы: " + ", ".join(waiting))
            issues.extend(generation)
        elif (candidates and not reshoot) or legacy_status == "generated":
            status = "review"
        elif current and not reshoot:
            status = "current"
        elif generation:
            status = "blocked"
            issues.extend(generation)
        else:
            status = "ready"
        unit = {"item_id": item_id, "kind": kind, "role": role, **identity,
                "deps": deps, "input_sha": input_sha, "status": status, "current": current,
                "selected": selected, "candidate_ids": [candidate.get("take_id") for candidate in candidates],
                "attempt_id": attempt.get("attempt_id") if attempt else None,
                "attempt_status": attempt.get("status") if attempt else None,
                "problems": issues, "warnings": warnings, "params": params, "bindings": bindings or {},
                "generation_problems": generation, "media_dependencies": media_dependencies or {},
                "required": False, **metadata}
        if model.auto:
            unit["model_auto"] = model.auto
            if model.name:
                unit["model_label"] = (model.card or {}).get("display_name") or model.name
                unit["model_reason"] = model.reason
        if current:
            unit["reuse_reason"] = ("Использован подтверждённый прежний материал" if selected.get("legacy") and
                                    selected.get("input_sha") != input_sha else "Совпадают входы принятого дубля")
        self.units[item_id] = unit
        return unit

    def selected(self, item_id: str) -> dict | None:
        unit = self.units.get(item_id)
        return unit["selected"] if unit and unit["current"] else None

    def source(self, item_id: str) -> str | None:
        selected = self.selected(item_id)
        return selected["file"] if selected else None

    def metadata(self, item_id: str, *, sound: bool = False) -> dict:
        selected = self.selected(item_id)
        if selected is None:
            return {}
        if item_id not in self.media:
            properties = _object(selected.get("properties"))
            if not _number(properties.get("duration_s")) or (sound and "has_audio" not in properties):
                try:
                    inspected = inspect_media(Path(selected["file"]), self.units[item_id]["kind"])
                    properties = {**properties, **inspected}
                except (ManifestError, OSError, ValueError):
                    pass
            self.media[item_id] = properties
        return self.media[item_id]

    def duration(self, item_id: str) -> float | None:
        seconds = self.metadata(item_id).get("duration_s")
        return float(seconds) if _number(seconds) else None

    def images(self, model: _Model, params: dict) -> dict:
        return {**params, "aspect_ratio": self.project.aspect,
                "resolution": self.project.resolution, "tier": model.tier}

    def style(self) -> str:
        if not inside(self.root, self.style_path):
            raise ValueError("Описание стиля должно находиться внутри проекта")
        path = self.archivable_path(self.style_path)
        if path.is_file():
            metadata = load_artifact(path).meta
            if metadata.get("status", "approved") != "approved":
                raise ValueError("Утвердите описание стиля проекта")
            style = canonical_block(path, "style")
            self.style_digest = _sha(style)
            return style
        inline = self.project.raw.get("style")
        if _text(inline):
            return inline.strip()
        raise ValueError("Сохраните описание стиля в bible/style-guide.md")

    def prompt(self, raw: str) -> str:
        result = raw
        if re.search(r"\{\{\s*style\s*\}\}", raw):
            style = self.style()
            if PLACEHOLDER_ANY.search(style):
                raise PromptError("Уберите плейсхолдеры из канонического описания стиля")
            result = re.sub(r"\{\{\s*style\s*\}\}", lambda _: style, result)
        result = self.cast.expand(result)
        if PLACEHOLDER_ANY.search(result):
            raise PromptError("Снимите неразрешённые плейсхолдеры из итоговой подсказки")
        return result

    def action(self, shot: dict) -> str | None:
        action = shot.get("action", shot.get("character_action"))
        if action is None:
            return None
        if not _text(action):
            raise CameraError("Действие персонажа должно быть непустым текстом")
        return self.prompt(action)

    def loras(self, ids: list[str], stage: str, exception, model: _Model, params: dict,
              problems: list[str]) -> tuple[list[dict], list[str]]:
        adapters, omitted, failures = select_loras(self.cast, ids, stage, exception, model.provider,
                                                  model.name, model.capabilities or {})
        problems.extend(failures)
        if adapters:
            params["lora"] = adapters
            params["prompt"] = with_triggers(params["prompt"], adapters)
        return omitted, [f"LoRA {entry['id']} пропущена: {entry['reason']}" for entry in omitted]

    def scene_loras(self, shot: dict, ids: list[str], stage: str, model: _Model,
                    params: dict, problems: list[str]) -> tuple[list[dict], list[str], str]:
        fields = ("camera", "refs", "sync", "voice_line_id")
        edges = {key: shot.get(f"{key}_id", shot.get(key)) for key in ("start_frame", "end_frame")}
        intent = {key: params.get(key) for key in ("prompt", "duration", "aspect_ratio", "resolution",
                                                    "fps", "num_frames") if key in params}
        scope_sha = _sha([
            self.episode, entry_id(shot), stage, [model.provider, model.name, model.version], ids,
            self.cast.lora_declarations(ids, stage), edges, intent, {key: shot[key] for key in fields if key in shot},
        ])
        exception = shot.get("lora_exception")
        if isinstance(exception, dict) and ("scope_sha" in exception or self.v2):
            if exception.get("scope_sha") != scope_sha:
                problems.append("Исключение LoRA относится к прежней версии сцены. Подтвердите его для текущих входов")
                exception = None
        omitted, warnings = self.loras(ids, stage, exception, model, params, problems)
        return omitted, warnings, scope_sha

    def portraits(self, character_ids: list[str]) -> None:
        for character_id in character_ids:
            problems, unavailable, refs, bindings = [], [], [], {}
            prompt = appearance = ""
            try:
                card = self.cast.card(character_id)
                appearance = self.cast.appearance(character_id)
                style = self.style()
                if PLACEHOLDER_ANY.search(appearance) or PLACEHOLDER_ANY.search(style):
                    raise ValueError("Уберите плейсхолдеры из канонического описания портрета")
                prompt = f"{style} character sheet, three angles, neutral background. {appearance}"
                if card.get("source_ref") is not None:
                    refs.append(self.asset(card["source_ref"]))
                if type(card.get("appearance_revision")) in (str, int):
                    bindings["appearance_revision"] = card["appearance_revision"]
            except (ArtifactError, CharacterError, OSError, ValueError) as exc:
                problems.append(str(exc))
            request = {"prompt": prompt, "refs": refs}
            model = self.scene_model("image", request, entries=({"description": appearance},), cast_size=1,
                                     portrait=True)
            params = self.images(model, request)
            if refs and (model.capabilities or {}).get("supports_refs") is False:
                unavailable.append("Модель портрета не поддерживает исходное изображение")
            omitted, warnings = self.loras([character_id], "portrait", None, model, params, problems)
            self.add(f"bible/characters/{character_id}", "character_ref", "image", params,
                     model=model, problems=problems, warnings=warnings, bindings=bindings or None,
                     generation_problems=unavailable, character_id=character_id, lora_omitted=omitted)

    def references(self, values: list[str], problems: list[str]) -> tuple[list[str], list[str]]:
        refs, deps = [], []
        for value in values:
            try:
                character_id = self.cast.ref_character(value)
                if character_id is None:
                    refs.append(self.asset(value))
                else:
                    item_id = f"bible/characters/{character_id}"
                    deps.append(item_id)
                    if source := self.source(item_id):
                        refs.append(source)
            except (ValueError, CharacterError) as exc:
                problems.append(str(exc))
        return refs, deps

    def frames(self, frames: list[dict], cast: dict, cast_problems: dict,
               related: dict, dialogue: set[int]) -> dict:
        prefix = f"{self.episode}/storyboard"
        lookup = {}
        for frame in frames:
            frame_id = entry_id(frame)
            item_id = f"{prefix}/{frame_id}"
            lookup[frame_id] = lookup[frame["n"]] = item_id
            ids = cast.get(frame_id, [])
            problems = list(cast_problems.get(frame_id, []))
            prompt = frame["prompt"]
            try:
                prompt = video_prompt(self.prompt(prompt), self.action(frame), None)
            except (PromptError, ArtifactError, CharacterError, CameraError, OSError, ValueError) as exc:
                problems.append(str(exc))
            refs, deps = self.references(frame.get("refs", []), problems)
            for character_id in ids:
                ref_id = f"bible/characters/{character_id}"
                deps.append(ref_id)
                source = self.source(ref_id)
                if source:
                    refs.append(source)
            media_dependencies = {"refs": list(dict.fromkeys(deps))}
            request = {"prompt": prompt, "refs": list(dict.fromkeys(refs))}
            linked = related.get(frame_id, ())
            spoken = any(segment["n"] in dialogue for segment in linked) if related else frame["n"] in dialogue
            model = self.scene_model("image", request, media_dependencies, entries=(frame, *linked),
                                     cast_size=len(ids), dialogue=spoken)
            unavailable = (["Выбранная модель кадра не поддерживает требуемые референсы"]
                           if (refs or deps) and (model.capabilities or {}).get("supports_refs") is False else [])
            params = self.images(model, request)
            omitted, warnings, scope_sha = self.scene_loras(frame, ids, "image", model, params, problems)
            self.add(item_id, "frame", "image", params, model=model, deps=deps, problems=problems, warnings=warnings,
                     generation_problems=unavailable, media_dependencies=media_dependencies,
                     id=frame_id, n=frame["n"], characters=ids, lora_omitted=omitted, lora_scope_sha=scope_sha)
        return lookup

    def voice(self, line: dict) -> tuple[str, str]:
        epid, line_id = self.episode, line["id"]
        item_id = f"{epid}/audio/{line_id}"
        name = line.get("speaker_id", line.get("speaker"))
        try:
            speaker = self.cast.resolve(name, stable="speaker_id" in line or (
                isinstance(name, str) and name in self.voice_profiles))
            profile = self.voice_profiles.get(speaker)
            if profile is None:
                profile = self.cast.card(speaker).get("voice_profile")
        except CharacterError as exc:
            self.add(item_id, "audio_unit", "tts", {}, problems=[str(exc)], id=line_id)
            return item_id, name
        if self.v2 and line.get("allow_cross_cut") is True and speaker != "narrator":
            self.add(item_id, "audio_unit", "tts", {}, problems=["Переход между сценами разрешён только диктору"],
                     id=line_id, speaker_id=speaker)
            return item_id, speaker
        self.voices_used[speaker] = profile
        process = line.get("process")
        bindings = {"process": process} if process else {}
        if line.get("direction") is not None and not isinstance(line["direction"], str):
            self.add(item_id, "audio_unit", "tts", {}, problems=["Ремарка должна быть отдельным текстом"],
                     id=line_id, speaker_id=speaker)
            return item_id, speaker
        if profile is None:
            params, model = self._legacy_voice(line)
            if params:
                self.legacy_speakers.add(speaker)
            elif self.v2:
                params = {"input": line["text"], "response_format": "wav"}
                if direction := (line.get("direction") or "").strip():
                    params["instructions"] = direction
            self.add(item_id, "audio_unit", "tts", params, model=model, bindings=bindings or None,
                     id=line_id, speaker_id=speaker, process=process,
                     media_constraints={"extension": ".wav"} if params.get("response_format") == "wav" else {})
            return item_id, speaker

        profile = _object(profile)
        engine, profile_id = profile.get("engine"), profile.get("profile_id")
        revision = profile.get("revision")
        engine_version = profile.get("engine_version")
        provider = profile.get("provider", "voicestudio")
        model = _Model(provider if _text(provider) else None, engine if _text(engine) else None,
                       engine_version if _revision(engine_version) else None)
        problems, unavailable = [], []
        if not all(_text(v) and v == v.strip() for v in (provider, engine, profile_id)) or not _revision(revision):
            problems.append(f"{speaker}: укажите провайдера, движок, точный ID и ревизию сохранённого голоса")
        elif profile.get("is_alias") is True or profile.get("type") == "alias" or (
                provider == "voicestudio" and profile_id.lower() in _VOICE_ALIASES):
            problems.append(f"{speaker}: укажите ID сохранённого голоса вместо псевдонима {profile_id!r}")
        if profile.get("available") is False or profile.get("engine_available") is False:
            unavailable.append(f"{speaker}: выбранный профиль или движок недоступен")
        if profile.get("profile_sha") is not None and not (
                isinstance(profile["profile_sha"], str) and re.fullmatch(r"[0-9a-fA-F]{64}", profile["profile_sha"])):
            problems.append(f"{speaker}: неверная контрольная сумма голосового профиля")
        if engine_version is not None and not _revision(engine_version):
            problems.append(f"{speaker}: укажите точную версию движка сохранённого голоса")
        for flag in ("supports_direction", "available", "engine_available", "is_alias"):
            if flag in profile and type(profile[flag]) is not bool:
                problems.append(f"{speaker}: {flag} должен быть true или false")
        if self.v2 and provider == "wangp" and (issue := wangp_voice_problem(profile, self.project.models)):
            unavailable.append(f"{speaker}: {issue}")
        params = {"model": model.name, "voice": profile_id if _text(profile_id) else None,
                  "input": line["text"], "response_format": "wav"}
        direction = (line.get("direction") or "").strip()
        bindings["profile"] = {key: profile[key] for key in ("revision", "profile_sha", "engine_version")
                               if key in profile}
        deps = []
        if self.v2 and not problems:
            sample = self._voice_sample(speaker, profile, model, bindings["profile"], unavailable)
            deps.append(sample["item_id"])
            selected = self.selected(sample["item_id"])
            if selected:
                bindings["sample_sha256"] = selected["sha256"]
        if direction:
            params["instructions"] = direction
            if profile.get("supports_direction") is not True:
                unavailable.append(f"{speaker}: движок не поддерживает ремарку. Уберите её или смените движок")
        self.add(item_id, "audio_unit", "tts", params, model=model, deps=deps, problems=problems,
                 generation_problems=unavailable, bindings=bindings, id=line_id, speaker_id=speaker,
                 process=process, profile_binding=bindings["profile"], media_constraints={"extension": ".wav"})
        return item_id, speaker

    def _legacy_voice(self, line: dict) -> tuple[dict, _Model]:
        model = self.model("tts")
        if (not _text(line.get("voice")) or model.provider == "voicestudio"
                or self.v2 and model.provider == "wangp"):
            return {}, _Model(problem="Выберите сохранённый голос для говорящего")
        direction = (line.get("direction") or "").strip()
        if model.provider == "wangp":
            params = {"input": line["text"], "voice": line["voice"], "response_format": "wav"}
            if direction:
                params["instructions"] = direction
            return params, model
        text = f"{direction} — {line['text']}" if direction else line["text"]
        params = {"text": text, "voice": line["voice"], "tier": model.tier}
        language = _object((model.card or {}).get("language_map")).get(self.project.language)
        if language:
            params["language"] = language
        return params, model

    def _voice_sample(self, speaker: str, profile: dict, model: _Model,
                      version: dict, unavailable: list[str]) -> dict:
        item_id = f"bible/voices/{speaker}"
        if item_id in self.units:
            return self.units[item_id]
        sample = profile.get("sample_text")
        if not _text(sample):
            sample = ("Сегодня хороший день для новой истории."
                      if self.project.language.lower().startswith("ru")
                      else "Today is a good day for a new story.")
        params = {"model": model.name, "voice": profile["profile_id"],
                  "input": sample, "response_format": "wav"}
        return self.add(item_id, "voice_sample", "tts", params, model=model,
                        generation_problems=unavailable, bindings={"profile": version}, speaker_id=speaker,
                        profile_binding=version, media_constraints={"extension": ".wav"})

    def sync_timing(self, voice_id: str, offset: float, *, duration: float | None,
                    wav_required: bool) -> list[str]:
        problems = []
        source = self.source(voice_id)
        if source is not None:
            if wav_required and Path(source).suffix.lower() != ".wav":
                problems.append("Для синхронизации выберите принятую запись реплики в формате WAV")
            length = self.duration(voice_id)
            if length is None:
                problems.append("Не удалось определить фактическую длительность записи речи")
            if detail := _overshoot(offset, length, duration):
                problems.append(detail)
        return problems

    def video(self, segment: dict, frame_keys: dict, frame_entries: dict, lines: list[dict]) -> dict:
        identifier, n = entry_id(segment), segment["n"]
        item_id = f"{self.episode}/segments/{identifier}"
        mode, line, sync_problems = resolve_segment_sync(segment, lines)
        problems = [] if mode == "lipsync" else list(sync_problems)
        frame_links = _frame_links(segment)
        frames = {name: frame_keys[key] for name, key in frame_links.items()}
        media_dependencies = {field: [item] for field, item in frames.items()}
        camera, prompt, cast = None, segment["prompt"], []
        try:
            camera = normalize_camera(segment.get("camera"))
            prompt = video_prompt(self.prompt(prompt), self.action(segment), camera)
            cast = self.cast.scene(segment)
            start_cast = self.units[frames["start_frame"]]["characters"]
            if not cast:
                cast = list(dict.fromkeys(character for key in frames.values()
                                          for character in self.units[key]["characters"]))
            if self.v2 and len(cast) > 1 and not set(cast) <= set(start_cast):
                problems.append("Утвердите общий стартовый кадр со всеми персонажами этой сцены")
        except (CameraError, PromptError, ArtifactError, CharacterError, OSError, ValueError) as exc:
            problems.append(str(exc))
        request = {"prompt": prompt, **{name: self.source(frame) for name, frame in frames.items()}}
        refs = segment.get("refs", [])
        if refs:
            if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
                problems.append("refs: укажите список дополнительных референсов")
            else:
                paths, ref_deps = self.references(refs, problems)
                request["refs"] = list(dict.fromkeys(paths))
                media_dependencies["refs"] = list(dict.fromkeys(ref_deps))
        model = self.model("video")
        if model.auto:
            planned_duration, _, _, _, _ = _video_length(segment, self.project, {})
            future = dict(media_dependencies)
            if mode == "audio_driven":
                future["audio"] = [line["item_id"] if line else None]
            entries = (segment, *(frame_entries[key] for key in frame_links.values()))
            model = self.scene_model("video", {**request, "duration": planned_duration}, future,
                                     entries=entries, cast_size=len(cast), dialogue=any(map(_spoken_line, lines)))
        caps = model.capabilities or {}
        duration, fps, frame_count, timing_problems, unavailable = _video_length(segment, self.project, caps)
        problems.extend(timing_problems)
        params = self.images(model, {**request, "duration": duration})
        if self.v2 or any(key in segment for key in ("fps", "num_frames", "frame_count")):
            params.update(fps=fps, num_frames=frame_count)
        if refs and caps.get("supports_refs") is not True:
            unavailable.append("Выбранная видеомодель не поддерживает дополнительные референсы")
        if caps.get("supports_start_frame") is False:
            unavailable.append("Выбранная модель не поддерживает обязательный стартовый кадр")
        if "end_frame" in frames and caps.get("supports_end_frame", caps.get(
                "supports_start_end", caps.get("supports_start_end_frame"))) is False:
            unavailable.append("Выбранная модель не поддерживает конечный кадр. Уберите его или смените модель")
        segment_problems = list(problems)
        constraints = {}
        if mode == "audio_driven" or "fps" in segment or "fps" in self.project.raw:
            constraints["fps"] = fps
        if mode == "audio_driven" or "num_frames" in segment or "frame_count" in segment or "num_frames" in self.project.raw:
            constraints["nb_frames"] = frame_count
        if mode == "audio_driven":
            if caps.get("supports_audio_input") is not True:
                unavailable.append("Выбранная видеомодель не поддерживает аудиовход. "
                                   "Выберите совместимую модель или предоставьте готовое видео")
            if line is not None:
                voice_item = line["item_id"]
                media_dependencies["audio"] = [voice_item]
                segment_problems.extend(self.sync_timing(voice_item, line["offset"],
                                                        duration=frame_count / fps, wav_required=True))
                params.update(audio=self.source(voice_item), audio_offset=line["offset"])
                if length := self.duration(voice_item):
                    constraints["min_duration_s"] = line["offset"] + length - _EPSILON
        omitted, warnings, scope_sha = self.scene_loras(segment, cast, "video", model, params, segment_problems)
        if refs and model.provider == "wavespeed" and caps.get("supports_refs") is True and "end_frame" not in frames:
            warnings.append("WaveSpeed использует начальный кадр как первый референс. Совпадение с ним приблизительное")
        if segment.get("sync") == "none" and segment.get("voice_line_id") is not None:
            warnings.append("При выключенной синхронизации связь voice_line_id не используется")
        deps = [dependency for items in media_dependencies.values() for dependency in items]
        self.add(item_id, "segment", "video", params, model=model, deps=deps, problems=segment_problems,
                 warnings=warnings, bindings={"recipe": camera["recipe"]} if camera and "recipe" in camera else None,
                 id=identifier, n=n, characters=cast, lora_omitted=omitted, lora_scope_sha=scope_sha,
                 media_constraints=constraints, generation_problems=unavailable, media_dependencies=media_dependencies)

        final_id = item_id
        if mode == "lipsync":
            final_id = f"{self.episode}/lipsync/{identifier}"
            self.lipsync(final_id, item_id, line, sync_problems,
                         wav_required=self.v2 and "sync" in segment)
        return {"id": identifier, "n": n, "kind": "segment", "sync": mode,
                "voice_line_id": line["id"] if line else None, "video_item_id": final_id,
                "base_item_id": item_id, "camera": camera, "duration": duration,
                "requested_sound": _object(segment.get("sound"))}

    def lipsync(self, item_id: str, video: str, line: dict | None, problems: list[str],
                *, wav_required: bool) -> None:
        model = self.model("lipsync")
        caps = model.capabilities or {}
        problems = list(problems)
        unavailable = []
        if caps.get("supports_video_input") is False or caps.get("supports_audio_input") is False:
            unavailable.append("Исполнитель липсинка должен принимать готовое видео и запись речи")
        deps, params = [video], {"video": self.source(video), "tier": model.tier}
        media_dependencies = {"video": deps[:]}
        constraints = {}
        if line is not None:
            voice_id = line["item_id"]
            deps.append(voice_id)
            media_dependencies["audio"] = [voice_id]
            duration = self.duration(video)
            if params["video"] and duration is None:
                problems.append("Не удалось определить фактическую длительность MP4 для липсинка")
            problems.extend(self.sync_timing(voice_id, line["offset"], duration=duration,
                                             wav_required=wav_required))
            params.update(audio=self.source(voice_id), audio_offset=line["offset"])
            if length := self.duration(voice_id):
                constraints["min_duration_s"] = line["offset"] + length - _EPSILON
        self.add(item_id, "lipsync", "lipsync", params, deps=deps, problems=problems,
                 id=item_id.rsplit("/", 1)[-1], media_constraints=constraints,
                 media_dependencies=media_dependencies, generation_problems=unavailable,
                 planned_video={key: self.units[video]["params"][key] for key in ("resolution", "aspect_ratio")
                                if key in self.units[video]["params"]} |
                 {key: value for key, value in {
                     "fps": self.units[video]["media_constraints"].get("fps"),
                     "num_frames": self.units[video]["media_constraints"].get("nb_frames"),
                 }.items() if value is not None})


def resolve_segment_sync(segment: dict, lines: list[dict]) -> tuple[str, dict | None, list[str]]:
    legacy = {line["id"] for line in lines if line.get("lipsync") is True}
    explicit = "sync" in segment
    mode = segment.get("sync") if explicit else ("lipsync" if legacy else "none")
    if not isinstance(mode, str) or mode not in _SYNC:
        return "none", None, ["Выберите sync: none, lipsync или audio_driven"]
    if mode == "none":
        if legacy:
            return mode, None, ["Отключение синхронизации конфликтует с прежним признаком lipsync в реплике"]
        return mode, None, []
    requested = segment.get("voice_line_id") if explicit else next(iter(legacy), None)
    marked = legacy | ({requested} if isinstance(requested, str) else set())
    if len(marked) > 1:
        return mode, None, ["Отрезок содержит несколько синхронизируемых реплик. Разделите сцену"]
    if mode == "audio_driven" and legacy:
        return mode, None, ["audio_driven конфликтует с прежним признаком lipsync в реплике. Уберите признак"]
    if not is_plan_id(requested):
        return mode, None, ["Укажите ID одной синхронизируемой реплики в voice_line_id"]
    line = next((entry for entry in lines if entry["id"] == requested), None)
    if line is None:
        return mode, None, [f"Реплика {requested!r} должна ссылаться на этот отрезок"]
    if line.get("allow_cross_cut"):
        return mode, None, ["Синхронизируемая реплика не может переходить между сценами"]
    return mode, line, []


def _video_length(segment: dict, project, caps: dict) -> tuple[float, float, int, list[str], list[str]]:
    problems, unavailable = [], []
    fps = segment.get("fps", project.raw.get("fps", caps.get("fps", 24)))
    if not _number(fps):
        problems.append("Частота кадров fps должна быть положительным числом")
        fps = 24
    frame_count = segment.get("num_frames", segment.get("frame_count", project.raw.get("num_frames")))
    if frame_count is not None and (type(frame_count) is not int or frame_count < 1):
        problems.append("Число кадров num_frames должно быть положительным целым числом")
        frame_count = None
    default = frame_count / fps if frame_count else project.segment_seconds
    duration = segment.get("duration", default)
    if not _number(duration):
        problems.append("Длительность отрезка должна быть положительным числом")
        duration = default
    if frame_count is None:
        frame_count = max(1, round(duration * fps))
    if abs(frame_count / fps - duration) > _EPSILON:
        problems.append("Длительность не соответствует числу кадров и выбранному FPS")
    allowed = caps.get("allowed_durations")
    if isinstance(allowed, list) and allowed and duration not in allowed:
        unavailable.append(f"Выбранная модель поддерживает длительности {allowed}, задано {duration:g} с")
    maximum = caps.get("max_clip_seconds")
    if _number(maximum) and duration > maximum:
        unavailable.append(f"Для модели доступно до {maximum:g} с, задано {duration:g} с")
    counts = caps.get("allowed_frame_counts")
    if isinstance(counts, list) and counts and frame_count not in counts:
        unavailable.append(f"Выбранная модель поддерживает число кадров {counts}, задано {frame_count}")
    return duration, fps, frame_count, problems, unavailable


def _read_plans(planner: _Planner, shots_override: dict | None = None,
                audio_override: dict | None = None) -> tuple[dict | None, dict, bool, bool]:
    shots = shots_override
    timeline = {key: [] for key in _ROLES}
    path = planner.directory / "shots.json"
    if shots is None:
        try:
            if not inside(planner.root, path):
                raise ShotsError("Раскадровка должна находиться внутри проекта")
            shots = load_shots(path, planner.root, planner.episode, check_ref_files=False)
        except (ShotsError, OSError, UnicodeError) as exc:
            planner.problems.append(str(exc) if path.exists() else "Подготовьте раскадровку shots.json")

    if audio_override is not None:
        return shots, audio_override, True, shots is not None
    path = planner.directory / "audio.json"
    available = path.is_file() and inside(planner.root, path)
    valid = False
    if available and shots is not None:
        try:
            timeline = load_audio_plan(path, shots, schema_version=2 if planner.v2 else 1,
                                       strict_legacy_lipsync=False)
            valid = True
        except (AudioPlanError, OSError, ValueError) as exc:
            planner.problems.append(f"audio.json: {exc}")
    elif planner.v2 and shots is not None:
        planner.problems.append("Сохраните звуковой план audio.json. Для выпуска без звука согласуйте пустой план")
    return shots, timeline, available, valid


def _casting(planner: _Planner, frames: list[dict], segments: list[dict]) -> tuple[list[str], dict, dict]:
    portraits, cast, problems = [], {}, {}
    script = planner.directory / "script.md"
    if inside(planner.root, script):
        for value in episode_cast(planner.root, planner.episode):
            try:
                portraits.append(planner.cast.resolve(value))
            except CharacterError as exc:
                planner.problems.append(str(exc))
    for frame in frames:
        identifier = entry_id(frame)
        try:
            cast[identifier] = planner.cast.scene(frame)
            portraits.extend(cast[identifier])
        except CharacterError as exc:
            problems[identifier] = [str(exc)]
    for segment in segments:
        refs = segment.get("refs", [])
        if isinstance(refs, list):
            for value in refs:
                if isinstance(value, str):
                    try:
                        if character := planner.cast.ref_character(value):
                            portraits.append(character)
                    except CharacterError:
                        pass  # The segment reports ambiguous references.
    return list(dict.fromkeys(portraits)), cast, problems


def _audio_rows(planner: _Planner, audio: dict, shots: dict) -> dict:
    entries = shots["frames"] if stills_mode(shots) else shots["segments"]
    numbers = {entry["n"]: entry_id(entry) for entry in entries}
    rows = {key: [] for key in _ROLES}
    for key, role in _ROLES.items():
        entries = audio[key]
        if role == "tts":
            entries = sorted(entries, key=lambda row: (row["segment"], row["offset"]))
        for entry in entries:
            row = {**entry, "segment_id": numbers[entry["segment"]]}
            if role == "tts":
                item_id, speaker = planner.voice(row)
                row.update(item_id=item_id, speaker_id=speaker, speaker=row.get("speaker") or speaker,
                           allow_cross_cut=speaker == "narrator" and row.get("allow_cross_cut") is True)
            else:
                item_id = f"{planner.episode}/{'foley' if role == 'foley' else 'audio'}/{entry['id']}"
                row["item_id"] = item_id
                if role != "foley":
                    model = planner.model(role)
                    params = {"prompt": row["prompt"], "duration": row["duration"], "tier": model.tier}
                    variant = _object(_object((model.card or {}).get("providers")).get(model.provider))
                    if role == "sfx" and "ambience" in _object(variant.get("fields")):
                        params["ambience"] = row["ambience"]
                    planner.add(item_id, "audio_unit", role, params, id=entry["id"])
            rows[key].append(row)
    return rows


def _still_scenes(planner: _Planner, frames: list[dict], keys: dict, voices: list[dict]) -> list[dict]:
    from factory.montage import STILL_MIN_SECONDS, STILL_TAIL_SECONDS

    by_frame = defaultdict(list)
    for line in voices:
        by_frame[line["segment_id"]].append(line["offset"] + (planner.duration(line["item_id"]) or 0))
        if line.get("lipsync") is True:
            planner.problems.append(f"{line['id']}: для синхронизации речи требуется видеоряд")
    result = []
    for frame in frames:
        identifier = entry_id(frame)
        camera = None
        try:
            camera = normalize_camera(frame.get("camera"), still=True)
        except CameraError as exc:
            planner.problems.append(f"Кадр {identifier}: {exc}")
        # Значения используются для обзора. Remotion измеряет файлы заново.
        duration = max(STILL_MIN_SECONDS, max(by_frame[identifier], default=0) + STILL_TAIL_SECONDS)
        result.append({"id": identifier, "n": frame["n"], "kind": "frame", "sync": "none",
                       "voice_line_id": None, "video_item_id": keys[identifier],
                       "duration": duration, "camera": camera, "requested_sound": {}})
    return result


def _timeline(planner: _Planner, segments: list[dict]) -> None:
    start = 0.0
    for scene in segments:
        item_id = scene["video_item_id"]
        if scene["kind"] == "segment":
            selected = planner.selected(item_id)
            facts = planner.metadata(item_id, sound=scene["requested_sound"].get("mode") in ("original", "background"))
            if _number(facts.get("duration_s")):
                scene["duration"] = float(facts["duration_s"])
            elif scene["sync"] == "lipsync" and (base_duration := planner.duration(scene["base_item_id"])):
                scene["duration"] = base_duration
            scene["sound"] = effective_segment_sound(
                scene["requested_sound"], {**selected, "properties": facts} if selected else None)
        else:
            scene["sound"] = {"mode": "project"}
        scene["start"] = start
        start += scene["duration"]


def _excluded(scene: dict, track: str) -> bool:
    sound = scene["sound"]
    return sound["mode"] == "original" or track in sound.get("replace", [])


def _audible(track: str, row: dict, scene: dict, segments: list[dict], *, v2: bool) -> bool:
    if v2 and track == "voice" and not row.get("allow_cross_cut"):
        return not _excluded(scene, track)
    start = row["start"]
    end = start + (row["duration"] if _number(row["duration"]) else math.inf)
    return any(not _excluded(interval, track)
               and max(start, interval["start"]) < min(end, interval["start"] + interval["duration"]) - _EPSILON
               for interval in segments)


def _place_audio(planner: _Planner, audio: dict, segments: list[dict]) -> list[str]:
    scenes = {scene["id"]: scene for scene in segments}
    problems = []
    for key, role in _ROLES.items():
        for row in audio[key]:
            scene = scenes[row["segment_id"]]
            item_id = row["item_id"]
            synced = role == "tts" and scene["voice_line_id"] == row["id"]
            if synced:
                row["allow_cross_cut"] = False
            if role == "foley":
                row["duration"] = scene["duration"]
                model = planner.model(role)
                video = scene["video_item_id"]
                params = {"video": planner.source(video), "prompt": row["prompt"],
                          "duration": scene["duration"], "tier": model.tier}
                issues = ["Для фоли требуется видео"] if scene["kind"] == "frame" else []
                planner.add(item_id, "foley", role, params, deps=[video], problems=issues, id=row["id"],
                            media_dependencies={"video": [video]})
            measured = planner.duration(item_id)
            row["duration"] = measured if measured is not None else row.get("duration")
            track = "voice" if role == "tts" else "ambience" if role == "sfx" and row.get("ambience") else role
            row["start"] = scene["start"] + row["offset"]
            row["mix_required"] = _audible(track, row, scene, segments, v2=planner.v2)
            row["required"] = row["mix_required"] or synced
            planner.units[item_id].update(mix_required=row["mix_required"], segment_id=scene["id"])
            if role == "tts" and row["required"] and scene["kind"] == "segment" and not row["allow_cross_cut"]:
                detail = _overshoot(row["offset"], measured, scene["duration"])
                if detail and not synced and not planner.v2:
                    planner.warnings.append(f"{row['id']}: {detail}")
                elif detail:
                    problems.append(f"{row['id']}: {detail}")
            elif role == "tts" and row["required"] and scene["kind"] == "segment" and measured is not None:
                end = segments[-1]["start"] + segments[-1]["duration"]
                excess = row["start"] + measured - end
                if excess > _EPSILON:
                    problems.append(f"{row['id']}: реплика выходит за конец эпизода на {excess:.3g} с")
    return problems


def _required(planner: _Planner, items: list[str]) -> None:
    stack = list(items)
    while stack:
        unit = planner.units[stack.pop()]
        if not unit["required"]:
            unit["required"] = True
            stack.extend(dep for dep in unit["deps"] if dep in planner.units)


def _calculation(planner: _Planner, deps: list[str], values, problems=(), previous: dict | None = None) -> dict:
    deps = list(dict.fromkeys(deps))
    waiting = [key for key in deps if not planner.units[key]["current"]]
    status = "blocked" if problems else "waiting" if waiting else "ready"
    if previous and previous["status"] != "ready" and status == "ready":
        status = previous["status"]
    used = [{key: planner.units[key]["selected"]["sha256"]} for key in deps if key not in waiting]
    return {"status": status, "deps": deps, "problems": list(problems),
            "input_sha": _sha([values, used, previous["input_sha"] if previous else None])
            if status == "ready" else None}


def _voice_assignments(planner: _Planner) -> list[dict]:
    raw = planner.project.raw
    queue = raw.get("voice_queue", [])
    if raw.get("autonomy") != "full" or raw.get("bypass_permission") is not True or not isinstance(queue, list):
        return []
    missing = [speaker for speaker, profile in planner.voices_used.items()
               if speaker != "narrator" and profile is None and speaker not in planner.legacy_speakers]
    if not queue or not missing:
        return []

    def identity(profile) -> tuple | None:
        if not isinstance(profile, dict):
            return None
        values = (profile.get("provider", "voicestudio"), profile.get("engine"), profile.get("profile_id"))
        return values if all(_text(value) and value == value.strip() for value in values) else None

    # Голоса из карточек всего проекта резервируют запись очереди, даже если
    # персонаж временно не участвует в этой серии. Правка в брифе имеет приоритет.
    shared = Characters(planner.root, planner.cast.profiles)
    card_profiles = [profile for speaker, profile in shared.voice_bindings() if speaker not in planner.voice_profiles]
    assigned = {key for profile in [*planner.voice_profiles.values(), *planner.voices_used.values(), *card_profiles]
                if (key := identity(profile)) is not None}
    available = []
    for index, profile in enumerate(queue, start=1):
        key = identity(profile)
        if key in assigned:
            continue
        if (key is None or not _revision(profile.get("revision"))
                or profile.get("is_alias") is True or profile.get("type") == "alias"
                or (key[0] == "voicestudio" and key[2].casefold() in _VOICE_ALIASES)
                or profile.get("available") is False or profile.get("engine_available") is False):
            planner.warnings.append(f"Очередь голосов: проверьте сохранённый профиль и движок в позиции {index}")
            break
        if key[0] == "wangp" and (issue := wangp_voice_problem(profile, planner.project.models)):
            planner.warnings.append(f"Очередь голосов, позиция {index}. {issue}")
            break
        assigned.add(key)
        available.append({k: profile[k] for k in VOICE_PROFILE_FIELDS if k in profile})
        if len(available) == len(missing):
            break
    return [{"speaker_id": speaker, "profile": profile} for speaker, profile in zip(missing, available)]


def _empty_plan(episode: str) -> dict:
    blocked = {"status": "blocked", "input_sha": None, "deps": [], "problems": []}
    return {"episode": episode, "mode": None, "shots_plan_exists": False, "audio_plan_exists": False,
            "audio_plan_valid": False,
            "schema_version": None, "plan_sha": None, "segments": [], "units": [],
            "voice_assignments": [], "archive_assets": {}, "problems": [], "warnings": [],
            **{name: [] for name in _ROLES},
            **{name: dict(blocked) for name in ("timing", "subtitles", "mix", "assembly")}}


def build_plan(project_dir: Path, episode: str, *, project_override=None, shots_override: dict | None = None,
               audio_override: dict | None = None, manifest: Manifest | None = None) -> dict:
    """Снимок входов и зависимостей серии. Не запускает исполнителей и не пишет проект.

    `current` относится к выбранному дублю, `status` учитывает также новые
    попытки и кандидатов. `required` описывает фактическую цепочку сборки.
    """
    root = Path(project_dir).resolve()
    result = _empty_plan(episode)
    if not is_plan_id(episode) or not inside(root, root / "episodes" / episode):
        result["problems"].append("Невозможно открыть серию: проверьте её ID и каталог")
        return result
    try:
        for name in ("project.json", "manifest.json"):
            if not inside(root, root / name):
                raise ValueError(f"{name} должен находиться внутри проекта")
        manifest = manifest if manifest is not None else Manifest(root / "manifest.json")
        project = project_override if project_override is not None else load_episode_project(root, episode, manifest)
        planner = _Planner(root, episode, project, manifest)
    except (ProjectError, ManifestError, OSError, ValueError) as exc:
        result["problems"].append(str(exc))
        return result

    shots, audio, audio_exists, audio_valid = _read_plans(planner, shots_override, audio_override)
    frames = sorted(shots["frames"], key=lambda entry: entry["n"]) if shots else []
    portraits, cast, cast_problems = _casting(planner, frames, shots.get("segments", []) if shots else [])
    planner.portraits(portraits)
    result.update(schema_version=2 if planner.v2 else 1, shots_plan_exists=shots is not None,
                  audio_plan_exists=audio_exists, audio_plan_valid=audio_valid,
                  problems=planner.problems, warnings=planner.warnings, archive_assets=planner.archive_assets)
    if shots is None:
        _required(planner, list(planner.units))
        result.update(units=list(planner.units.values()), plan_sha=_plan_sha(planner, None, audio))
        result["assembly"]["problems"] = planner.problems
        return result

    clips = sorted(shots.get("segments") or (), key=lambda entry: entry["n"])
    frame_entries = {key: frame for frame in frames for key in (frame["n"], entry_id(frame))}
    related = defaultdict(list)
    for clip in clips:
        for identifier in dict.fromkeys(entry_id(frame_entries[edge]) for edge in _frame_links(clip).values()):
            related[identifier].append(clip)
    dialogue = {line["segment"] for line in audio["voice_lines"] if _spoken_line(line)}
    keys = planner.frames(frames, cast, cast_problems, related, dialogue)
    rows = _audio_rows(planner, audio, shots)
    if stills_mode(shots):
        mode = "stills"
        segments = _still_scenes(planner, frames, keys, rows["voice_lines"])
    else:
        mode = "video"
        lines = defaultdict(list)
        for line in rows["voice_lines"]:
            lines[line["segment_id"]].append(line)
        segments = [planner.video(segment, keys, frame_entries, lines[entry_id(segment)]) for segment in clips]
    _timeline(planner, segments)
    timing_problems = _place_audio(planner, rows, segments)
    visual = [scene["video_item_id"] for scene in segments]
    audio_required = [row["item_id"] for group in rows.values() for row in group if row["required"]]
    _required(planner, visual + audio_required)

    timings, subtitles, mix, assembly = _assembly(planner, segments, rows, visual, timing_problems)
    result.update(mode=mode, **rows, segments=segments, timing=timings, subtitles=subtitles,
                  mix=mix, assembly=assembly, units=list(planner.units.values()),
                  voice_assignments=_voice_assignments(planner), plan_sha=_plan_sha(planner, shots, audio))
    return result


def _plan_sha(planner: _Planner, shots, audio: dict) -> str:
    values = [planner.episode, shots, audio, planner.style_digest, planner.cast.intent(), planner.assets,
              {key: planner.project.raw[key] for key in _INTENT_FIELDS if key in planner.project.raw}]
    selected_models = [(unit["item_id"], unit["model"], unit["version"])
                       for unit in planner.units.values() if unit.get("model_auto")]
    if selected_models:
        values.append(selected_models)
    return _sha(values)


def _assembly(planner: _Planner, segments: list[dict], audio: dict,
              visual: list[str], timing_problems: list[str]) -> tuple[dict, dict, dict, dict]:
    from factory.montage import MontageError, _caption_policy, captions_on, format_for, mix_settings, shorts_settings

    try:
        mixer, mix_issues = mix_settings(planner.project), []
    except (MontageError, AttributeError) as exc:
        mixer, mix_issues = {}, [str(exc)]
    voices = [line for line in audio["voice_lines"] if line["required"]]
    coords = [(line["item_id"], line["start"], line["duration"], line["allow_cross_cut"]) for line in voices]
    times = [(scene["id"], scene["start"], scene["duration"]) for scene in segments]
    timing = _calculation(planner, visual + [line["item_id"] for line in voices],
                          [times, coords], problems=timing_problems)
    captions = [(line["id"], line["text"]) for line in voices if line["mix_required"]]
    fmt = format_for(planner.project)
    caption_issues = []
    displayed = captions_on(planner.project, fmt, planner.knowledge)
    required_captions = _caption_policy(planner.project, planner.knowledge) == "always"
    for scene in segments:
        if scene["sound"]["mode"] == "original":
            try:
                original_captions(scene["sound"], scene["duration"], displayed=displayed,
                                  required=required_captions)
            except ValueError as exc:
                caption_issues.append(f"{scene['id']}: {exc}")
    subtitles = _calculation(
        planner, [line["item_id"] for line in voices if line["mix_required"]],
        [fmt, planner.project.genre, planner.project.raw.get("captions"), captions,
         [(scene["id"], scene["sound"].get("mode"), scene["sound"].get("subtitles"),
           scene["sound"].get("captions")) for scene in segments]], problems=caption_issues, previous=timing)
    tracks = [row for rows in audio.values() for row in rows if row["mix_required"]]
    mix = _calculation(
        planner, [row["item_id"] for row in tracks],
        [mixer, [{key: value for key, value in scene["sound"].items()
                  if key in ("mode", "take_id", "volume", "replace")} for scene in segments],
         [(row["item_id"], row["start"], row.get("envelope"), row.get("ambience")) for row in tracks]],
        problems=mix_issues, previous=timing)
    required = [key for key, unit in planner.units.items() if unit["required"]]
    blocked = [f"{key}: {problem}" for key in required if planner.units[key]["status"] == "blocked"
               and not planner.units[key]["current"] for problem in planner.units[key]["problems"]]
    chosen_takes = [planner.units[key]["selected"].get("take_id") for key in required
                    if planner.units[key]["current"]]
    cameras = [scene["camera"] for scene in segments if scene["kind"] == "frame"]
    assembly = _calculation(
        planner, required, [fmt, shorts_settings(planner.project), chosen_takes,
                            cameras, subtitles["input_sha"], mix["input_sha"]],
        problems=planner.problems + timing_problems + caption_issues + mix_issues + blocked, previous=timing)
    return timing, subtitles, mix, assembly


def current_input_sha(project_dir: Path, episode: str, item_id: str) -> str | None:
    """Отпечаток готового набора входов при исполнении, импорте или приёмке."""
    return next((unit["input_sha"] for unit in build_plan(project_dir, episode)["units"]
                 if unit["item_id"] == item_id), None)
