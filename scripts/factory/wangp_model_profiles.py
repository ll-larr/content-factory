"""Справочные профили WanGP для ответа каталога панели."""
from __future__ import annotations

import json
import math
from pathlib import Path


_PROFILE_FILE = Path(__file__).resolve().parents[2] / "knowledge" / "wangp-models.json"
_GPU_MODES = {"native-fp4": ("NVFP4", 10.0, "Blackwell"), "int4": ("Nunchaku INT4", 7.5, "Turing")}


def _profiles() -> dict:
    try:
        content = json.loads(_PROFILE_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _memory_range(value) -> list | None:
    if (isinstance(value, list) and len(value) == 2
            and all((type(bound) is int or type(bound) is float and math.isfinite(bound)) and bound > 0 for bound in value)
            and value[0] <= value[1]):
        return value
    return None


def _fit(source: dict, vram: list | None, ram: list | None, hardware: dict) -> tuple[str, str]:
    mode = source.get("hardware")
    native = _GPU_MODES.get(mode) if isinstance(mode, str) else None
    if native:
        name, minimum, architecture = native
        capability = hardware.get("compute_capability")
        if capability is None:
            return "unknown", f"Для оценки режима {name} нужна вычислительная архитектура GPU NVIDIA."
        if capability < minimum:
            return "incompatible", f"Режиму {name} нужен GPU NVIDIA {architecture} или новее."

    if vram is None or ram is None:
        return "unknown", "Для этой модели нет полного ориентира по VRAM и ОЗУ."
    gpu_memory, system_memory = hardware.get("vram_gb"), hardware.get("ram_gb")
    if gpu_memory is None or system_memory is None:
        return "unknown", "Для оценки нужен объём VRAM и ОЗУ компьютера."

    missing = [f"{label} от {limit:g} ГиБ" for label, current, limit in (
        ("VRAM", gpu_memory, vram[0]), ("ОЗУ", system_memory, ram[0]),
    ) if current < limit]
    if missing:
        required = " и ".join(missing)
        if source.get("low_memory_trial") is True and gpu_memory >= 6 and system_memory >= 16:
            return "trial", f"Ориентир с выгрузкой весов — {required}. Возможна проба с меньшим расходом памяти."
        return "heavy", f"Памяти меньше ориентира для запуска с выгрузкой весов ({required})."
    if gpu_memory == vram[0] or system_memory == ram[0]:
        return "trial", "Память на нижней границе оценки. Подходит для пробы с выгрузкой весов в ОЗУ."
    return "fits", "VRAM и ОЗУ выше нижнего ориентира для WanGP с выгрузкой весов в ОЗУ."


def _profile(source, role: str, hardware: dict) -> dict | None:
    roles = source.get("roles") if isinstance(source, dict) else None
    entry = roles.get(role) if isinstance(roles, dict) else None
    if not isinstance(entry, dict):
        return None
    quality = entry.get("quality")
    if not (type(quality) is int and 1 <= quality <= 5 or quality in ("special", "unknown")):
        quality = "unknown"
    vram, ram = _memory_range(source.get("vram")), _memory_range(source.get("ram"))
    fit, reason = _fit(source, vram, ram, hardware)
    description = " ".join(filter(None, (_text(source.get("description")), _text(entry.get("version_note")))))
    return {"family": _text(source.get("family")), "quality": quality, "vram": vram, "ram": ram,
            "description": description, "warning": _text(source.get("warning")), "fit": fit, "fit_reason": reason}


def enrich_roles(roles: list[dict], hardware: dict) -> None:
    profiles = _profiles()
    if not profiles:
        return
    for row in roles:
        if not row["wangp_supported"]:
            continue
        role = row["role"].removeprefix("audio.")
        candidates = [item for item in row["candidates"] if item["provider"] == "wangp"]
        for item in candidates:
            if profile := _profile(profiles.get(item["model"]), role, hardware):
                item["profile"] = profile
        if any("local_available" in item for item in candidates):
            continue
        reference = []
        for model, source in sorted(profiles.items()):
            if profile := _profile(source, role, hardware):
                reference.append({"name": _text(source.get("name")) or model, "model": model, "provider": "wangp",
                                  "profile": profile, "selectable": False, "availability_status": "unknown"})
        if reference:
            row["reference_models"] = reference
