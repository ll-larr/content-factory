"""Локальный каталог моделей Codex для панели."""
from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from factory.text import _codex_cli

_BUNDLED_TIMEOUT_SECONDS = 5
_BUNDLED_CACHE_SECONDS = 60
_bundled_lock = threading.Lock()
_bundled_cache: tuple[str, float, list[dict]] | None = None


def _shape(raw: object) -> list[dict]:
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, list):
        return []

    rows = {}
    for model in models:
        if not isinstance(model, dict) or model.get("visibility") != "list":
            continue
        slug = model.get("slug")
        if not isinstance(slug, str) or not slug.strip() or slug in rows:
            continue
        display_name = model.get("display_name")
        levels = model.get("supported_reasoning_levels")
        efforts = []
        if isinstance(levels, list):
            for level in levels:
                effort = level.get("effort") if isinstance(level, dict) else None
                if isinstance(effort, str) and effort and effort not in efforts:
                    efforts.append(effort)
        default = model.get("default_reasoning_level")
        modalities = model.get("input_modalities")
        rows[slug] = {
            "id": slug,
            "label": display_name if isinstance(display_name, str) and display_name.strip() else slug,
            "efforts": efforts,
            "default_effort": default if isinstance(default, str) and default else None,
            "supports_images": "image" in modalities if isinstance(modalities, list) else None,
        }
    return list(rows.values())


def _read_bundled(binary: str) -> list[dict]:
    # Не подставляем пользовательские настройки и вход даже для команды,
    # которая по флагу --bundled читает только данные из бинарника.
    try:
        with tempfile.TemporaryDirectory(prefix="factory-codex-catalog-") as directory:
            env = _codex_cli._system_environment()
            env["CODEX_HOME"] = directory
            done = subprocess.run(
                [binary, "debug", "models", "--bundled"], cwd=directory, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                errors="replace", timeout=_BUNDLED_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return _shape(json.loads(done.stdout)) if done.returncode == 0 else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def codex_models() -> list[dict]:
    """Модели и effort из локального кэша Codex или из установленного CLI."""
    global _bundled_cache
    try:
        binary = _codex_cli._find_executable()
    except (OSError, ValueError, RuntimeError):
        return []
    if not binary:
        return []

    try:
        cache = _codex_cli._codex_home() / "models_cache.json"
        rows = _shape(json.loads(cache.read_text(encoding="utf-8")))
    except (OSError, ValueError, RuntimeError):
        rows = []
    if rows:
        return rows

    with _bundled_lock:
        if (_bundled_cache is None or _bundled_cache[0] != binary
                or time.monotonic() >= _bundled_cache[1]):
            rows = _read_bundled(binary)
            _bundled_cache = (binary, time.monotonic() + _BUNDLED_CACHE_SECONDS, rows)
        return copy.deepcopy(_bundled_cache[2])
