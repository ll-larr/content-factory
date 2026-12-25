"""Карточки персонажей и локальные привязки LoRA для конкретного задания."""
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from factory.artifact import ArtifactError, canonical_block, load_artifact
from factory.safety import inside
from factory.shots import is_plan_id


class CharacterError(ValueError):
    pass


_CARD_KEYS = ("id", "name", "appearance", "appearance_revision", "source_ref",
              "loras", "voice_profile", "approved", "aliases")
CHARACTER_TOKEN_NAME = r"[\w.-]+(?: +[\w.-]+)*"
_CHARACTER_TOKEN = re.compile(r"\{\{\s*char\s*:\s*(" + CHARACTER_TOKEN_NAME + r")\s*\}\}")
_STAGES = {"portrait": "portrait", "character_ref": "portrait", "image": "image",
           "frame": "image", "storyboard": "image", "video": "video", "segment": "video"}


def file_sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Characters:
    def __init__(self, project_dir: Path, profiles, *, asset_path: Callable[[Path], Path] | None = None):
        if not isinstance(profiles, dict):
            raise CharacterError("character_profiles должен быть объектом с ID персонажей")
        self.root = project_dir
        self.profiles = profiles
        self.asset_path = asset_path
        self._cards: dict = {}

    def resolve(self, value, *, stable: bool = False) -> str:
        if not is_plan_id(value):
            raise CharacterError(f"некорректный ID персонажа {value!r}")
        if stable or value in self.profiles:
            return value
        matches = [key for key, profile in self.profiles.items()
                   if isinstance(profile, dict) and (value == profile.get("name") or
                      value in (profile["aliases"] if isinstance(profile.get("aliases"), list) else []))]
        if len(matches) > 1:
            raise CharacterError(f"неоднозначное имя персонажа {value!r}, укажите постоянный ID")
        return matches[0] if matches else value

    def card(self, character_id: str) -> dict:
        if character_id in self._cards:
            return self._cards[character_id]
        if not is_plan_id(character_id):
            raise CharacterError(f"некорректный ID персонажа {character_id!r}")
        profile = self.profiles.get(character_id, {})
        if not isinstance(profile, dict):
            raise CharacterError(f"{character_id}: карточка персонажа должна быть объектом")
        card_input = profile.get("card", f"bible/characters/{character_id}.md")
        if not isinstance(card_input, str) or not inside(self.root, self.root / card_input):
            raise CharacterError(f"{character_id}: карточка должна находиться внутри проекта")
        metadata = {}
        try:
            path = self.root / card_input
            if self.asset_path is not None:
                path = self.asset_path(path)
            if path.is_file():
                metadata = load_artifact(path).meta
        except (ArtifactError, OSError, ValueError) as exc:
            raise CharacterError(f"{character_id}: карточка не читается ({exc})") from None
        card = {key: metadata[key] for key in _CARD_KEYS if key in metadata}
        card.update({key: profile[key] for key in _CARD_KEYS if key in profile})
        if card.get("id", character_id) != character_id:
            raise CharacterError(f"{character_id}: ID в карточке не совпадает с привязкой")
        if "approved" not in card and "status" in metadata:
            card["approved"] = metadata["status"] == "approved"
        if path.is_file() and "appearance" not in card:
            try:
                card["appearance"] = canonical_block(path, "appearance")
            except (ArtifactError, OSError):
                pass
        self._cards[character_id] = card
        return card

    def voice_bindings(self) -> Iterator[tuple[str, dict]]:
        folder = self.root / "bible" / "characters"
        ids = set(self.profiles)
        if inside(self.root, folder):
            ids.update(path.stem for path in folder.glob("*.md"))
        for character_id in sorted(ids):
            try:
                profile = self.card(character_id).get("voice_profile")
            except CharacterError:
                continue
            if isinstance(profile, dict):
                yield character_id, profile

    def intent(self) -> dict:
        fields = ("appearance", "appearance_revision", "source_ref", "loras", "voice_profile", "approved")
        return {key: {field: card[field] for field in fields if field in card}
                for key, card in self._cards.items()}

    def lora_declarations(self, ids: list[str], stage: str) -> list[dict]:
        result = []
        keys = ("id", "file", "version", "sha256", "models", "group", "required", "strength", "trigger")
        for character_id in ids:
            try:
                card = self.card(character_id)
            except CharacterError:
                continue  # select_loras reports the invalid card in the unit.
            bindings = card.get("loras", [])
            if not isinstance(bindings, list):
                continue
            applied = [{key: binding[key] for key in keys if key in binding} for binding in bindings
                       if isinstance(binding, dict) and stage in _binding_stages(binding)]
            result.append({"character_id": character_id, "loras": applied,
                           "appearance": card.get("appearance"), "revision": card.get("appearance_revision")})
        return result

    def appearance(self, character_id: str) -> str:
        card = self.card(character_id)
        if card.get("approved") is False:
            raise CharacterError(f"{character_id}: сначала утвердите внешность персонажа")
        appearance = card.get("appearance")
        if not isinstance(appearance, str) or not appearance.strip():
            raise CharacterError(f"{character_id}: добавьте описание внешности в карточку персонажа")
        return appearance.strip()

    def scene(self, entry: dict) -> list[str]:
        declared = entry.get("characters", [])
        if not isinstance(declared, list):
            raise CharacterError("characters: укажите список ID персонажей")
        ids = [self.resolve(name, stable=True) for name in declared]
        ids.extend(self.resolve(name) for name in _CHARACTER_TOKEN.findall(entry["prompt"]))
        action = entry.get("action", entry.get("character_action"))
        if isinstance(action, str):
            ids.extend(self.resolve(name) for name in _CHARACTER_TOKEN.findall(action))
        refs = entry.get("refs", [])
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            raise CharacterError("refs: укажите список путей к референсам")
        ids.extend(character for ref in refs if (character := self.ref_character(ref)) is not None)
        return list(dict.fromkeys(ids))

    def ref_character(self, ref: str) -> str | None:
        parts = ref.replace("\\", "/").split("/")
        if len(parts) == 3 and parts[:2] == ["bible", "characters"] and parts[2].endswith("-ref.png"):
            return self.resolve(parts[2][:-len("-ref.png")])
        return None

    def expand(self, prompt: str) -> str:
        return _CHARACTER_TOKEN.sub(lambda token: self.appearance(self.resolve(token[1])), prompt)


def _read_adapter(entry: dict, provider, model, capabilities: dict) -> dict:
    adapter_id = entry.get("id")
    rel_path = entry.get("file", adapter_id)
    if not is_plan_id(adapter_id) or not isinstance(rel_path, str) or not rel_path:
        raise CharacterError("укажите ID и файл LoRA")
    version, expected = entry.get("version"), entry.get("sha256")
    if (type(version) not in (str, int) or not str(version).strip()
            or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected)):
        raise CharacterError("подтвердите версию и SHA-256 файла")
    if capabilities.get("supports_lora") is not True:
        raise CharacterError(f"модель {provider}/{model} не подтвердила поддержку LoRA")
    compatible = entry.get("models", [])
    if isinstance(compatible, str):
        compatible = [compatible]
    group = entry.get("group")
    groups = capabilities.get("lora_groups", [])
    if not (isinstance(compatible, list) and (model in compatible or f"{provider}/{model}" in compatible)
            or isinstance(group, str) and isinstance(groups, list) and group in groups):
        raise CharacterError(f"адаптер несовместим с моделью {provider}/{model}")
    strength = entry.get("strength", 1.0)
    strength_range = capabilities.get("lora_strength_range", [0.0, 2.0])
    if (not isinstance(strength_range, list) or len(strength_range) != 2
            or not all(type(value) in (int, float) for value in strength_range)
            or not strength_range[0] <= strength_range[1]):
        raise CharacterError("модель не объявила допустимый диапазон силы LoRA")
    low, high = strength_range
    if type(strength) not in (int, float) or not low <= strength <= high:
        raise CharacterError(f"укажите силу LoRA от {low} до {high}")
    directory = os.environ.get("CONTENT_FACTORY_LORA_DIR")
    if not directory:
        raise CharacterError("настройте локальный каталог LoRA")
    folder = Path(directory)
    path = folder / rel_path
    if Path(rel_path).anchor or not inside(folder, path):
        raise CharacterError("LoRA должна находиться в локальном каталоге адаптеров")
    try:
        actual = file_sha(path)
    except OSError:
        raise CharacterError("файл LoRA отсутствует или не читается") from None
    if actual != expected.lower():
        raise CharacterError("файл LoRA изменился, подтвердите новую версию и SHA-256")
    trigger = entry.get("trigger")
    if trigger is not None and (not isinstance(trigger, str) or not trigger.strip()):
        raise CharacterError("укажите непустой текст триггера или уберите поле")
    result = {"id": adapter_id, "file": path.resolve().relative_to(folder.resolve()).as_posix(),
              "version": version, "sha256": actual, "strength": float(strength)}
    if trigger:
        result["trigger"] = trigger.strip()
    return result


def _binding_stages(binding: dict) -> set[str]:
    stages = binding.get("stages", [binding.get("stage")])
    if not isinstance(stages, list) or not stages or not all(
            isinstance(value, str) and value in _STAGES for value in stages):
        return set()
    return {_STAGES[value] for value in stages}


def select_loras(characters: Characters, ids: list[str], stage: str, exception,
                 provider, model, capabilities: dict) -> tuple[list[dict], list[dict], list[str]]:
    """Порядок карточек и адаптеров остаётся порядком входного запроса."""
    problems, omitted, entries = [], [], []
    if exception is not None and (
            not isinstance(exception, dict) or exception.get("confirmed") is not True
            or exception.get("stage") != stage or stage == "portrait" or len(ids) < 2
            or not isinstance(exception.get("omit"), list) or not exception["omit"]
            or not all(is_plan_id(key) for key in exception["omit"])):
        problems.append(f"подтвердите исключение LoRA для этой общей сцены и стадии {stage}")
        exception = None
    skip = set(exception["omit"]) if exception else set()
    seen_skips: set[str] = set()
    for character_id in ids:
        try:
            card = characters.card(character_id)
        except CharacterError as exc:
            problems.append(str(exc))
            continue
        bindings = card.get("loras", [])
        if not isinstance(bindings, list) or not all(isinstance(binding, dict) for binding in bindings):
            problems.append(f"{character_id}: loras должен быть списком привязок")
            continue
        for binding in bindings:
            stages = _binding_stages(binding)
            if not stages:
                problems.append(f"{character_id}: укажите стадии привязки LoRA {binding.get('id')!r}")
                continue
            if stage not in stages:
                continue
            label = str(binding.get("id") or "без ID")
            required = binding.get("required", True)
            if type(required) is not bool:
                problems.append(f"LoRA {label}: required должен быть true или false")
                continue
            if label in skip:
                omitted.append({"id": label, "reason": "исключение подтверждено для этой сцены"})
                seen_skips.add(label)
                continue
            try:
                adapter = _read_adapter(binding, provider, model, capabilities)
            except CharacterError as exc:
                if required:
                    problems.append(f"LoRA {label} ({character_id}): {exc}")
                else:
                    omitted.append({"id": label, "reason": str(exc)})
                continue
            entries.append((character_id, required, adapter))

    if missing := skip - seen_skips:
        problems.append(f"Для этой сцены и стадии не назначены LoRA {', '.join(sorted(missing))}")

    mandatory_cast = {character_id for character_id, required, _ in entries if required}
    adapter_cast = {character_id for character_id, _, _ in entries}
    mandatory_adapters = {tuple(_adapter_inputs(entry).items()) for _, required, entry in entries if required}
    identities = {tuple(_adapter_inputs(entry).items()) for _, _, entry in entries}
    if len(mandatory_adapters) > 1 and len(mandatory_cast) > 1:
        problems.append("конфликт обязательных LoRA общего кадра. Подтвердите исключение "
                        "для этой сцены или разделите сцену")
    elif len(identities) > 1 and len(adapter_cast) > 1:
        applicable = []
        for character_id, required, adapter in entries:
            if required or mandatory_cast == {character_id}:
                applicable.append((character_id, required, adapter))
            else:
                omitted.append({"id": adapter["id"], "reason": "общий кадр по референсам"})
        entries = applicable

    adapters = [(required, adapter) for _, required, adapter in entries]
    for field in ("id", "file"):
        unique = {}
        for required, adapter in adapters:
            key = adapter[field]
            if key not in unique:
                unique[key] = (required, adapter)
                continue
            previous_required, previous = unique[key]
            if _adapter_inputs(adapter) == _adapter_inputs(previous):
                unique[key] = (required or previous_required, previous)
            elif required and previous_required:
                problems.append(f"LoRA {adapter['id']}: заданы несовместимые версии или параметры одного адаптера")
            elif required:
                omitted.append({"id": previous["id"], "reason": "конфликт с обязательной привязкой"})
                del unique[key]
                unique[key] = (True, adapter)
            else:
                omitted.append({"id": adapter["id"], "reason": "конфликт привязок одного адаптера"})
        adapters = list(unique.values())
    if not adapters:
        return [], omitted, problems
    limit = capabilities.get("max_loras", 1)
    if type(limit) is not int or limit < 0:
        problems.append("модель не объявила допустимое количество LoRA")
        limit = 0
    must_have = sum(required for required, _ in adapters)
    if must_have > limit:
        problems.append(f"модель поддерживает не более {limit} LoRA за один запрос")
    selected, free = [], limit - must_have
    for required, adapter in adapters:
        if required or free > 0:
            selected.append(adapter)
            free -= not required
        else:
            omitted.append({"id": adapter["id"], "reason": "лимит LoRA выбранной модели"})
    return selected, omitted, problems


def _adapter_inputs(adapter: dict) -> dict:
    return {key: value for key, value in adapter.items() if key != "id"}


def with_triggers(prompt: str, adapters: list[dict]) -> str:
    triggers = dict.fromkeys(adapter["trigger"] for adapter in adapters if adapter.get("trigger"))
    for trigger in triggers:
        if not re.search(rf"(?<![\w-]){re.escape(trigger)}(?![\w-])", prompt, flags=re.IGNORECASE):
            prompt = f"{prompt}\n{trigger}"
    return prompt
