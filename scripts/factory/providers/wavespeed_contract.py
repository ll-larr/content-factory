"""Контракты WaveSpeed из карточек. Выбор режима и смета работают офлайн."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Callable

from factory.providers.base import ProviderError

_PROJECT_RESOLUTIONS = {
    "854x480": ("480p", "16:9"), "480x854": ("480p", "9:16"),
    "1280x720": ("720p", "16:9"), "720x1280": ("720p", "9:16"),
    "1920x1080": ("1080p", "16:9"), "1080x1920": ("1080p", "9:16"),
}


class WaveSpeedError(ProviderError):
    """Ошибка WaveSpeed."""


def valid_path(path: str) -> bool:
    return bool(isinstance(path, str)
                and re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+", path)
                and not {".", ".."}.intersection(path.split("/")))


@dataclass(frozen=True)
class WaveSpeedRequest:
    path: str
    fields: dict
    media_fields: tuple[str, ...]
    cost: Decimal

    def payload(self, encode_media: Callable[[str], str]) -> dict:
        body = self.fields.copy()
        for name in self.media_fields:
            value = body[name]
            if isinstance(value, list):
                body[name] = [encode_media(str(image)) for image in value]
            else:
                body[name] = encode_media(str(value))
        return body

    def estimate(self) -> Decimal:
        return self.cost


def _resolution_fields(rules: dict, aspect: str, requested: str | None) -> tuple[str, dict]:
    requested = requested or rules["default_resolution"]
    aliases = rules.get("resolution_aliases", {})
    resolution = aliases.get(requested, requested)
    supported = rules["native_resolutions"]
    if resolution not in supported:
        accepted = [*supported, *(key for key, value in aliases.items() if value in supported)]
        raise WaveSpeedError(
            f"разрешение {requested!r} в этом режиме недоступно, допустимы {', '.join(accepted)}")

    style = rules.get("resolution_field", "resolution")
    if style == "size":
        return resolution, {"size": rules["sizes"][resolution][aspect]}
    if style is None:
        return resolution, {}
    return resolution, {style: resolution}


def _price(rules: dict, resolution: str, tier: str | None, body: dict, count: int) -> Decimal:
    if "usd_per_mebipixel" in rules:
        # Krea округляет размеры вверх до кратных 16, а цену — вверх до 0,000001 $.
        width, height = (int(dimension) for dimension in body["size"].split("*"))
        pixels = ((width + 15) // 16) * ((height + 15) // 16) * 256
        cost = Decimal(str(rules["usd_per_mebipixel"])) * pixels * (1 + count) / (1024**2)
        return cost.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)

    base = rules["rates"][resolution]
    if isinstance(base, dict):
        if tier not in base:
            raise WaveSpeedError(f"качество {tier!r} недоступно для {resolution}")
        base = base[tier]
    surcharge = Decimal(str(rules.get("usd_per_ref", 0))) * count
    return Decimal(str(base)) * body.get("duration", 1) + surcharge


def _media_value(value) -> bool:
    return isinstance(value, Path) or isinstance(value, str) and bool(value.strip())


def _media_fields(rules: dict, image: bool, refs: list | tuple, start, end) -> dict:
    if image:
        if not refs:
            return {}
        primary_field = rules.get("primary_ref_field")
        if primary_field:
            media = {primary_field: refs[0]}
            if len(refs) > 1:
                media[rules["refs_field"]] = list(refs[1:])
            return media
        return {rules["refs_field"]: list(refs)}

    if refs:
        return {rules["refs_field"]: [start, *refs]} if start else {}
    media = {rules.get("start_field", "image"): start} if start else {}
    if end:
        media[rules["end_field"]] = end
    return media


def resolve_contract(card: dict, params: dict, *, require_media: bool = False) -> WaveSpeedRequest:
    """Собрать запрос и цену из одной конфигурации, без чтения медиа и сети.

    План и панель могут проверять возможности до появления файлов. Для сабмита
    обязательные кадр и промпт проверяются перед кодированием входов.
    """
    pv = card["providers"]["wavespeed"]
    base = pv["contract"]
    image = card["type"] == "image"
    refs = params.get("refs") or []
    start, end = params.get("start_frame"), params.get("end_frame")
    if (not isinstance(refs, (list, tuple)) or not all(_media_value(ref) for ref in refs)
            or any(value and not _media_value(value) for value in (start, end))):
        raise WaveSpeedError("некорректный путь кадра или список референсов")
    if params.get("audio") or params.get("video") or params.get("reference_audio"):
        raise WaveSpeedError("этот режим WaveSpeed принимает только изображения на входе")
    if image and (start or end):
        raise WaveSpeedError("для редактирования изображения передайте входы в refs")
    if not image and refs and end:
        raise WaveSpeedError("видео с референсами не принимает одновременно конечный кадр")

    if refs:
        if "refs" not in base:
            raise WaveSpeedError("модель не принимает референсы в этом режиме")
        if len(refs) > pv["max_refs"]:
            raise WaveSpeedError(f"допустимо до {pv['max_refs']} референсов, передано {len(refs)}")
        variant = base["refs"]
    elif image:
        variant = base["text"]
    else:
        variant = base.get("end", {}) if end else {}

    rules = {**base, **variant}
    path = rules.get("id", pv["id"])
    if not valid_path(path):
        raise WaveSpeedError("в карточке требуется точный путь модели WaveSpeed")
    if end and not rules.get("end_field"):
        raise WaveSpeedError("модель не принимает конечный кадр")
    if require_media and not image and not start and (not end or rules.get("require_start", True)):
        raise WaveSpeedError("для видео требуется стартовый кадр")

    prompt = params.get("prompt")
    if (require_media and not prompt) or (prompt is not None and not isinstance(prompt, str)):
        raise WaveSpeedError("требуется текстовый промпт")
    if require_media and not prompt.strip():
        raise WaveSpeedError("требуется непустой промпт")
    if refs and rules.get("opening_ref"):
        prompt = f"Start the shot with the framing and composition of {rules['opening_ref']}.\n{prompt or ''}"
    limit = rules.get("max_prompt_length")
    if limit and prompt and len(prompt) > limit:
        raise WaveSpeedError(f"промпт длиннее {limit} символов")
    body = {"prompt": prompt or "", **rules.get("fixed", {})}

    requested = params.get("resolution")
    if requested is not None and not isinstance(requested, str):
        raise WaveSpeedError("разрешение должно быть строкой")
    preset, size_aspect = _PROJECT_RESOLUTIONS.get(requested, (requested, None))
    aspect = params.get("aspect_ratio") or size_aspect or "16:9"
    if size_aspect and aspect != size_aspect:
        raise WaveSpeedError(f"размер {requested} соответствует {size_aspect}, указан формат {aspect}")
    ratios = rules.get("aspect_ratios", card["aspect_ratios"])
    if aspect not in ratios:
        raise WaveSpeedError(f"формат {aspect!r} недоступен, допустимы {', '.join(ratios)}")
    if rules.get("send_aspect", True):
        body["aspect_ratio"] = aspect
    resolution, size_fields = _resolution_fields(rules, aspect, preset)
    body.update(size_fields)

    tier = params.get("tier")
    quality = rules.get("quality")
    if quality:
        tier = tier or quality["default"]
        if tier not in quality["values"]:
            raise WaveSpeedError(f"качество {tier!r} недоступно, допустимы {', '.join(quality['values'])}")
        body[quality["field"]] = tier
    elif tier:
        raise WaveSpeedError(f"модель не поддерживает выбор качества {tier!r}")

    if not image:
        duration = params.get("duration")
        if duration is None:
            duration = rules.get("default_duration", 5)
        allowed = rules.get("allowed_durations", card["allowed_durations"])
        if isinstance(duration, bool) or duration not in allowed:
            raise WaveSpeedError(f"длительность {duration!r} с недоступна в этом режиме, допустимы {allowed}")
        body["duration"] = int(duration)

    media = _media_fields(rules, image, refs, start, end)
    body.update(media)
    return WaveSpeedRequest(path, body, tuple(media), _price(rules, resolution, tier, body, len(refs)))
