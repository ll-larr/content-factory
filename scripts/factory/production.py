"""Один запуск медиа для CLI, панели и автопилота."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import tempfile
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import fmean
from time import monotonic
from uuid import uuid4

from factory import takes
from factory.ffmpeg_tools import FfmpegError, apply_voice_process, ensure_png, run_ffmpeg
from factory.manifest import Manifest, ManifestConflict, ManifestError
from factory.models import (ModelError, duration_problem, validate_audio_model,
                            validate_image_model, validate_video_model)
from factory.artifact import has_canonical
from factory.preprod import (PAID_STAGES, artifact_state, episode_cast, fact_check_problem,
                             full_run_fact_check_problem, genre_stage_problem, project_artifacts, unit_stage)
from factory.production_plan import build_plan
from factory.project import WAVESPEED_AUTO_MODELS, load_project
from factory.providers import get_provider
from factory.providers.base import BaseHTTPProvider, ProviderError, ProviderJobFailed
from factory.providers.local_state import LockBusy, lock_file
from factory.providers.wavespeed import WaveSpeedProvider
from factory.providers.wavespeed_contract import resolve_contract
from factory.safety import inside, is_safe_name
from factory.scene_models import AUTO_CANDIDATES, with_pending_media

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge"
LOCAL = {"wangp", "voicestudio"}
ROLES = {"portrait", "image", "video", "tts", "music", "sfx", "foley", "lipsync"}
MEDIA = {"refs", "start_frame", "end_frame", "video", "audio"}
TEXT = {"prompt", "text", "input", "instructions", "negative_prompt", "voice", "voice_description"}
EXTERNAL_PARAMS = MEDIA | TEXT | {
    "voice", "voice_description", "language", "tier", "duration", "resolution",
    "aspect_ratio", "fps", "num_frames", "size", "seed", "movement_amplitude",
    "response_format", "steps", "guidance_scale", "speed", "ambience",
}
STAGE_ROLES = {
    "characters": {"portrait"}, "storyboard": {"image"}, "segments": {"video"},
    "audio": {"tts", "music", "sfx"}, "foley": {"foley"}, "lipsync": {"lipsync"},
}
_AUTO_GRANT_ROLES = {
    WAVESPEED_AUTO_MODELS["image"]: {"portrait", "image"},
    WAVESPEED_AUTO_MODELS["video"]: {"video"},
}
READY_STATES = {"completed", "complete", "success", "succeeded", "done", "ready"}
FAIL_STATES = {"failed", "error", "expired"}
CANCEL_STATES = {"cancelled", "canceled"}
QUEUE_STATES = {"queued", "created", "pending"}
RUNNING_STATES = {"processing", "in_progress", "running", "starting", "in progress"}
_PROVIDER_STATUS_BUDGET = 2.0


class ProductionError(ManifestError):
    """Нельзя начать операцию в условиях этого прогона."""


class ProductionConflict(ManifestConflict, ProductionError):
    """План или состояние прогона изменились."""


def _money(value, title: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ProductionError(f"{title}: требуется известная сумма в USD")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ProductionError(f"{title}: требуется известная сумма в USD") from None
    if not amount.is_finite() or amount < 0 or not math.isfinite(float(amount)):
        raise ProductionError(f"{title}: требуется конечная неотрицательная сумма в USD")
    return amount


def _attempts(manifest: Manifest):
    for unit in manifest.data.get("units", {}).values():
        yield from unit.get("attempts", {}).values()


def _held(attempt: dict) -> Decimal:
    if attempt.get("funds_status") not in {"reserved", "estimated"}:
        return Decimal(0)
    budget = _money(attempt.get("reserved_usd", attempt["estimate"]), "резерв")
    return max(Decimal(0), budget - _money(attempt.get("confirmed_usd", attempt.get("credits_spent", 0)), "расход"))


def _queued_cost(run: dict) -> Decimal:
    if run["status"] != "active":
        return Decimal(0)
    return sum((_money(row["amount"], "резерв партии") for batch in run.get("batches", {}).values()
                for row in batch.values()), Decimal(0))


def _budget(project, manifest: Manifest) -> dict:
    limit = project.raw.get("budget_usd")
    # Сложение по строкам исключает накопление ошибок float на границе лимита.
    spent = sum((_money(item.get("credits_spent_exact", item.get("credits_spent", 0)), "расход проекта")
                 for item in manifest.data["items"].values()), Decimal(0))
    pending = sum((_held(a) for a in _attempts(manifest)
                   if a.get("funds_status") == "reserved"), Decimal(0))
    pending += sum((_queued_cost(run) for run in manifest.data.get("runs", {}).values()), Decimal(0))
    estimated = sum((_held(a) for a in _attempts(manifest)
                     if a.get("funds_status") == "estimated"), Decimal(0))
    return {"limit": _money(limit, "бюджет проекта") if limit is not None else None,
            "spent": spent, "reserved": pending, "estimated": estimated}


def _remaining(budget: dict) -> Decimal | None:
    return (budget["limit"] - budget["spent"] - budget["reserved"] - budget["estimated"]
            if budget["limit"] is not None else None)


def _public_budget(budget: dict) -> dict:
    return {name: float(value) if value is not None else None
            for name, value in {**budget, "left": _remaining(budget)}.items()}


def _redact(text: str) -> str:
    for key, secret in os.environ.items():
        if secret and (key.endswith(("_API_KEY", "_TOKEN", "_SECRET"))
                       or (key.startswith("CONTENT_FACTORY_") and
                           key.endswith(("_KEY", "_ROOT", "_DIR", "_PYTHON", "_URL")))):
            if len(secret) <= 4 and secret.isalnum():
                text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", "[настройка машины]", text)
            else:
                text = text.replace(secret, "[настройка машины]")
    text = re.sub(r"(?i)(?:\bfile://|(?<!\w)[a-z]:[\\/]|\\\\)[^\s'\";,]+", "[локальный путь]", text)
    # Сохраняем путь веб-ссылки, чтобы источник оставался открываемым. Маскировка
    # ключей действует и в ссылках, шаблон локальных путей проверяет параметры URL.
    return re.sub(r"(?i)(?P<web>\b(?:https?://|www\.)[^\s'\";,<>()?#]+)"
                  r"|(?<![\w:/])/(?:[^/\s'\";,]+/)+[^/\s'\";,]*",
                  lambda match: match["web"] or "[локальный путь]", text)


def _safe(value) -> str:
    """Пользовательские сообщения не включают пути машины и значения ключей."""
    return " ".join(_redact(str(value)).split())[:600]


def _relative_asset(root: Path, value) -> Path:
    if not isinstance(value, (str, Path)):
        raise ProductionError("вход медиа должен ссылаться на файл проекта")
    path = root / value
    if not inside(root, path) or not path.is_file():
        raise ProductionError("вход медиа недоступен в каталоге проекта")
    return path.resolve()


def _transfers(root: Path, plan: dict, unit: dict) -> list[dict]:
    deps = set(unit.get("deps", ()))
    accepted = {entry["selected"]["file"]: entry for entry in plan["units"]
                if entry["item_id"] in deps and entry.get("current") and entry.get("selected")}
    fields = unit.get("params") or {}
    result = []
    for name in sorted(TEXT & fields.keys()):
        value = fields[name]
        if isinstance(value, str) and value:
            result.append({"field": name, "kind": "text", "text": _redact(value)})
    for name in sorted(MEDIA & fields.keys()):
        values = fields[name] if name == "refs" else [fields[name]]
        for value in values or []:
            if not value:
                continue
            path = _relative_asset(root, value)
            entry = accepted.get(str(path))
            transfer = {"field": name, "file": path.relative_to(root).as_posix(),
                        "sha256": takes._sha(path)}
            if entry:
                chosen = entry["selected"]
                if transfer["sha256"] != chosen["sha256"]:
                    raise ProductionConflict("принятый файл изменился")
                transfer.update(kind="take", item_id=entry["item_id"], take_id=chosen["take_id"])
            else:
                transfer["kind"] = "project_asset"
            result.append(transfer)
    return result


def _role(unit: dict) -> str:
    return "portrait" if unit.get("kind") == "character_ref" else unit["role"]


def _approval_sha(root: Path, plan: dict, project, items: list[dict]) -> str:
    versions = [{key: item[key] for key in ("item_id", "provider", "model", "version", "input_sha", "inputs",
                                           "estimate_exact", "contract_sha", "status")}
                for item in items if item["required"]]
    selected = [(unit["item_id"], unit["selected"].get("take_id"), unit["selected"]["sha256"])
                for unit in plan["units"] if unit.get("required") and unit.get("current") and unit.get("selected")]
    context = {"plan_sha": plan["plan_sha"], "takes": sorted(selected), "operations": versions,
               "settings": _settings_sha(project.raw), "budget_usd": project.raw.get("budget_usd"),
               "mode": project.raw.get("autonomy"), "bypass_permission": project.bypass_permission,
               "files": _file_versions(root, plan["episode"])}
    return hashlib.sha256(takes._json_bytes(context)).hexdigest()


def _external_price(provider, unit: dict, params: dict, card: dict | None = None) -> Decimal:
    if getattr(provider, "unit", None) not in {"$", "USD"}:
        raise ProductionError("цена исполнителя не подтверждена в USD")
    estimate_method = getattr(provider.estimate, "__func__", None)
    tariff = provider._pv(card) if card and isinstance(provider, BaseHTTPProvider) else {}
    if tariff.get("contract") and estimate_method is WaveSpeedProvider.estimate:
        return _money(resolve_contract(card, params).estimate(), "цена исполнителя")
    if tariff and estimate_method in {BaseHTTPProvider.estimate, WaveSpeedProvider.estimate}:
        tier = tariff.get("tiers", {}).get(params.get("tier") or tariff.get("default_tier")) or {}
        fixed = tier.get("usd_per_image", tariff.get("usd_per_image"))
        if fixed is not None:
            return _money(fixed, "цена исполнителя за запрос")
        per_second = _money(tier.get("usd_per_sec", tariff.get("usd_per_sec")), "цена исполнителя за секунду")
        seconds = _money(params.get("duration"), "оплачиваемая длительность")
        if not seconds:
            raise ProductionError("цена за секунду требует положительной длительности")
        multiplier = Decimal(1)
        if tariff.get("pricing") == "scaled":
            multiplier = _money(tariff.get("res_mult", {}).get(params.get("resolution")), "тариф за разрешение")
            if not multiplier:
                raise ProductionError("тариф за разрешение должен быть положительным")
        return _money(per_second * seconds * multiplier, "цена исполнителя")
    return _money(provider.estimate(unit["model"], params), "цена исполнителя")


def _execution_gate(root: Path, episode: str, unit: dict | None = None) -> list[str]:
    problem = fact_check_problem(root, episode)
    problems = [_safe(problem)] if problem else []
    if not unit:
        return problems
    role = _role(unit)
    stage = next((name for name, roles in STAGE_ROLES.items() if role in roles), None)
    stage_problem = genre_stage_problem(root, stage) if stage else None
    if stage_problem:
        problems.append(_safe(stage_problem))
    if role in {"portrait", "image"}:
        script = takes._episode_dir(root, episode) / "script.md"
        if not inside(root, script) or artifact_state(root, script) != "approved":
            problems.append("Сначала утвердите сценарий серии")
    if role == "image":
        project = takes.load_episode_project(root, episode)
        guide = root / "bible/style-guide.md"
        inline = project.raw.get("style")
        if (not isinstance(inline, str) or not inline.strip()) and (
                not inside(root, guide) or artifact_state(root, guide) != "approved"
                or not has_canonical(guide, "style")):
            problems.append("Сначала утвердите описание стиля серии")
    return problems


def preview(project_dir: Path, episode: str) -> dict:
    """Смета и входы известных операций. Обращений к исполнителям здесь нет."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    project = load_project(root / "project.json")
    plan = build_plan(root, episode, manifest=manifest)
    return _preview(root, plan, project, manifest)


def _preview(root: Path, plan: dict, project, manifest: Manifest) -> dict:
    episode = plan["episode"]
    budget = _public_budget(_budget(project, manifest))
    gate = _execution_gate(root, episode)
    items = []
    for unit in plan["units"]:
        item = {key: unit.get(key) for key in ("item_id", "kind", "role", "provider", "model", "version",
                                               "model_auto", "model_label", "model_reason",
                                               "status", "input_sha", "required", "current", "attempt_id", "reuse_reason")}
        item["role"] = _role(unit)
        local = unit["provider"] in LOCAL
        item["execution"] = "local" if local else "external" if unit["provider"] else None
        item["estimate_usd"] = None
        item["estimate_exact"] = None
        item["contract_sha"] = None
        item["inputs"] = []
        item["problems"] = [_safe(p) for p in dict.fromkeys(unit["problems"] + unit.get("generation_problems", []))]
        item["duration_s"] = unit["params"].get("duration")
        if unit["required"] and unit["status"] in {"ready", "waiting", "blocked"}:
            try:
                item["inputs"] = _transfers(root, plan, unit)
                if local:
                    item["estimate_usd"] = 0.0
                    item["estimate_exact"] = "0"
                elif unit["provider"] and unit["model"]:
                    adapter = get_provider(unit["provider"], KNOWLEDGE_DIR)
                    params = _external_params(unit["params"])
                    future = _future_media(unit, item["inputs"])
                    card = _provider_card(adapter, unit, params, future=future)
                    if unit["provider"] == "wavespeed":
                        params = with_pending_media(params, future)
                    item["contract_sha"] = _contract_sha(card)
                    amount = _external_price(adapter, unit, params, card)
                    item["estimate_usd"], item["estimate_exact"] = float(amount), str(amount)
            except (ManifestError, ProviderError, ModelError, OSError, ValueError, TypeError) as exc:
                item["problems"].append(_safe(exc))
            if unit["status"] == "ready":
                item["problems"].extend(p for p in _execution_gate(root, episode, unit) if p not in gate)
        items.append(item)
    return {"episode": episode, "plan_sha": plan["plan_sha"], "items": items,
            "approval_sha": _approval_sha(root, plan, project, items),
            "total_usd": float(sum((_money(item["estimate_exact"], "смета") for item in items
                                    if item["estimate_exact"] is not None and item["status"] == "ready"), Decimal(0))),
            "budget": budget, "project_remaining_usd": budget["left"],
            "problems": gate + [_safe(p) for p in plan["problems"]],
            "local_count": sum(item["execution"] == "local" and item["required"]
                               and item["status"] == "ready" for item in items),
            "unknown_price_count": sum(item["execution"] == "external" and item["required"]
                                       and item["status"] == "ready" and item["estimate_usd"] is None
                                       for item in items),
            "includes_text_and_research": False}


def _grants(grants, episodes: list[str]) -> list[dict]:
    result = []
    for grant in grants:
        if not isinstance(grant, dict):
            raise ProductionError("разрешение должно задавать пару провайдер и модель")
        provider, model = grant.get("provider"), grant.get("model")
        roles = grant.get("roles")
        scope = grant.get("episodes", episodes)
        item_ids = grant.get("item_ids")
        inputs = grant.get("inputs")
        if (not isinstance(provider, str) or not provider or provider in LOCAL
                or not isinstance(model, str) or not model
                or not isinstance(roles, (tuple, list)) or not roles
                or any(not isinstance(role, str) or role not in ROLES for role in roles)
                or not isinstance(scope, (tuple, list)) or not scope or any(ep not in episodes for ep in scope)
                or (item_ids is not None and (not isinstance(item_ids, (tuple, list))
                                             or not item_ids or any(not isinstance(i, str) for i in item_ids)))
                or (inputs is not None and (not isinstance(inputs, (tuple, list))
                                            or any(not isinstance(name, str) or name not in MEDIA | TEXT | {"text"}
                                                   for name in inputs)))):
            raise ProductionError("некорректная пара, роль или область внешнего разрешения")
        if model in _AUTO_GRANT_ROLES and (provider != "wavespeed" or set(roles) - _AUTO_GRANT_ROLES[model]):
            raise ProductionError("автоподбор WaveSpeed не разрешает указанные роли или провайдера")
        result.append({"provider": provider, "model": model, "roles": list(roles),
                       "episodes": list(scope), "item_ids": list(item_ids) if item_ids is not None else None,
                       "inputs": list(inputs) if inputs is not None else None})
    return result


def _match(run: dict, episode: str, unit: dict) -> dict | None:
    return next((grant for grant in run["grants"]
                 if grant["provider"] == unit["provider"] and _approved_model(grant["model"], unit)
                 and _role(unit) in grant["roles"] and episode in grant["episodes"]
                 and (grant["item_ids"] is None or unit["item_id"] in grant["item_ids"])), None)


def _approved_model(approved: str, unit: dict) -> bool:
    if approved not in AUTO_CANDIDATES:
        return approved == unit["model"]
    return (unit["provider"] == "wavespeed" and unit.get("model_auto") == approved
            and _role(unit) in _AUTO_GRANT_ROLES[approved] and unit["model"] in AUTO_CANDIDATES[approved])


def _settings_sha(raw: dict) -> str:
    relevant = takes.PLAN_SETTINGS | {"audience", "duration_sec", "episode_duration_sec", "episodes"}
    settings = {key: raw[key] for key in raw.keys() & relevant}
    encoded = json.dumps(settings, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _settings(root: Path) -> str:
    return _settings_sha(load_project(root / "project.json").raw)


def _file_versions(root: Path, episode: str) -> dict:
    return {key: hashlib.sha256(value).hexdigest() if value is not None else None
            for key, value in takes.capture_plan_files(root, episode).items()}


def _approved_artifacts(root: Path, episode: str) -> dict:
    series = takes._episode_dir(root, episode)
    cast = set(episode_cast(root, episode))
    candidates = [series / "script.md", series / "fact-check.md", root / "bible/style-guide.md",
                  *(path for path in (root / "bible/characters").glob("*.md") if path.stem in cast)]
    return {path.relative_to(root).as_posix(): takes._sha(path)
            for path in candidates if inside(root, path) and path.is_file()
            and artifact_state(root, path) == "approved"}


def _text_files(root: Path, episodes: list[str]) -> dict:
    paths = set(project_artifacts(root)) | {root / "bible/craft-notes.md", root / "research.md"}
    for episode in episodes:
        series = takes._episode_dir(root, episode)
        paths.update(series / filename for filename in takes.PLAN_FILES)
        paths.update(root / "bible/characters" / f"{name}.md" for name in episode_cast(root, episode))
    return {path.relative_to(root).as_posix(): takes._sha(path) if path.is_file() else None
            for path in sorted(paths) if inside(root, path) and not (
                path.relative_to(root).parts[0] == "episodes" and path.relative_to(root).parts[1] not in episodes)}


def _check_text_files(root: Path, run: dict, episode: str | None = None) -> None:
    pinned = run.get("text_files")
    if pinned is None:  # Закрываемые исторические прогоны не меняют тексты.
        return
    episodes = [episode] if episode is not None else run["episodes"]
    current = _text_files(root, episodes)
    cast_paths = {f"bible/characters/{name}.md" for scope in episodes for name in episode_cast(root, scope)}
    for rel in pinned.keys() | current.keys():
        if rel.startswith("episodes/") and rel.split("/")[1] not in episodes:
            continue
        if rel.startswith("bible/characters/") and rel not in cast_paths:
            continue
        if pinned.get(rel) != current.get(rel):
            raise ProductionConflict(f"{rel}: авторские входы изменились. Подтвердите новый прогон")


def check_text_stage(root: Path, run_id: str, stage: str, episode: str | None = None) -> None:
    root = Path(root).resolve()
    run = _run(Manifest(root / "manifest.json"), run_id)
    _check_text_stage(root, run, stage, episode)


def _check_text_stage(root: Path, run: dict, stage: str, episode: str | None) -> None:
    if (run["status"] != "active" or run["mode"] != "full" or "text_files" not in run
            or episode is not None and episode not in run["episodes"]):
        raise ProductionConflict("текстовая стадия вне действующего полного прогона")
    if run["settings"] != _settings(root):
        raise ProductionConflict("согласованные настройки проекта изменились")
    _check_text_files(root, run, episode)
    if episode and stage in {"script", "factcheck"} and run["bindings"][episode]["files"].get("shots.json"):
        raise ProductionConflict(f"{episode}: проверьте сценарий и факты для существующей раскадровки "
                                 "и подтвердите согласованный план заново")


def stage_text_files(live: Manifest, run_id: str, changes: dict[Path, bytes], *, episode: str | None = None,
                     stage: str, decision: bool = False) -> None:
    """Публикует известные выходы стадии и их авторство в той же транзакции."""
    from factory.text.stages import STAGES, _allowed, _resolve

    root = live.path.parent.resolve()
    run = _run(live, run_id)
    _check_text_stage(root, run, stage, episode)
    tracked = run["text_files"]
    allowed = _resolve(STAGES[stage].outputs, episode) if stage in STAGES else []
    if stage == "factcheck" and episode:
        allowed.append(f"episodes/{episode}/script.md")
    recorded = {}
    for target, payload in changes.items():
        path = Path(target).absolute()
        if not inside(root, path) or path != path.resolve():
            raise ProductionError("выход текстовой стадии должен находиться внутри проекта")
        rel = path.relative_to(root).as_posix()
        digest = hashlib.sha256(payload).hexdigest()
        if decision:
            if rel not in tracked or not rel.endswith(".md"):
                raise ProductionError("текст не входит в согласованный прогон")
            if rel.startswith("episodes/") and rel.split("/")[1] != episode:
                raise ProductionError("текст не входит в текущую серию")
            if rel == f"episodes/{episode}/script.md" and run["bindings"][episode]["files"]["shots.json"]:
                from factory.artifact import load_artifact, split_frontmatter
                from factory.preprod import dependencies
                from factory.text.factcheck import _script_context_sha

                if not run["bypass_permission"]:
                    raise ProductionConflict(f"{rel}: готовая раскадровка требует ручной приёмки сценария")
                binding = run["bindings"][episode]
                _verify_bound_artifacts(root, episode, binding)
                current = load_artifact(path)
                meta, body = split_frontmatter(payload.decode("utf-8").replace("\r\n", "\n"), path)
                proposed = replace(current, meta=meta, body=body)
                if (not body or body != current.body
                        or _script_context_sha(proposed) != _script_context_sha(current)):
                    raise ProductionConflict(f"{rel}: текст или авторские поля сценария изменились")
                deps = [{"path": dep.relative_to(root).as_posix(), "sha": load_artifact(dep).sha}
                        for dep in dependencies(root, current)]
                expected = {"status": "approved", "content_sha": current.sha, "approved_by": "auto",
                            "approved_run_id": run_id, "approved_mode": run["mode"],
                            "depends_on": deps or current.meta.get("depends_on")}
                if any(meta.get(key) != value for key, value in expected.items()):
                    raise ProductionConflict(f"{rel}: версия решения или зависимости приёмки изменились")
                if problem := fact_check_problem(root, episode):
                    raise ProductionError(problem)
                binding["files"]["script.md"] = digest
                if rel in binding["approved"]:
                    binding["approved"][rel] = digest
        elif not _allowed(rel, allowed):
            raise ProductionError(f"{rel}: неожиданный выход стадии {stage}")
        live.stage_file(path, payload, expected_previous_sha=tracked.get(rel))
        recorded[rel] = digest
    tracked.update(recorded)
    run.setdefault("text_events", []).append({"stage": stage, "episode": episode, "files": recorded,
                                              "mode": run["mode"], "actor": "auto", "run_id": run["run_id"],
                                              "reason": "Текст прошёл проверки приёмки" if decision else
                                                        "Подготовлены выходы утверждённой текстовой стадии",
                                              "at": takes._now()})


def _input_templates(root: Path, plan: dict, run: dict) -> dict:
    templates = {}
    for unit in plan["units"]:
        if not unit["required"] or _match(run, plan["episode"], unit) is None:
            continue
        descriptors = _transfers(root, plan, unit)
        fields = set(unit["params"]) & (TEXT | MEDIA)
        templates[unit["item_id"]] = {"fields": sorted(fields),
                                      "assets": [t for t in descriptors if t["kind"] == "project_asset"],
                                      "takes": [t for t in descriptors if t["kind"] == "take"],
                                      "text": [t for t in descriptors if t["kind"] == "text"],
                                      "future_media": _future_media(unit, descriptors)}
    return templates


def _future_media(unit: dict, transfers: list[dict]) -> dict:
    supplied = {(entry["field"], entry["item_id"]) for entry in transfers if entry["kind"] == "take"}
    return {field: missing for field, inputs in unit.get("media_dependencies", {}).items()
            if (missing := [item for item in inputs if (field, item) not in supplied])}


def _selected_inputs(plan: dict) -> dict:
    return {unit["item_id"]: {key: unit["selected"].get(key) for key in ("take_id", "sha256", "selection_revision")}
            for unit in plan["units"] if unit["required"] and unit.get("selected")}


def _input_ids(plan: dict, item_id: str) -> set[str]:
    units = {unit["item_id"]: unit for unit in plan["units"]}
    found = {item_id}
    pending = [item_id]
    while pending:
        for item in units.get(pending.pop(), {}).get("deps", []):
            if item not in found:
                found.add(item)
                pending.append(item)
    return found


def _check_selection(run: dict, episode: str, plan: dict, item_id: str | None = None) -> None:
    pinned = run["bindings"][episode].get("selected", {})
    if item_id is not None:
        pinned = {item: pinned[item] for item in pinned.keys() & _input_ids(plan, item_id)}
    selected = _selected_inputs(plan)
    approved_here = {unit["item_id"] for unit in plan["units"] if unit.get("selected") and
                     (unit["selected"].get("reviews") or [{}])[-1].get("run_id") == run["run_id"]}
    if any(selected.get(item) != version and item not in approved_here for item, version in pinned.items()):
        raise ProductionConflict("изменился согласованный дубль. Обновите план и начните новый прогон")


def start_run(project_dir: Path, episodes, *, grants=(), limit_usd=None,
              mode: str = "checkpoints", bypass_permission: bool | None = None,
              expected_plans: dict | None = None, expected_inputs: dict | None = None,
              stage: str | None = None, item_id: str | None = None) -> dict:
    """Фиксирует согласованный объём работ. Одна запись разрешения на один прогон."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    if not takes.is_versioned(manifest):
        raise ProductionError("этот запуск требует манифеста версии 2")
    if mode not in {"checkpoints", "full"}:
        raise ProductionError(f"неизвестный режим запуска: {mode}")
    if bypass_permission is not None and (type(bypass_permission) is not bool
                                          or (bypass_permission and mode != "full")):
        raise ProductionError("byPass permission доступен только при старте full")
    if stage is not None and (not isinstance(stage, str) or stage not in PAID_STAGES):
        raise ProductionError("укажите производственную стадию")
    if (item_id is not None and (not isinstance(item_id, str) or not item_id or stage == "render")
            or mode == "full" and (stage or item_id)):
        raise ProductionError("выбор конкретной работы доступен только при запуске отдельного шага")
    episodes = [episodes] if isinstance(episodes, str) else list(episodes)
    if not episodes or any(not isinstance(ep, str) or not is_safe_name(ep) or ":" in ep for ep in episodes):
        raise ProductionError("для прогона нужны допустимые ID серий")
    episodes = list(dict.fromkeys(episodes))
    grants = _grants(grants, episodes)
    if grants and limit_usd is None:
        raise ProductionError("для внешнего исполнителя укажите лимит прогона в USD")
    limit = _money(0 if limit_usd is None else limit_usd, "лимит прогона")
    run_id = uuid4().hex
    with takes._edit(manifest) as live:
        project = load_project(root / "project.json")
        if mode == "full" and project.raw.get("autonomy") != "full":
            raise ProductionError("в настройках проекта не включён режим full")
        if mode == "full" and any(previous["status"] == "active" and previous["mode"] == "full"
                                   for previous in live.data.get("runs", {}).values()):
            raise ProductionConflict("у проекта уже есть действующий полный прогон")
        if bypass_permission and not project.bypass_permission:
            raise ProductionError("в настройках проекта выключен byPass permission")
        if bypass_permission is None:
            bypass_permission = mode == "full" and project.bypass_permission
        run = {"run_id": run_id, "episodes": episodes, "grants": grants,
               "limit_usd": float(limit), "limit_usd_exact": str(limit), "mode": mode,
               "bypass_permission": bypass_permission,
               "status": "active", "started_at": takes._now(), "plan_shas": {},
               "stage": stage, "item_id": item_id, "current_stage": None, "current_episode": None,
               "bindings": {}, "settings": _settings_sha(project.raw)}
        if mode == "full":
            run["text_files"] = _text_files(root, episodes)
        for episode in episodes:
            plan = build_plan(root, episode, manifest=live)
            if not plan["plan_sha"]:
                raise ProductionError("; ".join(_safe(p) for p in plan["problems"]) or "нет версии плана")
            if expected_plans is not None and expected_plans.get(episode) != plan["plan_sha"]:
                raise ProductionConflict(f"{episode}: смета или план изменились")
            overview = _preview(root, plan, project, live) if grants or expected_inputs is not None else None
            if expected_inputs is not None:
                if expected_inputs.get(episode) != overview["approval_sha"]:
                    raise ProductionConflict(f"{episode}: изменились смета, входы или выбранные дубли")
            if item_id is not None:
                _check_unit_scope(run, _plan_unit(plan, item_id, ready=False))
            run["plan_shas"][episode] = plan["plan_sha"]
            run["bindings"][episode] = {"files": _file_versions(root, episode),
                                         "templates": _input_templates(root, plan, run),
                                         "approved": _approved_artifacts(root, episode),
                                         "selected": _selected_inputs(plan),
                                         "reshoots": {unit["item_id"]: reshoot for unit in plan["units"]
                                                      if (reshoot := takes.reshoot_requested(live, unit["item_id"]))},
                                         "quotes": {item["item_id"]: item for item in (overview or {}).get("items", [])
                                                    if item["execution"] == "external" and item["required"]}}
        if mode == "full" and (reason := full_run_fact_check_problem(root, episodes)):
            raise ProductionError(reason)
        live.data.setdefault("runs", {})[run_id] = run
    return _run_view(manifest, run)


def _run(manifest: Manifest, run_id: str) -> dict:
    run = manifest.data.get("runs", {}).get(run_id)
    if not run:
        raise ProductionError("неизвестный прогон")
    return run


def _run_budget(manifest: Manifest, run: dict) -> dict:
    attempts = [a for a in _attempts(manifest) if a.get("run_id") == run["run_id"]]
    return {"limit": _money(run.get("limit_usd_exact", run["limit_usd"]), "лимит прогона"),
            "spent": sum((_money(a.get("confirmed_usd", a["credits_spent"]), "расход") for a in attempts), Decimal(0)),
            "reserved": sum((_held(a) for a in attempts if a.get("funds_status") == "reserved"),
                            _queued_cost(run)),
            "estimated": sum((_held(a) for a in attempts if a.get("funds_status") == "estimated"), Decimal(0))}


def _attempt_stage(unit: dict) -> str | None:
    try:
        return unit_stage(unit)
    except KeyError:
        return None


def _publication_time(unit: dict, attempt: dict) -> str | None:
    if attempt.get("status") != "published":
        return None
    take = unit.get("takes", {}).get(attempt.get("take_id"), {})
    return take.get("created_at")


def _run_view(manifest: Manifest, run: dict) -> dict:
    result = {key: deepcopy(value) for key, value in run.items()
              if key not in {"settings", "bindings", "batches", "limit_usd_exact", "text_files"}}
    for field in ("current_stage", "current_episode"):
        result[field] = run.get(field) if run["status"] == "active" else None
    result["budget"] = _public_budget(_run_budget(manifest, run))
    attempt_fields = ("attempt_id", "item_id", "episode", "provider", "model", "status", "estimate",
                      "credits_spent", "funds_status", "external_id", "provider_status", "phase", "progress",
                      "take_id", "retry_authorized_at", "started_at", "updated_at")
    result["reservations"] = []
    for unit in manifest.data.get("units", {}).values():
        for attempt in unit.get("attempts", {}).values():
            if attempt.get("run_id") != run["run_id"]:
                continue
            reservation = {key: attempt.get(key) for key in attempt_fields}
            reservation.update(stage=_attempt_stage(unit), finished_at=_publication_time(unit, attempt))
            result["reservations"].append(reservation)
    return result


def _add_history_seconds(manifest: Manifest, run: dict) -> None:
    units = manifest.data.get("units", {})

    def match(attempt, stage):
        constraints = attempt.get("media_constraints") or {}
        size = constraints.get("width"), constraints.get("height")
        return attempt.get("episode"), attempt.get("provider"), attempt.get("model"), stage, size

    active = {}
    for attempt in run["reservations"]:
        if attempt["status"] not in {"running", "queued", "submitted"}:
            continue
        unit = units.get(attempt["item_id"], {})
        stored = unit.get("attempts", {}).get(attempt["attempt_id"], {})
        group = match(stored, attempt["stage"])
        if all(group):
            active.setdefault(group, []).append(attempt)
    if not active:
        return

    samples = {}
    for unit in units.values():
        stage = _attempt_stage(unit)
        for attempt in unit.get("attempts", {}).values():
            group = match(attempt, stage)
            source_run = attempt.get("run_id")
            if group not in active or not source_run or source_run == run["run_id"]:
                continue
            published = _publication_time(unit, attempt)
            if not published:
                continue
            try:
                finished = datetime.fromisoformat(published)
                started = datetime.fromisoformat(attempt.get("started_at"))
                seconds = (finished - started).total_seconds()
            except (TypeError, ValueError):
                continue
            if finished.tzinfo is not None and seconds > 0:
                samples.setdefault(group, []).append((finished, seconds))

    for group, timings in samples.items():
        timings.sort(key=lambda timing: timing[0], reverse=True)
        history = fmean(seconds for _, seconds in timings[:10])
        for attempt in active[group]:
            attempt["history_seconds"] = history


def get_run(project_dir: Path, run_id: str) -> dict:
    manifest = Manifest(Path(project_dir) / "manifest.json")
    result = _run_view(manifest, _run(manifest, run_id))
    for attempt in result["reservations"]:
        if attempt["provider"] not in LOCAL or attempt["status"] not in takes.ACTIVE:
            continue
        try:
            adapter = get_provider(attempt["provider"], KNOWLEDGE_DIR)
            snapshot = getattr(adapter, "job_status_snapshot", None)
            state = snapshot(attempt["external_id"] or attempt["attempt_id"]) if callable(snapshot) else None
        except (ProviderError, OSError, ValueError):
            state = None
        if isinstance(state, dict):
            attempt["provider_status"] = state.get("status") or attempt["provider_status"]
            if (attempt["status"] not in {"cancel_requested", "unknown", "copy_failed"}
                    and attempt["provider_status"] in QUEUE_STATES | RUNNING_STATES):
                attempt["status"] = "queued" if attempt["provider_status"] in QUEUE_STATES else "running"
            if isinstance(state.get("phase"), str):
                attempt["phase"] = _safe(state["phase"])
            progress = state.get("progress")
            if type(progress) in {int, float} and 0 <= progress <= 100:
                attempt["progress"] = progress
    _add_history_seconds(manifest, result)
    return result


def claim_checkpoint(root: Path, run_id: str, episode: str, stage: str | None, item_id: str | None) -> dict:
    manifest = Manifest(root / "manifest.json")
    with manifest.edit() as live:
        run = _run(live, run_id)
        plan = build_plan(root, episode, manifest=live)
        _check_run(root, run, episode, plan)
        if (stage is not None and run.get("stage") not in (None, stage)
                or item_id is not None and run.get("item_id") not in (None, item_id)):
            raise ProductionConflict("указанная работа вне согласованных границ прогона")
        item_id = run.get("item_id") or item_id
        stage = run.get("stage") or stage
        if item_id is not None:
            unit = _plan_unit(plan, item_id, ready=False)
            derived_stage = unit_stage(unit)
            if stage not in (None, derived_stage):
                raise ProductionConflict("единица не входит в согласованную стадию")
            stage = derived_stage
        if stage is None:
            ready = next((unit for unit in plan["units"] if unit["required"] and unit["status"] == "ready"), None)
            if ready:
                stage = unit_stage(ready)
            elif plan["assembly"]["status"] == "ready":
                stage = "render"
        run["stage"], run["item_id"] = stage, item_id
        run.update(current_stage=stage, current_episode=episode if stage else None)
    return _run_view(manifest, run)


def set_run_stage(root: Path, run_id: str, stage: str, episode: str | None) -> None:
    """Записать шаг резолвера до запуска работы, пока действует согласие."""
    with Manifest(root / "manifest.json").edit() as live:
        run = _run(live, run_id)
        if run["status"] != "active" or (episode is not None and episode not in run["episodes"]):
            raise ProductionConflict("Прогон остановлен или серия вне разрешённого объёма")
        run.update(current_stage=stage, current_episode=episode)


def _verify_bound_artifacts(root: Path, episode: str, binding: dict) -> tuple[dict, dict]:
    files = _file_versions(root, episode)
    approved = _approved_artifacts(root, episode)
    sealed = {name for name in ("shots.json", "audio.json") if binding["files"][name] is not None}
    if "shots.json" in sealed:
        sealed.update(("script.md", "fact-check.md"))
    if any(files[name] != binding["files"][name] for name in sealed):
        raise ProductionConflict(f"{episode}: уже согласованный план изменился")
    if any(approved.get(name) != sha for name, sha in binding["approved"].items()):
        raise ProductionConflict(f"{episode}: изменился утверждённый текст или карточка")
    for template in binding["templates"].values():
        for asset in template["assets"]:
            if takes._sha(_relative_asset(root, asset["file"])) != asset["sha256"]:
                raise ProductionConflict(f"{episode}: изменился согласованный файл")
    return files, approved


def bind_plan(project_dir: Path, episode: str, run_id: str, *, apply_voice_assignments: bool = False) -> dict:
    """В full дополняет версию новыми артефактами в заранее согласованных границах."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    with manifest.edit() as live:
        run = _run(live, run_id)
        if run["status"] != "active" or episode not in run["episodes"]:
            raise ProductionConflict("прогон остановлен или серия вне разрешённого объёма")
        _check_text_files(root, run, episode)
        if run["settings"] != _settings(root):
            raise ProductionConflict("согласованные настройки проекта изменились")
        binding = run["bindings"][episode]
        files, approved = _verify_bound_artifacts(root, episode, binding)
        project = takes.load_episode_project(root, episode, live)
        for_plan = replace(project, raw={**project.raw, "autonomy": run["mode"],
                                         "bypass_permission": run["bypass_permission"]})
        plan = build_plan(root, episode, project_override=for_plan)
        additions = {name for name, digest in files.items() if digest and binding["files"][name] is None}
        additions.update(set(approved) - binding["approved"].keys())
        profiles = dict(project.raw.get("voice_profiles") or {})
        assigned = {}
        if apply_voice_assignments and run["mode"] == "full" and run["bypass_permission"]:
            for assignment in plan["voice_assignments"]:
                speaker = assignment["speaker_id"]
                if speaker not in profiles:
                    assigned[speaker] = assignment["profile"]
        if not additions and not assigned:
            _check_run(root, run, episode, plan)
            return _run_view(live, run)
        if run["mode"] != "full":
            raise ProductionConflict("текущий прогон допускает только заранее согласованный план")
        if assigned:
            brief_path = root / "project.json"
            previous = takes._sha(brief_path)
            current = load_project(brief_path)
            raw = deepcopy(current.raw)
            stored = raw.setdefault("voice_profiles", {})
            if not isinstance(stored, dict) or set(stored) & set(assigned):
                raise ProductionConflict("голос уже назначен, требуется сверка")
            # Уже открытые соседние серии не меняют версии от этого действия
            # без проверки их собственных подписанных планов.
            for other in run["episodes"]:
                if other != episode:
                    _check_run(root, run, other, build_plan(root, other))
            stored.update(assigned)
            live.stage_file(brief_path, takes._json_bytes(raw), expected_previous_sha=previous)
            run["settings"] = _settings_sha(raw)
            for_plan = replace(for_plan, raw={**for_plan.raw, "voice_profiles": {**profiles, **assigned}})
            plan = build_plan(root, episode, project_override=for_plan)
            for other in run["episodes"]:
                if other != episode:
                    existing = takes.load_episode_project(root, other, live)
                    updated = replace(existing, raw={**existing.raw, "voice_profiles": stored})
                    run["plan_shas"][other] = build_plan(root, other, project_override=updated)["plan_sha"]
        templates = _input_templates(root, plan, run)
        previous = binding["templates"]
        for item, template in templates.items():
            if item in previous:
                template.update(previous[item])
            else:
                # Для новых работ применяются только явно выбранные категории.
                template["fields"] = []
                template["assets"] = []
                template["takes"] = []
                new_unit = next(unit for unit in plan["units"] if unit["item_id"] == item)
                template["future_media"] = new_unit.get("media_dependencies", {})
        binding.update(files=files, approved=approved, templates=templates)
        if not plan["plan_sha"]:
            raise ProductionConflict(f"{episode}: отсутствует версия нового плана")
        run["plan_shas"][episode] = plan["plan_sha"]
    return _run_view(manifest, run)


def _check_run(root: Path, run: dict, episode: str, plan: dict) -> None:
    if run["status"] != "active" or episode not in run["episodes"]:
        raise ProductionConflict("прогон остановлен или серия вне разрешённого объёма")
    _check_text_files(root, run, episode)
    approved = _approved_artifacts(root, episode)
    if (run["plan_shas"][episode] != plan["plan_sha"]
            or run["bindings"][episode]["files"] != _file_versions(root, episode)
            or run["settings"] != _settings(root)
            or any(approved.get(name) != sha
                   for name, sha in run["bindings"][episode]["approved"].items())):
        raise ProductionConflict(f"{episode}: версия плана изменилась, согласуйте новый прогон")


def _check_unit_scope(run: dict, unit: dict) -> None:
    if (run.get("item_id") not in (None, unit["item_id"])
            or run.get("stage") not in (None, unit_stage(unit))):
        raise ProductionConflict(f"{unit['item_id']}: работа вне согласованных границ прогона")


def _check_acceptance(root: Path, run: dict, attempt: dict, plan: dict) -> None:
    episode, item_id = attempt["episode"], attempt["item_id"]
    _check_run(root, run, episode, plan)
    _check_selection(run, episode, plan, item_id)
    if "selection_at_dispatch" in attempt:
        selected = _selected_inputs(plan)
        received = {item: selected[item] for item in selected.keys() & _input_ids(plan, item_id)}
        if attempt["selection_at_dispatch"] != received:
            raise ProductionConflict(f"{item_id}: решение автора изменило выбор во время выполнения")


def _check_import_selection(live: Manifest, attempt: dict, plan: dict) -> None:
    """У импорта нет отправки, поэтому выбранные входы берём из версии при загрузке."""
    episode, item_id = attempt["episode"], attempt["item_id"]
    versions = live.data.get("plan_versions", {}).get(episode, {})
    version = versions.get(attempt.get("plan_version_id"), {})
    item_ids = _input_ids(plan, item_id)
    original = {row["item_id"]: row["take_id"] for row in version.get("units", ())
                if row["item_id"] in item_ids}
    current = {row["item_id"]: (row["selected"] or {}).get("take_id") for row in plan["units"]
               if row["item_id"] in item_ids}
    if not version or version["plan_sha"] != attempt["plan_sha"] or original != current:
        raise ProductionConflict(f"{item_id}: изменился выбор входов после загрузки файла")


def accept_pending(project_dir: Path, episode: str, run_id: str) -> tuple[list[str], dict[str, str]]:
    """Принимает актуальные опубликованные дубли разрешённого полного прогона."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    accepted, problems = [], {}
    run = _run(manifest, run_id)
    if (run["status"] != "active" or run["mode"] != "full" or not run["bypass_permission"]
            or episode not in run["episodes"]):
        raise ProductionConflict("серия вне действующего полного прогона с автоматической приёмкой")
    script = takes._episode_dir(root, episode) / "script.md"
    if artifact_state(root, script) != "approved" or fact_check_problem(root, episode):
        return accepted, problems
    if not any(take["status"] == "generated" for unit in manifest.data.get("units", {}).values()
               for take in unit["takes"].values()):
        return accepted, problems
    plan = build_plan(root, episode, manifest=manifest)
    _check_run(root, run, episode, plan)
    reshoots = run["bindings"][episode].get("reshoots", {})
    pending = [unit["item_id"] for unit in plan["units"] if unit["required"] and unit["status"] == "review"
               and (not unit["current"] or unit["item_id"] in reshoots)]
    # Разделяем запись на короткие транзакции, чтобы не задерживать отмену и ручную приёмку.
    for offset in range(0, len(pending), 8):
        with manifest.edit() as live:
            run = _run(live, run_id)
            plan = build_plan(root, episode, manifest=live)
            _check_run(root, run, episode, plan)
            planned_units = {unit["item_id"]: unit for unit in plan["units"]}
            changed = set()
            for item_id in pending[offset:offset + 8]:
                planned = planned_units.get(item_id)
                if not planned or planned["status"] != "review" or changed & _input_ids(plan, item_id):
                    continue  # Следующий снимок учтёт только что принятые входы.
                if blockers := _execution_gate(root, episode, planned):
                    problems[item_id] = ". ".join(blockers)
                    continue
                unit = takes._unit(live, item_id)
                for take_id in reversed(planned["candidate_ids"]):
                    try:
                        takes._apply_decision(
                            live, item_id, take_id, "accept", input_sha=planned["input_sha"], actor="auto",
                            reason=f"Проверки пройдены в прогоне {run_id}", episode=episode,
                            selection_revision=takes._selection_revision(unit, episode),
                            run_id=run_id, plan_sha=plan["plan_sha"], auto_plan=plan)
                    except (takes.TakeError, ProductionError) as exc:
                        problems.setdefault(item_id, _safe(exc))
                    else:
                        accepted.append(item_id)
                        changed.add(item_id)
                        problems.pop(item_id, None)
                        break
    return accepted, problems


def _check_grant(run: dict, episode: str, unit: dict, transfers: list[dict], *, future: dict | None = None) -> None:
    grant = _match(run, episode, unit)
    if grant is None:
        raise ProductionError(f"{unit['item_id']}: нет разрешения на внешнего исполнителя для этой роли")
    item = run["bindings"][episode]["templates"].get(unit["item_id"], {})
    fields = item.get("fields", []) if grant["inputs"] is None else grant["inputs"]
    pinned = {entry["field"] for entry in item.get("takes", [])}
    authorised_future = item.get("future_media")
    for transfer in transfers:
        field = transfer["field"]
        if field not in fields and not (transfer["kind"] == "text" and "text" in fields):
            raise ProductionError(f"{unit['item_id']}: передача входа {field} не согласована")
        if transfer["kind"] == "project_asset" and transfer not in item.get("assets", []):
            raise ProductionConflict(f"{unit['item_id']}: изменился заранее согласованный файл {field}")
        if transfer["kind"] == "text" and "text" in item and transfer not in item["text"]:
            raise ProductionConflict(f"{unit['item_id']}: изменился заранее согласованный текст {field}")
        if transfer["kind"] == "take" and transfer not in item.get("takes", []):
            allowed = (field not in pinned if authorised_future is None else
                       transfer["item_id"] in authorised_future.get(field, []))
            if not allowed:
                raise ProductionConflict(f"{unit['item_id']}: изменился заранее согласованный дубль {field}")
    if future and any(field not in fields or (authorised_future is not None and
                                             not set(inputs).issubset(authorised_future.get(field, [])))
                      for field, inputs in future.items()):
        raise ProductionError(f"{unit['item_id']}: передача будущего входа не согласована")


def _plan_unit(plan: dict, item_id: str, *, ready: bool) -> dict:
    unit = next((unit for unit in plan["units"] if unit["item_id"] == item_id), None)
    if unit is None or not unit.get("required") or not unit.get("input_sha"):
        reasons = "; ".join(_safe(p) for p in (unit or plan).get("problems", []))
        raise ProductionError(f"{item_id}: работа не входит в готовую часть плана" +
                              (f" ({reasons})" if reasons else ""))
    if ready and unit["status"] != "ready":
        raise ProductionConflict(f"{item_id}: операция в состоянии {unit['status']}")
    return unit


def _dependent_branch(plan: dict, item_id: str) -> list[dict]:
    units = {unit["item_id"]: unit for unit in plan["units"] if unit["required"]}
    successors: dict[str, list[str]] = {}
    for key, unit in units.items():
        for dependency in unit["deps"]:
            successors.setdefault(dependency, []).append(key)
    downstream = {item_id}
    pending = [item_id]
    while pending:
        for successor in successors.get(pending.pop(), []):
            if successor not in downstream:
                downstream.add(successor)
                pending.append(successor)
    branch = set(downstream)
    pending = list(downstream)
    while pending:
        for dependency in units[pending.pop()]["deps"]:
            if dependency in units and dependency not in branch and not units[dependency]["current"]:
                branch.add(dependency)
                pending.append(dependency)
    return [unit for key, unit in units.items() if key != item_id and key in branch and not unit["current"]]


def _preflight_branch(root: Path, plan: dict, run: dict, item_id: str) -> dict[str, Decimal]:
    if not plan["shots_plan_exists"] or not plan["audio_plan_exists"]:
        raise ProductionError("Для внешней работы подтвердите планы съёмки и звука до заказа")
    problems = []
    branch_costs = {}
    for unit in _dependent_branch(plan, item_id):
        key = unit["item_id"]
        if unit["status"] == "review":
            continue  # Файл уже получен, следующий вход ждёт решения по кандидату.
        try:
            known = unit.get("generation_problems", []) + (unit["problems"] if unit["status"] == "blocked" else [])
            if known:
                raise ProductionError("; ".join(dict.fromkeys(known)))
            if unit["status"] == "unknown":
                raise ProductionError("уточните исход обязательной попытки")
            if unit["status"] in {"running", "queued", "cancel_requested"}:
                continue  # Стоимость уже зарезервирована, новая отправка не нужна.
            if not unit["provider"] or not unit["model"]:
                raise ProductionError("выберите обязательного исполнителя и модель")
            adapter = get_provider(unit["provider"], KNOWLEDGE_DIR)
            transfers = _transfers(root, plan, unit)
            future = _future_media(unit, transfers)
            if unit["provider"] in LOCAL:
                probe = getattr(adapter, "preflight_unit", None)
                if callable(probe):
                    issues = probe(unit, future)
                else:
                    prepare = getattr(adapter, "prepare", None)
                    if not callable(prepare):
                        raise ProductionError("у местного адаптера нет подготовки запроса")
                    issues = prepare(unit, "preflight").get("problems")
                if issues:
                    raise ProductionError("; ".join(issues))
            else:
                if run["mode"] == "full":
                    _check_grant(run, plan["episode"], unit, transfers, future=future)
                params = _external_params(unit["params"])
                card = _provider_card(adapter, unit, params, future=future)
                if unit["provider"] == "wavespeed":
                    params = with_pending_media(params, future)
                branch_costs[key] = _check_external_request(adapter, unit, params, card)
        except (ManifestError, ProviderError, ModelError, OSError, ValueError, TypeError) as exc:
            problems.append(f"{key}: {_safe(exc)}")
    if problems:
        raise ProductionError("; ".join(problems))
    return branch_costs if run["mode"] == "full" else {}


def _provider_card(adapter, unit: dict, params: dict, *, future: dict | None = None) -> dict:
    if not isinstance(adapter, BaseHTTPProvider):
        return {}
    card = adapter._card(unit["model"])
    configured = adapter._pv(card)
    adapter._concrete_id(card, params.get("tier"))
    future = future or {}
    role, provider = _role(unit), unit["provider"]
    if role in {"portrait", "image"}:
        problems = validate_image_model(card, provider, bool(params.get("refs") or future.get("refs")))
        if (params.get("refs") or future.get("refs")) and configured.get("supports_refs") is False:
            problems.append("исполнитель не принимает референсы в этом режиме")
    elif role == "video":
        problems = validate_video_model(card, params["duration"], provider,
                                        bool(params.get("end_frame") or future.get("end_frame")))
        if params.get("audio") or future.get("audio"):
            problems.append("этот внешний адаптер не передаёт аудиовход видеомодели")
        if provider == "wavespeed" and (params.get("refs") or future.get("refs")):
            if configured.get("supports_refs", card.get("supports_refs")) is not True:
                problems.append("эта модель WaveSpeed не принимает дополнительные референсы видео")
            elif params.get("end_frame") or future.get("end_frame"):
                problems.append("WaveSpeed не совмещает дополнительные референсы с конечным кадром")
    else:
        problems = validate_audio_model(card, provider, audio_kind=role)
        if provider == "wavespeed":
            fields = configured.get("fields") or {}
            for name in (TEXT | MEDIA | {"ambience", "voice"}) & (params.keys() | future.keys()):
                if (params.get(name) or name in future or name == "ambience") and not fields.get(name):
                    problems.append(f"адаптер не подтверждает передачу обязательного поля {name}")
    if params.get("duration") is not None:
        duration = duration_problem(card, provider, float(params["duration"]))
        if duration:
            problems.append(duration)
    if problems:
        raise ProductionError("; ".join(map(_safe, problems)))
    return card


def _contract_sha(card: dict) -> str:
    return hashlib.sha256(json.dumps(card, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False, default=str).encode()).hexdigest()


def _external_params(params: dict) -> dict:
    return {name: params[name] for name in sorted(EXTERNAL_PARAMS & params.keys()) if params[name] is not None}


def _check_external_request(adapter, unit: dict, params: dict, card: dict) -> Decimal:
    for name in params.keys() - MEDIA:
        value = params[name]
        if name in TEXT and not isinstance(value, str):
            raise ProductionError(f"поле {name} должно быть текстом")
        if isinstance(value, str) and _redact(value) != value:
            raise ProductionError(f"поле {name} содержит локальные настройки или путь машины")
        if not isinstance(value, (str, bool, int, float)):
            raise ProductionError(f"неподдерживаемое значение поля {name}")
    preflight = getattr(adapter, "preflight_problems", None)
    if not callable(preflight):
        raise ProductionError("исполнитель не поддерживает проверку запроса медиа")
    problems = preflight(unit["model"], deepcopy(params))
    if problems:
        raise ProductionError("; ".join(map(_safe, problems)))
    return _external_price(adapter, unit, deepcopy(params), card)


def _clip_audio(source: Path, delay: float, folder: Path) -> Path:
    derived = folder / "aligned-voice.wav"
    run_ffmpeg(["-nostdin", "-protocol_whitelist", "file", "-format_whitelist", "wav",
                "-i", str(source), "-af", f"adelay={round(delay * 1000)}:all=1",
                "-c:a", "pcm_s16le", str(derived)])
    return derived


def _verified_bytes(path: Path, expected_sha: str | None) -> bytes:
    data = path.read_bytes()
    if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
        raise ProductionConflict("контрольная сумма файла изменилась до отправки")
    return data


def _media_payload(path: Path, folder: Path, expected_sha: str | None, *, multipart: bool) -> str:
    data = _verified_bytes(path, expected_sha)
    if multipart:
        # Этот адаптер формирует multipart сам. В заголовок попадёт только
        # нейтральное имя временной копии, её путь остаётся на машине.
        copy = folder / f"input-{uuid4().hex}{path.suffix.lower()}"
        copy.write_bytes(data)
        return str(copy)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _prepare(root: Path, unit: dict, adapter, attempt_id: str, folder: Path,
             transfers: list[dict]) -> tuple[dict, dict, dict, Decimal, str | None]:
    local = unit["provider"] in LOCAL
    constraints = deepcopy(unit.get("media_constraints") or {})
    params = deepcopy(unit["params"])
    delay, source = params.get("audio_offset"), params.get("audio")
    source_shas = {(entry["field"], entry["file"]): entry["sha256"] for entry in transfers if "file" in entry}
    derived = None
    if source and delay and not getattr(adapter, "supports_audio_offset", False):
        path = _relative_asset(root, source)
        expected = source_shas.get(("audio", path.relative_to(root).as_posix()))
        if expected is None:
            raise ProductionError("передача WAV не предусмотрена планом")
        frozen = folder / "voice-source.wav"
        frozen.write_bytes(_verified_bytes(path, expected))
        derived = _clip_audio(frozen, float(delay), folder)
        params.update(audio=str(derived), audio_offset=0)
    if local:
        prepare = getattr(adapter, "prepare", None)
        if prepare is None:
            raise ProductionError("у местного адаптера нет подготовки запроса")
        result = prepare({**unit, "params": params}, attempt_id)
        if result.get("problems"):
            raise ProductionError("; ".join(map(_safe, result["problems"])))
        params = result["params"]
        constraints = {**(result.get("media_constraints") or {}), **constraints}
        return params, params, constraints, Decimal(0), None

    params = _external_params(params)
    card = _provider_card(adapter, unit, params)
    multipart = (card.get("providers", {}).get(unit["provider"], {}).get("api") == "v1_multipart")
    wire = dict(params)
    for name in MEDIA & params.keys():
        encoded = []
        for value in (params[name] if name == "refs" else [params[name]]):
            path = _relative_asset(root, value)
            expected = source_shas.get((name, path.relative_to(root).as_posix()))
            if expected is None and path != derived:
                raise ProductionError(f"передача поля {name} не предусмотрена планом")
            encoded.append(_media_payload(path, folder, expected, multipart=multipart))
        wire[name] = encoded if name == "refs" else encoded[0]
    cost = _check_external_request(adapter, unit, wire, card)
    return wire, params, constraints, cost, _contract_sha(card)


def _attempt_folder(root: Path, attempt_id: str) -> Path:
    if not isinstance(attempt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt_id):
        raise ProductionError("некорректный ID попытки")
    return takes._path(root, f"attempt_media/{attempt_id}")


def _batch_lock(root: Path, batch_id: str):
    if not isinstance(batch_id, str) or not re.fullmatch(r"[0-9a-f]{32}", batch_id):
        raise ProductionError("некорректный ID партии")
    path = takes._path(root, f".production-runs/{batch_id}.batch.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    return lock_file(path, timeout=0)


def _recover_batches(live: Manifest) -> None:
    for run in live.data.get("runs", {}).values():
        batches = run.get("batches", {})
        for batch_id in list(batches):
            try:
                with _batch_lock(live.path.parent.resolve(), batch_id):
                    # Отдельная попытка уже хранит собственный резерв и квитанцию.
                    del batches[batch_id]
            except LockBusy:
                continue


def _result_name(kind: str, unit: dict, constraints: dict) -> str:
    if kind in {"frame", "character_ref"}:
        ext = ".png"
    elif kind in {"segment", "lipsync", "foley"}:
        ext = ".mp4"
    else:
        ext = ".wav" if kind == "voice_sample" or unit["params"].get("response_format") == "wav" else ".mp3"
    ext = constraints.get("extension", ext)
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mp3", ".wav"}:
        raise ProductionError("исполнитель указал неподдерживаемый тип результата")
    return "result" + ext


@dataclass
class _Prepared:
    unit: dict
    attempt_id: str
    folder: Path
    adapter: object
    wire: dict
    request: dict
    cost: Decimal
    branch_costs: dict[str, Decimal]


def _prepare_unit(root: Path, plan: dict, unit: dict, run: dict) -> _Prepared:
    _check_unit_scope(run, unit)
    _check_selection(run, plan["episode"], plan, unit["item_id"])
    transfers = _transfers(root, plan, unit)
    problems = _execution_gate(root, plan["episode"], unit)
    if problems:
        raise ProductionError("; ".join(problems))
    branch_costs = {}
    if unit["provider"] not in LOCAL:
        _check_grant(run, plan["episode"], unit, transfers)
        branch_costs = _preflight_branch(root, plan, run, unit["item_id"])
    attempt_id = uuid4().hex
    folder = _attempt_folder(root, attempt_id)
    folder.mkdir(parents=True)
    try:
        adapter = get_provider(unit["provider"], KNOWLEDGE_DIR)
        wire, archived, constraints, cost, contract = _prepare(root, unit, adapter, attempt_id, folder, transfers)
        request = {"episode": plan["episode"], "provider": unit["provider"], "model": unit["model"],
                   "version": unit["version"], "plan_sha": plan["plan_sha"], "role": _role(unit),
                   "params": archived, "inputs": transfers, "estimate": float(cost), "contract_sha": contract,
                   "media_constraints": constraints, "result_name": _result_name(unit["kind"], unit, constraints),
                   "voice_process": unit.get("process"), "lora_omitted": unit.get("lora_omitted", []),
                   "warnings": [_safe(warning) for warning in unit.get("warnings", [])]}
        _check_quote(run, unit, request, cost)
    except (ProviderError, ModelError, FfmpegError, OSError, ValueError, TypeError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(exc, ProductionConflict):
            raise
        raise ProductionError(_safe(exc)) from exc
    return _Prepared(unit, attempt_id, folder, adapter, wire, request, cost, branch_costs)


def _check_quote(run: dict, unit: dict, request: dict, cost: Decimal) -> None:
    quote = run["bindings"][request["episode"]].get("quotes", {}).get(unit["item_id"])
    if quote is None or unit["provider"] in LOCAL:
        return
    amount = quote.get("estimate_exact", quote["estimate_usd"])
    if (quote["contract_sha"] is not None and quote["contract_sha"] != request["contract_sha"]
            or quote["input_sha"] == unit["input_sha"] and quote["status"] == "ready"
            and amount is not None and _money(amount, "смета") != cost):
        raise ProductionConflict(f"{unit['item_id']}: после запуска изменилась цена или карточка модели")


def _spend_limit(root: Path, live: Manifest, run: dict) -> Decimal:
    rem_run = _remaining(_run_budget(live, run))
    rem_project = _remaining(_budget(load_project(root / "project.json"), live))
    return min(rem_run, rem_project) if rem_project is not None else rem_run


def _reserve(live: Manifest, attempt: dict, *, run_id: str, episode: str,
             prepared: _Prepared, batch_id: str | None) -> None:
    root = live.path.parent.resolve()
    run = _run(live, run_id)
    fresh_plan = build_plan(root, episode, manifest=live)
    _check_run(root, run, episode, fresh_plan)
    unit = prepared.unit
    cost = prepared.cost
    _check_unit_scope(run, unit)
    item_id = unit["item_id"]
    _check_selection(run, episode, fresh_plan, item_id)
    reshoot = takes.reshoot_requested(live, item_id)
    approved_reshoot = run["bindings"][episode].get("reshoots", {}).get(item_id)
    if reshoot and reshoot != approved_reshoot:
        raise ProductionConflict(f"{item_id}: пересъёмка требует нового явного старта")
    previous = takes._unit(live, item_id).get("attempts", {}).values()
    if any((authorised := prior.get("retry_authorized_at")) and run["started_at"] <= authorised
           for prior in previous):
        raise ProductionConflict(f"{item_id}: для новой попытки начните отдельный прогон после сверки")
    external = unit["provider"] not in LOCAL
    if external:
        _recover_batches(live)
        _check_grant(run, episode, unit, prepared.request["inputs"])
        _check_quote(run, unit, prepared.request, cost)
        if batch_id:
            row = run.get("batches", {}).get(batch_id, {}).get(unit["item_id"])
            if not row or row["input_sha"] != unit["input_sha"] or _money(row["amount"], "партия") < cost:
                raise ProductionConflict(f"{unit['item_id']}: смета или входы партии изменились")
            del run["batches"][batch_id][unit["item_id"]]
        left = _spend_limit(root, live, run)
        if cost > left:
            raise ProductionError(f"{unit['item_id']}: цена {cost} USD превышает остаток {left} USD")
        if not batch_id and cost + sum(prepared.branch_costs.values(), Decimal(0)) > left:
            raise ProductionError(f"{unit['item_id']}: остатка {left} USD не хватает для обязательной цепочки")
    attempt.update(run_id=run_id, funds_status="reserved" if external else "local", dispatch="reserved",
                   reserved_usd=str(cost), wire_sha=hashlib.sha256(takes._json_bytes(prepared.wire)).hexdigest())
    selected = _selected_inputs(fresh_plan)
    attempt["selection_at_dispatch"] = {key: selected[key] for key in selected.keys() & _input_ids(fresh_plan, item_id)}


def _claim_dispatch(manifest: Manifest, item_id: str, attempt_id: str, prepared: _Prepared) -> None:
    root = manifest.path.parent.resolve()
    with manifest.edit() as live:
        unit_history, attempt = takes._attempt(live, item_id, attempt_id)
        if attempt["status"] != "queued" or attempt.get("dispatch") != "reserved":
            raise ProductionConflict("попытка уже отправлена или отменена")
        episode = attempt["episode"]
        run = _run(live, attempt["run_id"])
        plan = build_plan(root, episode, manifest=live)
        _check_acceptance(root, run, attempt, plan)
        unit = _plan_unit(plan, item_id, ready=False)
        _check_unit_scope(run, unit)
        if unit["input_sha"] != attempt["input_sha"]:
            raise ProductionConflict(f"{item_id}: входы изменились до отправки")
        problems = _execution_gate(root, episode, unit)
        if problems:
            raise ProductionError("; ".join(problems))
        if unit["provider"] not in LOCAL:
            fresh_inputs = _transfers(root, plan, unit)
            _check_grant(run, episode, unit, fresh_inputs)
            if fresh_inputs != prepared.request["inputs"]:
                raise ProductionConflict(f"{item_id}: выбраны другие фактические входы")
            card = _provider_card(prepared.adapter, unit, prepared.wire)
            if (_contract_sha(card) != prepared.request["contract_sha"]
                    or _check_external_request(prepared.adapter, unit, prepared.wire, card) != prepared.cost):
                raise ProductionConflict(f"{item_id}: изменились условия или цена исполнителя")
            if _spend_limit(root, live, run) < 0:
                raise ProductionError("бюджет уменьшился после расчёта")
        attempt.update(dispatch="sending", status="running", updated_at=takes._now())
        takes._mirror(live, item_id, unit_history)


def _view(attempt: dict, take: dict | None = None) -> dict:
    fields = ("attempt_id", "item_id", "episode", "run_id", "provider", "model", "input_sha",
              "status", "external_id", "estimate", "credits_spent", "funds_status", "progress",
              "phase", "provider_status", "retry_authorized_at")
    return {**{key: attempt.get(key) for key in fields}, "take": take,
            "problem": _safe((attempt.get("errors") or [{}])[-1].get("message", "")) or None}


def _release_unsubmitted(manifest: Manifest, item_id: str, attempt_id: str, error: str) -> None:
    with manifest.edit() as live:
        unit, attempt = takes._attempt(live, item_id, attempt_id)
        if attempt.get("dispatch") == "reserved" and attempt["status"] == "queued":
            attempt.update(status="cancelled", funds_status="released", provider_status="not_sent",
                           updated_at=takes._now())
            attempt["errors"].append({"message": error, "at": takes._now()})
            takes._mirror(live, item_id, unit)


def execute_unit(project_dir: Path, episode: str, item_id: str, run_id: str, *, wait: bool = True) -> dict:
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    run = _run(manifest, run_id)
    plan = build_plan(root, episode)
    _check_run(root, run, episode, plan)
    unit = _plan_unit(plan, item_id, ready=True)
    prepared = _prepare_unit(root, plan, unit, run)
    return _execute_prepared(root, manifest, plan, run_id, prepared, wait=wait)


def _execute_prepared(root: Path, manifest: Manifest, plan: dict, run_id: str,
                      prepared: _Prepared, *, wait: bool, batch_id: str | None = None) -> dict:
    unit, attempt_id, adapter = prepared.unit, prepared.attempt_id, prepared.adapter
    episode, item_id = plan["episode"], unit["item_id"]
    saved = False
    try:
        with lock_file(prepared.folder / "dispatch.lock"):
            takes.begin_attempt(manifest, item_id, unit["kind"], unit["input_sha"], prepared.request, attempt_id=attempt_id,
                                reserve=lambda live, record: _reserve(live, record, run_id=run_id, episode=episode,
                                                                       prepared=prepared, batch_id=batch_id))
            saved = True
            attempt = _submit_prepared(manifest, item_id, prepared)
    finally:
        if not saved and attempt_id not in takes._unit(Manifest(manifest.path), item_id).get("attempts", {}):
            shutil.rmtree(prepared.folder, ignore_errors=True)
    if not attempt["external_id"]:
        return _view(attempt)
    if attempt.get("cancel_requested_at"):
        return _collect(root, episode, item_id, attempt_id, adapter=adapter, wait=False)
    if not wait:
        return _view(attempt)
    return _collect(root, episode, item_id, attempt_id, adapter=adapter, wait=True)


def _submit_prepared(manifest: Manifest, item_id: str, prepared: _Prepared) -> dict:
    attempt_id = prepared.attempt_id
    unit, adapter = prepared.unit, prepared.adapter
    try:
        _claim_dispatch(manifest, item_id, attempt_id, prepared)
    except (ManifestError, ProviderError, ModelError, OSError, ValueError, TypeError) as exc:
        _release_unsubmitted(manifest, item_id, attempt_id, _safe(exc))
        if isinstance(exc, ProductionConflict):
            raise
        raise ProductionError(_safe(exc)) from exc
    try:
        external_id = adapter.submit(unit["model"], prepared.wire)
        if not isinstance(external_id, str) or not external_id.strip():
            raise ProviderError("исполнитель не вернул ID заказа")
    except (ProviderError, OSError, ValueError) as exc:
        if isinstance(exc, ProviderJobFailed) and unit["provider"] in LOCAL:
            return _receipt(manifest, item_id, attempt_id, wire_state="failed", status="failed", error=_safe(exc))
        return _receipt(manifest, item_id, attempt_id, wire_state="unknown", status="unknown",
                        error="Исполнитель не подтвердил номер заказа. Нужна сверка.")
    return takes.record_attempt(manifest, item_id, attempt_id, external_id=external_id)


def execute_batch(project_dir: Path, episode: str, item_ids, run_id: str, *, wait: bool = True) -> list[dict]:
    """Платная группа резервируется целиком. Локальные единицы независимы от неё."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    local, errors, prepared = set(), {}, {}
    batch_id = uuid4().hex
    payment_problems = {}
    groups = {}
    ordered = list(dict.fromkeys(item_ids))
    run = _run(manifest, run_id)
    plan = build_plan(root, episode)
    _check_run(root, run, episode, plan)
    for item_id in ordered:
        try:
            unit = _plan_unit(plan, item_id, ready=True)
            _check_unit_scope(run, unit)
            if unit["provider"] in LOCAL:
                local.add(item_id)
                continue
            _check_grant(run, episode, unit, _transfers(root, plan, unit))
        except (ManifestError, OSError) as exc:
            errors[item_id] = _safe(exc)
            continue
        group = (unit["provider"], unit["model"], _role(unit))
        groups[item_id] = group
        try:
            prepared[item_id] = _prepare_unit(root, plan, unit, run)
        except (ManifestError, ProviderError, ModelError, OSError) as exc:
            errors[item_id] = _safe(exc)
            payment_problems[group] = f"платная партия не прошла проверку ({item_id}: {errors[item_id]})"
    for item in list(prepared):
        if groups[item] in payment_problems:
            errors[item] = payment_problems[groups[item]]
            shutil.rmtree(prepared.pop(item).folder, ignore_errors=True)
    if not prepared:
        return _execute_batch_items(root, manifest, plan, run_id, ordered, local, prepared, errors, wait, None)
    with _batch_lock(root, batch_id):
        with manifest.edit() as live:
            _recover_batches(live)
            run = _run(live, run_id)
            _check_run(root, run, episode, plan)
            limit = _spend_limit(root, live, run)
            total = sum((job.cost for job in prepared.values()), Decimal(0))
            payment_problem = None
            if total > limit:
                payment_problem = f"смета платной партии {float(total)} USD превышает остаток {float(limit)} USD"
            if payment_problem is None and any(
                    total + sum(amount for key, amount in job.branch_costs.items() if key not in prepared) > limit
                    for job in prepared.values()):
                payment_problem = "остатка бюджета не хватает для обязательной цепочки после платной партии"
            if payment_problem:
                errors.update({item: payment_problem for item in prepared})
                for job in prepared.values():
                    shutil.rmtree(job.folder, ignore_errors=True)
                prepared.clear()
            else:
                run.setdefault("batches", {})[batch_id] = {
                    item: {"amount": str(job.cost), "input_sha": job.unit["input_sha"]}
                    for item, job in prepared.items()}
        try:
            return _execute_batch_items(root, manifest, plan, run_id, ordered, local, prepared, errors, wait, batch_id)
        finally:
            if prepared:
                with manifest.edit() as live:
                    _run(live, run_id).get("batches", {}).pop(batch_id, None)


def _execute_batch_items(root: Path, manifest: Manifest, plan: dict, run_id: str, ordered: list,
                         local: set, prepared: dict, errors: dict, wait: bool, batch_id: str | None) -> list[dict]:
    results = []
    for item_id in ordered:
        try:
            if item_id in errors:
                raise ProductionError(errors[item_id])
            if item_id in local:
                result = execute_unit(root, plan["episode"], item_id, run_id, wait=wait)
            else:
                result = _execute_prepared(root, manifest, plan, run_id, prepared[item_id], wait=wait, batch_id=batch_id)
        except (ManifestError, ProviderError, ModelError, OSError) as exc:
            result = {"item_id": item_id, "status": "blocked", "problem": _safe(exc)}
        results.append(result)
    return results


def _get_attempt(manifest: Manifest, episode: str, item_id: str, attempt_id: str) -> dict:
    _, attempt = takes._attempt(manifest, item_id, attempt_id)
    if not attempt.get("run_id") or attempt["episode"] != episode:
        raise ProductionError("попытка не относится к этой серии и прогону")
    return attempt


def _job_status(adapter, result: dict) -> str:
    status = (adapter._status(result) if isinstance(adapter, BaseHTTPProvider) else "") or result.get("status")
    return status.lower() if isinstance(status, str) else ""


def active_provider_job(attempts: list[dict]) -> bool:
    """Проверить, осталась ли у исполнителя подтверждённая работа по попыткам проекта."""
    active = QUEUE_STATES | RUNNING_STATES | {"cancelling", "cancel_requested"}
    remote_jobs = {}
    for attempt in attempts:
        provider = attempt.get("provider")
        if not isinstance(provider, str):
            continue
        external_id = attempt.get("external_id")
        if provider in LOCAL:
            job_id = external_id or attempt.get("attempt_id")
            if not isinstance(job_id, str) or not job_id:
                continue
            try:
                adapter = get_provider(provider, KNOWLEDGE_DIR)
                snapshot = getattr(adapter, "job_status_snapshot", None)
                state = snapshot(job_id) if callable(snapshot) else None
                if isinstance(state, dict) and _job_status(adapter, state) in active:
                    return True
            except (ProviderError, OSError, ValueError, TypeError):
                continue
        elif isinstance(external_id, str) and external_id.strip():
            stamp = attempt.get("updated_at")
            remote_jobs[provider, external_id] = stamp if isinstance(stamp, str) else ""

    # Ограничиваем время сверки облачных заказов и начинаем с обновлённых недавно.
    deadline = monotonic() + _PROVIDER_STATUS_BUDGET
    for provider, job_id in sorted(remote_jobs, key=remote_jobs.get, reverse=True):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            adapter = get_provider(provider, KNOWLEDGE_DIR)
            if not isinstance(adapter, BaseHTTPProvider):
                continue
            adapter.request_timeout = min(1.0, remaining)
            result = adapter.poll(job_id)
            if not isinstance(result, dict) or (provider == "runware" and result.get("data") == []):
                continue  # Пустой список Runware не подтверждает состояние заказа.
            if _job_status(adapter, result) in active:
                return True
        except (ProviderError, OSError, ValueError, TypeError):
            continue
    return False


def _cost(adapter, result: dict) -> Decimal | None:
    data = result.get("data")
    if isinstance(data, list):
        data = data[0] if data else None
    for fields in (result, data):
        if not isinstance(fields, dict):
            continue
        value = fields.get("cost_usd")
        if (value is None and (fields.get("currency", result.get("currency")) in ("USD", "$")
                              or getattr(adapter, "name", None) == "runware")):
            value = fields.get("cost")
        if value is not None:
            try:
                return _money(value, "списание исполнителя")
            except ProductionError:
                return None
    return None


def _apply_charge(live: Manifest, item_id: str, attempt: dict, cost: Decimal) -> None:
    previous = _money(attempt.get("confirmed_usd", attempt["credits_spent"]), "расход")
    item = live.get(item_id)
    spent = _money(item.get("credits_spent_exact", item.get("credits_spent", 0)), "расход") + cost - previous
    item.update(credits_spent=float(spent), credits_spent_exact=str(spent))
    attempt.update(credits_spent=float(cost), confirmed_usd=str(cost))


def _receipt(manifest: Manifest, item_id: str, attempt_id: str, *, wire_state: str,
             cost: Decimal | None = None, status: str | None = None,
             progress: int | float | None = None, phase: str | None = None,
             error: str | None = None) -> dict:
    with manifest.edit() as live:
        unit, attempt = takes._attempt(live, item_id, attempt_id)
        if attempt.get("provider_status") in READY_STATES and wire_state not in READY_STATES:
            return deepcopy(attempt)  # Результат был подтверждён раньше отмены.
        if attempt["status"] in takes.TERMINAL and status and attempt["status"] != status:
            return deepcopy(attempt)
        attempt["provider_status"] = wire_state
        terminal = wire_state in READY_STATES | FAIL_STATES | CANCEL_STATES
        if cost is not None and attempt.get("funds_status") != "local":
            previous = _money(attempt.get("confirmed_usd", attempt["credits_spent"]), "расход")
            # Учёт по одной записи подтверждённого расхода, включая повтор опроса.
            if cost >= previous:
                _apply_charge(live, item_id, attempt, cost)
                if terminal:
                    attempt["funds_status"] = "confirmed"
        if terminal and attempt.get("funds_status") == "reserved":
            attempt["funds_status"] = "estimated"
        if status and (not attempt.get("cancel_requested_at") or status not in {"running", "queued"}):
            attempt["status"] = status
        if type(progress) in {int, float} and 0 <= progress <= 100:
            attempt["progress"] = progress
        elif status in {"queued", "unknown", "cancel_requested"} or phase != attempt.get("phase"):
            attempt["progress"] = None
        if isinstance(phase, str):
            attempt["phase"] = _safe(phase)
        if error:
            attempt["errors"].append({"message": _safe(error), "at": takes._now()})
        attempt["updated_at"] = takes._now()
        takes._mirror(live, item_id, unit)
        return deepcopy(attempt)


def _ready_take(manifest: Manifest, item_id: str, attempt: dict) -> dict | None:
    unit, _ = takes._attempt(manifest, item_id, attempt["attempt_id"])
    take = unit["takes"].get(attempt["take_id"])
    return takes._take_view(manifest, unit, take, episode=attempt["episode"]) if take else None


def _download(root: Path, manifest: Manifest, item_id: str, attempt: dict, adapter) -> dict:
    attempt_id = attempt["attempt_id"]
    folder = _attempt_folder(root, attempt_id)
    name = attempt["request"]["result_name"]
    if not is_safe_name(name) or ":" in name:
        raise ProductionError("недопустимое имя результата попытки")
    cache = folder / name
    if not cache.is_file():
        try:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                dest = Path(tmp) / name
                downloaded = adapter.download(attempt["external_id"], dest)
                if downloaded is not None and Path(downloaded).resolve() != dest.resolve():
                    raise ProviderError("исполнитель вернул файл вне рабочего каталога попытки")
                if not inside(folder, dest) or not dest.is_file() or not dest.stat().st_size:
                    raise ProviderError("исполнитель не сохранил файл")
                if dest.suffix == ".png":
                    ensure_png(dest)
                process = attempt["request"].get("voice_process")
                if process:
                    processed = dest.with_stem(dest.stem + "-voice")
                    apply_voice_process(dest, processed, process)
                    dest = processed
                dest.replace(cache)
        except (ProviderError, FfmpegError, OSError, ValueError):
            updated = takes.record_attempt(manifest, item_id, attempt_id, status="copy_failed",
                                           error="Не удалось получить или подготовить файл. Повторите получение.")
            return _view(updated)
    try:
        take = takes.publish(manifest, item_id, attempt_id, cache, input_sha=attempt["input_sha"])
    except takes.TakeMediaError:
        # Ошибка формата относится к скачанному файлу. Следующая сверка снова
        # получает тот же оплаченный результат; новый заказ не создаётся.
        cache.unlink(missing_ok=True)
        return _view(_get_attempt(Manifest(manifest.path), attempt["episode"], item_id, attempt_id))
    except takes.TakeError:
        return _view(_get_attempt(Manifest(manifest.path), attempt["episode"], item_id, attempt_id))
    return _view(_get_attempt(Manifest(manifest.path), attempt["episode"], item_id, attempt_id), take)


def _fetch(root: Path, manifest: Manifest, item_id: str, attempt: dict, adapter) -> dict:
    attempt_id = attempt["attempt_id"]
    folder = _attempt_folder(root, attempt_id)
    # Не удерживаем эту блокировку при опросе или ожидании поколения.
    with Manifest(folder / "download")._lock():
        fresh = Manifest(manifest.path)
        attempt = _get_attempt(fresh, attempt["episode"], item_id, attempt_id)
        if attempt["status"] in takes.TERMINAL:
            return _view(attempt, _ready_take(fresh, item_id, attempt))
        return _download(root, manifest, item_id, attempt, adapter)


def _collect(root: Path, episode: str, item_id: str, attempt_id: str, *, adapter, wait: bool,
             result: dict | None = None) -> dict:
    manifest = Manifest(root / "manifest.json")
    attempt = _get_attempt(manifest, episode, item_id, attempt_id)
    if attempt["status"] in takes.TERMINAL:
        return _view(attempt, _ready_take(manifest, item_id, attempt))
    if not attempt["external_id"]:
        attempt = _recover_dispatch(root, manifest, item_id, attempt, adapter)
        if not attempt["external_id"] or attempt["status"] in takes.TERMINAL:
            return _view(attempt)
    if attempt.get("provider_status") in READY_STATES:
        return _fetch(root, manifest, item_id, attempt, adapter)
    try:
        if result is None:
            job_id = attempt["external_id"]
            if attempt.get("cancel_requested_at"):
                result = _send_cancel(adapter, job_id)
            if result is None:
                result = adapter.wait(job_id) if wait and not attempt.get("cancel_requested_at") else adapter.poll(job_id)
        wire_state = _job_status(adapter, result)
    except ProviderJobFailed:
        return _view(_receipt(manifest, item_id, attempt_id, wire_state="failed", status="failed",
                               error="Исполнитель сообщил об ошибке задания"))
    except (ProviderError, OSError, ValueError, TypeError, AttributeError, KeyError):
        updated = _receipt(manifest, item_id, attempt_id, wire_state="unknown", status="unknown",
                           error="Не удалось проверить состояние известного заказа. Повторите сверку.")
        return _view(updated)

    if wire_state in READY_STATES:
        attempt = _receipt(manifest, item_id, attempt_id, wire_state=wire_state, cost=_cost(adapter, result),
                           phase=result.get("phase"), progress=result.get("progress"))
        return _fetch(root, manifest, item_id, attempt, adapter)
    if wire_state in FAIL_STATES | CANCEL_STATES:
        status = "cancelled" if wire_state in CANCEL_STATES else "failed"
        return _view(_receipt(manifest, item_id, attempt_id, wire_state=wire_state, status=status,
                              cost=_cost(adapter, result), error=result.get("error") if attempt["provider"] in LOCAL else None))
    if wire_state in {"cancelling", "cancel_requested"}:
        status = "cancel_requested"
    elif wire_state in QUEUE_STATES or (wire_state == "" and isinstance(adapter, BaseHTTPProvider)):
        status = "queued"
    elif wire_state in RUNNING_STATES:
        status = "running"
    else:
        status = "unknown"
    return _view(_receipt(manifest, item_id, attempt_id, wire_state=wire_state, status=status, cost=_cost(adapter, result),
                          phase=result.get("phase"), progress=result.get("progress")))


def _recover_dispatch(root: Path, manifest: Manifest, item_id: str, attempt: dict, adapter=None) -> dict:
    attempt_id = attempt["attempt_id"]
    folder = _attempt_folder(root, attempt_id)
    try:
        with lock_file(folder / "dispatch.lock", timeout=0):
            attempt = _get_attempt(Manifest(manifest.path), attempt["episode"], item_id, attempt_id)
            if attempt["external_id"] or attempt["status"] in takes.TERMINAL:
                return attempt
            if attempt.get("dispatch") == "reserved":
                _release_unsubmitted(manifest, item_id, attempt_id, "Отправка не началась. Резерв освобождён.")
                return _get_attempt(manifest, attempt["episode"], item_id, attempt_id)
            lookup = getattr(adapter, "job_id_for_attempt", None)
            if callable(lookup) and attempt["provider"] in LOCAL:
                try:
                    job_id = lookup(attempt_id)
                    if isinstance(job_id, str) and job_id.strip():
                        return takes.record_attempt(manifest, item_id, attempt_id, external_id=job_id)
                except (ProviderError, OSError, ValueError):
                    pass
            return takes.record_attempt(manifest, item_id, attempt_id, status="unknown")
    except LockBusy:
        return attempt


def reconcile_attempt(project_dir: Path, episode: str, item_id: str, attempt_id: str, *,
                      wait: bool = False) -> dict:
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    attempt = _get_attempt(manifest, episode, item_id, attempt_id)
    if attempt["status"] in takes.TERMINAL:
        return _view(attempt, _ready_take(manifest, item_id, attempt))
    if not attempt["external_id"] and attempt.get("dispatch") == "reserved":
        return _view(_recover_dispatch(root, manifest, item_id, attempt))
    try:
        adapter = get_provider(attempt["provider"], KNOWLEDGE_DIR)
    except (ProviderError, OSError, ValueError) as exc:
        raise ProductionError(_safe(exc)) from exc
    return _collect(root, episode, item_id, attempt_id, adapter=adapter, wait=wait)


def _request_cancel(live: Manifest, item_id: str, attempt: dict) -> None:
    if attempt["status"] not in takes.ACTIVE and attempt["status"] != "published":
        return
    if attempt["status"] != "published" and attempt.get("provider_status") not in READY_STATES:
        if attempt.get("dispatch") == "reserved":
            attempt.update(status="cancelled", funds_status="released", provider_status="not_sent")
        elif attempt["status"] != "unknown":
            attempt["status"] = "cancel_requested"
    attempt.setdefault("cancel_requested_at", takes._now())
    attempt["updated_at"] = takes._now()
    takes._mirror(live, item_id, takes._unit(live, item_id))


def cancel_attempt(project_dir: Path, episode: str, item_id: str, attempt_id: str) -> dict:
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    attempt = _get_attempt(manifest, episode, item_id, attempt_id)
    cancel_run(root, attempt["run_id"])
    manifest = Manifest(manifest.path)
    attempt = _get_attempt(manifest, episode, item_id, attempt_id)
    return _view(attempt, _ready_take(manifest, item_id, attempt))


def _send_cancel(adapter, external_id: str) -> dict | None:
    cancel = getattr(adapter, "cancel", None)
    if not callable(cancel):
        return None
    try:
        response = cancel(external_id)
    except (ProviderError, OSError, ValueError):
        return {"status": "unknown"}
    if response is True:
        return {"status": "cancelled"}
    return response if isinstance(response, dict) else None


def cancel_run(project_dir: Path, run_id: str) -> dict:
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    requests = []
    with manifest.edit() as live:
        run = _run(live, run_id)
        if run["status"] in {"active", "cancelling", "cancel_requested"}:
            run.update(status="cancelled", current_stage=None, current_episode=None, finished_at=takes._now())
        for attempt in _attempts(live):
            if attempt.get("run_id") == run_id and (attempt["status"] in takes.ACTIVE or attempt["status"] == "published"):
                _request_cancel(live, attempt["item_id"], attempt)
                if attempt["status"] in takes.ACTIVE:
                    requests.append((attempt["episode"], attempt["item_id"], attempt["attempt_id"], attempt["provider"]))
    for episode, item_id, attempt_id, provider in requests:
        try:
            adapter = get_provider(provider, KNOWLEDGE_DIR)
            _collect(root, episode, item_id, attempt_id, adapter=adapter, wait=False)
        except (ManifestConflict, ProviderError, OSError, ValueError):
            continue
    return get_run(root, run_id)


def finish_run(project_dir: Path, run_id: str, *, status: str = "finished", reason: str | None = None) -> dict:
    if status not in {"finished", "stopped"}:
        raise ProductionError("неизвестный итог прогона")
    manifest = Manifest(Path(project_dir) / "manifest.json")
    with manifest.edit() as live:
        run = _run(live, run_id)
        if run["status"] == "active":
            run.update(status=status, reason=_safe(reason) if reason else None, finished_at=takes._now(),
                       current_stage=None, current_episode=None)
    return _run_view(manifest, run)


def resolve_unknown(project_dir: Path, episode: str, item_id: str, attempt_id: str, *,
                    outcome: str, external_id: str | None = None, actor: str = "user",
                    actual_cost_usd: float | None = None, acknowledge_duplicate: bool = False) -> dict:
    """Ручная сверка подтверждает известный ID, отсутствие отправки или фактический расход."""
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    if outcome not in {"not_sent", "job_known", "cost_confirmed", "allow_retry"}:
        raise ProductionError("укажите результат сверки: not_sent, job_known, cost_confirmed или allow_retry")
    if outcome == "allow_retry" and acknowledge_duplicate is not True:
        raise ProductionError("подтвердите риск дублирования результата и возможной повторной оплаты")
    reconcile_job = False
    with Manifest(_attempt_folder(root, attempt_id) / "dispatch")._lock(), manifest.edit() as live:
        attempt = _get_attempt(live, episode, item_id, attempt_id)
        if outcome == "not_sent":
            if attempt["external_id"] or attempt["credits_spent"] or attempt["status"] != "unknown":
                raise ProductionConflict("известный или уже завершённый заказ нельзя снять как неотправленный")
            attempt.update(status="cancelled", funds_status="released", provider_status="not_sent")
        elif outcome == "job_known":
            if (not isinstance(external_id, str) or not external_id.strip()
                    or attempt["external_id"] not in (None, external_id)
                    or attempt["status"] != "unknown" or attempt.get("dispatch") == "reserved"):
                raise ProductionConflict("этот ID нельзя сопоставить с попыткой")
            if any(other["attempt_id"] != attempt_id and other.get("provider") == attempt["provider"]
                   and other.get("external_id") == external_id for other in _attempts(live)):
                raise ProductionConflict("этот заказ исполнителя уже сопоставлен с другой попыткой")
            attempt["external_id"] = external_id
            attempt["status"] = "cancel_requested" if attempt.get("cancel_requested_at") else "running"
            reconcile_job = bool(attempt.get("cancel_requested_at"))
        elif outcome == "allow_retry":
            if attempt["status"] != "unknown":
                raise ProductionConflict("новую попытку можно разрешить только при неизвестном исходе старой")
            attempt.setdefault("retry_authorized_at", takes._now())
            unit = takes._unit(live, item_id)
            if attempt.get("reshoot") and "reshoot" in unit and unit["reshoot"] is None:
                unit["reshoot"] = {**attempt["reshoot"], "at": attempt["retry_authorized_at"],
                                   "actor": _safe(actor), "reason": "Подтверждён риск повторного заказа"}
            run = _run(live, attempt["run_id"])
            if run["status"] == "active":
                run.update(status="stopped", finished_at=takes._now(),
                           reason="Автор подтвердил риск дублирования. Для новой попытки нужен отдельный запуск.")
        else:
            cost = _money(actual_cost_usd, "подтверждённое списание")
            if attempt.get("funds_status") != "estimated":
                raise ProductionConflict("подтверждать можно только оценённый расход")
            _apply_charge(live, item_id, attempt, cost)
            attempt["funds_status"] = "confirmed"
        attempt.setdefault("reconciliations", []).append({"outcome": outcome, "actor": _safe(actor), "at": takes._now()})
        attempt["updated_at"] = takes._now()
        takes._mirror(live, item_id, takes._unit(live, item_id))
    if reconcile_job:
        return reconcile_attempt(root, episode, item_id, attempt_id)
    return _view(attempt)
