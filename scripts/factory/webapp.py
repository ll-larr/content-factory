"""Логика панели управления: состояние проектов и действия человека.

HTTP здесь нет — сервер (`scripts/serve.py`) остаётся тонкой обёрткой. Так
проверяемо: состояние и действия тестируются без сокетов, а в сервере не
остаётся ничего, что стоило бы тестировать отдельно.

Панель НЕ дублирует логику конвейера: состояние она берёт у `preprod`, `Manifest`
и `montage`, действия делает через `Manifest`. Копия любой из этих проверок дала
бы четвёртый ответ на вопрос, на который уже отвечают три команды (D-3 первого
живого прогона).
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from threading import Lock

from factory import estimate, keys, project_edit, references
from factory.manifest import Manifest, ManifestConflict, ManifestError
from factory.preprod import (FACT_CHECK_STAGE, STAGE_LABELS, artifact_state, artifact_written,
                             effective_feedback, episode_cast, episode_ids, episode_ref_ids,
                             fact_check_input_problems, next_stage,
                             production_render_current, project_artifacts, stage_problems,
                             unit_stage, versioned_project)
from factory.project import (FORMAT_LABELS, LANGUAGES, TEXT_ENGINES, WAVESPEED_AUTO_MODELS, ProjectError,
                             checked_fact_check_choice, checked_text_choice, load_project, resolution_presets,
                             unconfigured_models, valid_resolution, validate_wavespeed_auto_model)
from factory.project import TEXT_EFFORTS as project_text_efforts
from factory.project import TEXT_MODEL_ALIASES as project_text_aliases
from factory.providers import get_provider
from factory.providers.base import ProviderError
from factory.text import engine as text_engine
from factory.safety import inside, is_safe_name
from factory.tasks import TaskBusyError

# Статусы, в которых единица ждёт ЧЕЛОВЕКА, а не машину. Панель существует ради
# них: всё остальное человеку смотреть незачем.
AWAITING_REVIEW = "generated"

# То же самое для текстов: написанный артефакт ждёт `approve`, а устаревший —
# перечитывания и повторного одобрения. Разница с кадром только в том, чем его
# принимают, поэтому и место у них одно.
AWAITING_APPROVAL = ("draft", "stale_self", "stale_deps")

# Режимы работы кнопки конвейера. Имя поля то же, что читают `factory.py approve`
# и `generate_batch` (потолок трат при `full`): второе имя для той же вещи
# означало бы, что панель и код спорят о том, кто сейчас за рулём.
AUTONOMY_MODES = ("checkpoints", "full")
WAVESPEED_AUTO_LABEL = "Авто по жанру и сцене"
_ACTIVE_PRODUCTION = project_edit.ACTIVE_RUN_STATES
_PRODUCTION_START = Lock()
_WANGP_CATALOG_LOCK = Lock()
_WANGP_CATALOG_CACHE: dict = {}
_WANGP_CATALOG_ERRORS = (ImportError, OSError, ProviderError, ValueError)

# Что панель правит в брифе. Список ОДИН и живёт здесь: у сервера был свой, и
# новая настройка молча пропадала по дороге — панель говорила «Сохранено»,
# а в project.json не попадало ничего.
SETTABLE_FIELDS = ("language", "visual_mode", "autonomy", "segment_seconds",
                   "budget_usd", "episode_duration_sec", "bypass_permission", "fps", "num_frames", "resolution")


class WebappError(ValueError):
    """Отказ по контракту запроса. Сервер превращает его в 400, не в 500."""


def list_projects(projects_root: Path) -> list[str]:
    """Каталоги, в которых лежит бриф. Папка без project.json — не проект."""
    return list(project_edit.project_names(projects_root))


def project_index(projects_root: Path) -> dict:
    names = project_edit.project_names(projects_root)
    return {"projects": list(names), "names": names}


def _artifacts(project_dir: Path, episodes: list[str]) -> list[dict]:
    """Текстовые артефакты с состоянием одобрения — тот же список, что у CLI."""
    return [{"path": path.relative_to(project_dir).as_posix(),
             "state": artifact_state(project_dir, path),
             "written": artifact_written(path),
             "feedback": effective_feedback(path)}
            for path in project_artifacts(project_dir)
            if not (path.parent.parent == project_dir / "episodes" and path.parent.name not in episodes)]


def project_overview(project_dir: Path,
                     knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Всё, что панель показывает по проекту, одним словарём."""
    project_dir = Path(project_dir)
    try:
        project = load_project(project_dir / "project.json")
    except (ProjectError, OSError, ValueError) as e:
        raise WebappError(f"непригодный project.json: {e}") from None

    manifest_path = project_dir / "manifest.json"
    manifest = Manifest(manifest_path)
    items = manifest.data.get("items", {})
    versioned = versioned_project(project_dir)
    known_episodes = episode_ids(project_dir)
    genre = genre_summary(project, knowledge_dir)
    artifacts = _artifacts(project_dir, known_episodes)

    snapshots = {}
    episodes = []
    for ep in known_episodes:
        refs = episode_ref_ids(project_dir, ep)
        ep_items = [
            {"id": item_id,
             "kind": item.get("kind"),
             "status": item.get("status"),
             "file": _relative_file(project_dir, item.get("file")),
             "reject_reason": item.get("reject_reason"),
             "attempts": item.get("attempts", 0)}
            for item_id, item in sorted(items.items())
            if item_id.startswith(f"{ep}/") or item_id in refs
        ]
        final = project_dir / "episodes" / ep / "final"
        summary = {
            "id": ep,
            "items": ep_items,
            # Проверка фактов — состояние СЕРИИ, а не проекта, поэтому лежит
            # здесь. У жанра, который её не требует, ключа нет вовсе: пустой
            # блок на экране мультфильма означал бы работу, которой не будет.
            "fact_check": _fact_check_block(project_dir, ep, knowledge_dir),
            "duration": _episode_duration(project_dir, project, ep, knowledge_dir),
            "awaiting": sum(1 for i in ep_items
                            if i["status"] == AWAITING_REVIEW),
            "final": sorted(
                f.relative_to(project_dir).as_posix()
                for f in final.glob("*.mp4")
                if f.stem in (ep, f"{ep}-9x16") and f.is_file() and f.stat().st_size),
        }
        if versioned:
            from factory.production_plan import build_plan

            plan = build_plan(project_dir, ep, manifest=manifest)
            render_current = production_render_current(project_dir, ep, plan, manifest)
            snapshots[ep] = (plan, render_current)
            summary["production"] = {key: plan[key] for key in (
                "plan_sha", "mode", "audio_plan_exists", "audio_plan_valid", "shots_plan_exists",
                "problems", "assembly")}
            summary["production"]["render_current"] = render_current
            summary["production"]["statuses"] = {
                unit["item_id"]: unit["status"] for unit in plan["units"] if unit["required"]}
            summary["awaiting"] = sum(unit["status"] == "review" for unit in plan["units"] if unit["required"])
            summary["cast"] = episode_cast(project_dir, ep)
            summary["next"] = _next_step(next_stage(project_dir, episodes=[ep], snapshots=snapshots),
                                         project_dir, knowledge_dir, snapshot=plan)
        episodes.append(summary)

    stage = next_stage(project_dir, episodes=known_episodes, snapshots=snapshots)
    next_snapshot = snapshots.get(stage[1]) if stage else None
    budget = project.raw.get("budget_usd")
    result = {
        "name": project.name,
        "schema_version": 2 if versioned else 1,
        "type": project.type,
        "genre": genre,
        "format": project.format,
        "format_label": FORMAT_LABELS.get(project.format, project.format),
        "aspect": project.aspect,
        "theme": project.theme,
        "language": project.language,
        "languages": [{"code": code, "label": label}
                      for code, label in LANGUAGES.items()],
        # Режим: явный из брифа, иначе дефолт жанра. Считаем по карточке,
        # которая уже прочитана здесь, — у Project её может не быть, если он
        # загружен не из корня репозитория.
        "visual_mode": project.raw.get(
            "visual_mode", genre["default_visual_mode"]),
        "visual_modes": genre["visual_modes"],
        "segment_seconds": project.segment_seconds,
        "fps": project.raw.get("fps"),
        "num_frames": project.raw.get("num_frames"),
        "resolution": project.resolution,
        # Сетка длительностей у выбранной видеомодели: свободный ввод обещал бы
        # человеку число, которое гейт модели тут же отобьёт (D-3). Пустой
        # список — сетка неизвестна, тогда панель принимает любое целое.
        "segment_options": segment_options(project, knowledge_dir),
        # `checkpoints` запускает отдельные стадии, `full` ведёт выбранные серии.
        "autonomy": project.raw.get("autonomy", "checkpoints"),
        "bypass_permission": project.bypass_permission,
        # Чем пишутся тексты — такой же факт о проекте, как модель кадров.
        # Молчать о нём значит оставить человека гадать, кто написал сценарий.
        "text": project.text_choice,
        "text_engine_explicit": project.text_engine_explicit,
        "models": project.models,
        "artifacts": artifacts,
        # Тексты, написанные и ждущие ОДОБРЕНИЯ человека. Место у ожидания
        # человека одно — раздел приёмки: кадр и сценарий там равны, разница
        # только в том, чем их принимают.
        "awaiting_text": [a for a in artifacts
                          if a["written"] and a["state"] in AWAITING_APPROVAL],
        "episodes": episodes,
        # Общий список по проекту дополняет очередь приёмки конкретной серии.
        "character_refs": [
            {"id": item_id, "status": item.get("status"),
             "file": _relative_file(project_dir, item.get("file"))}
            for item_id, item in sorted(items.items())
            if item_id.startswith("bible/characters/")
        ],
        "next": _next_step(stage, project_dir, knowledge_dir, snapshot=next_snapshot[0] if next_snapshot else None),
        "production_run": latest_production_run(project_dir) if versioned else None,
        # Во сколько обойдётся готовое видео — вопрос, который задают ДО
        # раскадровки, и ответ на него у панели есть: длительность из брифа и
        # выбранные модели. Непосчитанный прогноз — не ошибка проекта: в брифе
        # может не быть длительности, и тогда строки просто нет.
        "forecast": _forecast_or_none(project_dir, knowledge_dir),
        "budget": {"limit": float(budget) if budget is not None else None,
                   "spent": manifest.credits_total()},
    }
    if versioned:
        from factory.production_web import _safe_data

        return _safe_data(result)
    return result


def _auto_video_durations(knowledge_dir: Path | str) -> list[int]:
    from factory.models import all_cards, validate_video_model
    from factory.scene_models import AUTO_CANDIDATES

    ids = AUTO_CANDIDATES[WAVESPEED_AUTO_MODELS["video"]]
    options = set()
    for card in all_cards(Path(knowledge_dir)):
        if card["id"] not in ids:
            continue
        provider = (card.get("providers") or {}).get("wavespeed")
        if provider:
            allowed = provider.get("allowed_durations", card.get("allowed_durations")) or []
            options.update(int(seconds) for seconds in allowed if not validate_video_model(card, seconds, "wavespeed"))
    return sorted(options)


def segment_options(project, knowledge_dir: Path | str = Path("knowledge")) -> list[int]:
    """Длительности отрезка, которые держит выбранная видеомодель.

    Спрашивается карточка модели под выбранного провайдера — та же сетка, по
    которой отказывает `validate_video_model` на платной стадии. Пустой список
    значит «сетка не объявлена»: тогда панель принимает любое целое, а последнее
    слово всё равно остаётся за гейтом.
    """
    from factory.models import ModelError, find_card

    if project.video_model == WAVESPEED_AUTO_MODELS["video"]:
        return _auto_video_durations(knowledge_dir)
    if project.video_provider == "wangp":
        spec = project.models["video"] or {}
        caps = spec.get("capabilities", {}) if isinstance(spec, dict) else {}
        return sorted(caps.get("allowed_durations") or [])
    try:
        card = find_card(Path(knowledge_dir), project.video_model)
    except (ModelError, ProjectError, OSError, ValueError):
        return []
    providers = card.get("providers") or {}
    entry = providers.get(project.video_provider) or {}
    allowed = entry.get("allowed_durations", card.get("allowed_durations"))
    return sorted(int(v) for v in allowed) if allowed else []


def _episode_duration(project_dir: Path, project, episode: str,
                      knowledge_dir: Path | str) -> dict:
    """Сколько будет длиться серия: намерение плана против цели брифа.

    Точное число даёт только режим отрезков: там длительность задаём мы сами
    (`segment_seconds` × число отрезков). В режиме кадров длительность кадра
    равна его реплике, а реплики измеряет монтаж (`parseMedia`) — Python их не
    открывает и открывать не начнёт. Поэтому там честный МИНИМУМ: кадр не может
    висеть меньше `STILL_MIN_SECONDS`, и `exact: false` говорит панели, что
    это нижняя граница, а не обещание.
    """
    from factory.montage import STILL_MIN_SECONDS
    from factory.shots import ShotsError, load_shots, stills_mode

    target = project.raw.get("episode_duration_sec")
    duration = {"planned_sec": None, "exact": False,
                "target_sec": int(target) if target else None}
    path = project_dir / "episodes" / episode / "shots.json"
    try:
        shots = load_shots(path, project_dir, episode)
    except (ShotsError, OSError, ValueError):
        return duration

    if stills_mode(shots):
        duration["planned_sec"] = round(
            len(shots["frames"]) * STILL_MIN_SECONDS)
        return duration
    duration["planned_sec"] = len(shots["segments"]) * project.segment_seconds
    duration["exact"] = True
    return duration


def _next_step(stage: tuple[str, str | None] | None,
               project_dir: Path | None = None,
               knowledge_dir: Path | str = Path("knowledge"), *,
               snapshot: dict | None = None) -> dict | None:
    """Дополняет следующий шаг конвейера данными для запуска из панели."""
    from factory.preprod import PAID_STAGES, cli_stage

    if stage is None:
        return None
    name, episode = stage
    # Имя для показа и имя для запуска — разные вещи ровно у кадров
    # (`storyboard_generate` против `--stage storyboard`). Перевод берётся у
    # `preprod.cli_stage`, второго словаря имён не заводить.
    run = cli_stage(name)
    if name in PAID_STAGES:
        kind = "paid"
    elif name in TEXT_RUNNABLE:
        kind = "text"
    else:
        # Резолвер вернул шаг, которого панель запускать не умеет. Молча
        # спрятать кнопку значит соврать, что делать нечего.
        kind = "unknown"
    # Сколько единиц осталось — только у платных стадий и только когда есть по
    # чему считать. Прерванная съёмка запускается снова и доснимает остаток;
    # без числа подпись «раскадровка» во второй раз читается как «всё заново».
    remaining = None
    if kind == "paid" and project_dir is not None and episode:
        if snapshot is not None or versioned_project(project_dir):
            from factory.production_plan import build_plan

            plan = snapshot if snapshot is not None else build_plan(project_dir, episode)
            remaining = sum(unit["required"] and unit_stage(unit) == name and unit["status"] == "ready"
                            for unit in plan["units"])
        else:
            from factory.estimate import remaining_units
            remaining = remaining_units(project_dir, episode, run, knowledge_dir)
    elif name in {"production_review", "production_blocked"}:
        kind = "waiting"
    return {"stage": name, "episode": episode, "kind": kind, "run": run,
            "remaining": remaining,
            "label": STAGE_LABELS.get(name, name)}


def _fact_check_block(project_dir: Path, episode: str,
                      knowledge_dir: Path | str = "knowledge") -> dict | None:
    """Что показать про проверку фактов этой серии; None — жанр её не требует.

    Вердикт и его формулировка берутся у `factcheck.report_state`, который
    поверх `report_problem` — того же, чем отказывает `factory.py approve`.
    Панель не считает состояние заново: разойдись она с гейтом, человек читал бы
    на экране одно, а в отказе одобрения другое.
    """
    from factory.text.factcheck import genre_requires_check, report_state

    if not genre_requires_check(project_dir, knowledge_dir):
        return None

    state = report_state(project_dir, episode)
    # Доступность Codex и Jev приходит из /api/text вместе с текстовыми стадиями.
    state["blockers"] = fact_check_input_problems(project_dir, episode)
    return state


def _relative_file(project_dir: Path, file: str | None) -> str | None:
    """Путь файла относительно проекта — ровно то, что панель отдаёт по HTTP.

    Манифест хранит путь так, как его видел генератор: он запускается из КОРНЯ
    репозитория, поэтому там лежит `projects/<проект>/...`, а не `bible/...`.
    Считать такой путь относительным к каталогу проекта значит получить
    `projects/<проект>/projects/<проект>/...` — панель показывала битые картинки
    именно поэтому. Пробуем оба прочтения и берём то, что существует.

    Файл снаружи проекта не отдаём вовсе: манифест — обычный JSON, и отдавать
    по сети что попало из-за записи в нём нельзя.
    """
    if not file:
        return None
    raw = Path(file)
    candidates = [raw] if raw.is_absolute() else [Path.cwd() / raw, project_dir / raw]
    for candidate in candidates:
        if candidate.exists() and inside(project_dir, candidate):
            return candidate.resolve().relative_to(
                Path(project_dir).resolve()).as_posix()
    return None


def media_path(project_dir: Path, rel: str) -> Path:
    """Абсолютный путь файла проекта для отдачи по HTTP.

    Containment обязателен: `rel` приходит из URL, то есть от кого угодно, кто
    достучался до порта. Проверка та же, что у монтажного листа и у ссылок
    кадров, — из `factory.safety`, а не своя копия.
    """
    project_dir = Path(project_dir)
    candidate = project_dir / rel
    if Path(rel).is_absolute() or not inside(project_dir, candidate):
        raise WebappError(f"путь вне проекта: {rel}")
    resolved = candidate.resolve()
    # Проверяем исходное имя и путь после разрешения ссылок и Windows-алиасов.
    # Хранилище отдаёт только зарегистрированные кадры по каноническому URL.
    for parts in (Path(rel).parts, resolved.relative_to(project_dir.resolve()).parts):
        if parts and parts[0].partition(":")[0].rstrip(" .").casefold() == ".references":
            return references.reference_media_path(project_dir, rel)
    if not resolved.is_file():
        raise WebappError(f"нет файла: {rel}")
    return resolved


# Действия ревью и их переходы. Панель не изобретает своих: те же, что у
# scripts/review.py, потому что состояние одно.
REVIEW_ACTIONS = {"accept": "done", "accept-notes": "accepted_with_notes",
                  "reject": "rejected", "requeue": "pending"}


def review_action(project_dir: Path, item_id: str, action: str,
                  reason: str | None) -> dict:
    """Провести единицу манифеста через приёмку. Возвращает новое состояние."""
    if versioned_project(project_dir):
        raise WebappError("Для приёмки версии 2 укажите ID дубля и ревизию выбора")
    if action not in REVIEW_ACTIONS:
        raise WebappError(
            f"неизвестное действие {action!r}; известны {sorted(REVIEW_ACTIONS)}")
    # Отклонение без причины бесполезно: причина уходит в манифест и потом
    # объясняет, почему кадр переснимали. Пустая строка — та же беспричинность.
    if action == "reject" and not (reason or "").strip():
        raise WebappError("отклонение требует причину")
    manifest = Manifest(Path(project_dir) / "manifest.json")
    fields = {}
    if action == "reject":
        fields["reject_reason"] = reason.strip()
    elif action == "accept-notes" and reason:
        fields["notes"] = reason.strip()

    # Принять уже принятое — не ошибка, а совпадение желаний. Панель показывает
    # СНИМОК состояния, а принимать может и автономный режим: клик по
    # устаревшему списку отвечал «done -> done is not allowed», то есть пугал
    # человека там, где всё в порядке (живой прогон 2026-09-10). Отклонение
    # принятого так НЕ прощается: это смена решения, и путь у неё через
    # `requeue` — иначе оплаченная картинка молча уедет в брак.
    try:
        current = manifest.get(item_id)["status"]
    except ManifestError as e:
        raise WebappError(str(e)) from None
    if action == "accept" and current == REVIEW_ACTIONS["accept"]:
        return manifest.get(item_id)

    try:
        manifest.set_status(item_id, REVIEW_ACTIONS[action], **fields)
    except ManifestError as e:
        raise WebappError(str(e)) from None
    manifest.save()
    return manifest.get(item_id)


def review_all(project_dir: Path, episode: str, action: str,
               reason: str | None = None) -> dict:
    """Провести через приёмку ВСЁ, что ждёт человека в этой серии.

    Семьдесят кадров по одному — это не приёмка, а работа кликами: человек
    смотрит их полосой и решает про полосу. Причина у отклонения обязательна и
    в массовом виде — она уходит в манифест каждой единицы и потом объясняет,
    почему ряд переснимали.

    Серия названа явно: чужая серия не должна уехать заодно, а «всё» на экране
    одной серии значит «всё здесь».
    """
    if versioned_project(project_dir):
        raise WebappError("Для приёмки версии 2 укажите дубли и ревизии выбора")
    if action not in REVIEW_ACTIONS:
        raise WebappError(
            f"неизвестное действие {action!r}; известны {sorted(REVIEW_ACTIONS)}")
    if action == "reject" and not (reason or "").strip():
        raise WebappError("отклонение требует причину — одну на весь ряд")

    project_dir = Path(project_dir)
    manifest = Manifest(project_dir / "manifest.json")
    if not is_safe_name(episode):
        raise WebappError("недопустимое имя серии")
    refs = episode_ref_ids(project_dir, episode)
    waiting = [item_id for item_id, item in sorted(manifest.data.get("items", {}).items())
               if item.get("status") == AWAITING_REVIEW
               and (item_id.startswith(f"{episode}/") or item_id in refs)]

    fields = {"reject_reason": reason.strip()} if action == "reject" else {}
    done: list[str] = []
    for item_id in waiting:
        try:
            manifest.set_status(item_id, REVIEW_ACTIONS[action], **fields)
        except ManifestError:
            continue
        done.append(item_id)
    if done:
        manifest.save()
    return {"count": len(done), "items": done, "action": action}


def approve_artifact(project_dir: Path, rel: str, *, auto: bool = False) -> dict:
    """Одобрить текстовый артефакт — тем же кодом, что и CLI.

    Скилл и панель обязаны ставить одно и то же состояние, поэтому здесь вызов
    `factory.py approve`, а не своя запись во frontmatter (правило спеки:
    `status: approved` ставит ТОЛЬКО approve).

    `auto` — одобрение принял не человек, а автономный режим (спека §7). Флаг
    доезжает до файла полем `approved_by: auto`: иначе по проекту, прошедшему
    конвейер целиком, нельзя понять, смотрел ли его хоть кто-то живой.
    """
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[1] / "factory.py"
    cmd = [sys.executable, str(script), "approve",
           "--project", str(project_dir), rel]
    if auto:
        cmd.append("--auto")
    out = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise WebappError((out.stdout + out.stderr).strip() or "approve не удался")
    return {"path": rel, "state": artifact_state(project_dir, project_dir / rel)}


# --- запуск стадий из панели ----------------------------------------------

# Стадии, которые панель имеет право запустить. Список закрытый: имя приходит из
# браузера и становится аргументом командной строки, а «что угодно» в аргументах
# команды — это не свобода, а дыра.
PAID_RUNNABLE = ("characters", "storyboard", "segments", "audio", "foley", "lipsync")
RUNNABLE_STAGES = PAID_RUNNABLE + ("render",)

# Панель передаёт имя текстовой стадии в text_stage.py после проверки по списку.
TEXT_RUNNABLE = ("pitch", "research", "story", "script", "characters",
                 "storyboard", "audio_plan", "factcheck")


def run_stage(runner, projects_root: Path, project: str, episode: str,
              stage: str, *, autonomous: bool = False) -> dict:
    """Запустить производственную стадию штатным CLI."""
    if stage not in RUNNABLE_STAGES:
        raise WebappError(
            f"неизвестная стадия {stage!r}; известны: {', '.join(RUNNABLE_STAGES)}")
    if not is_safe_name(project) or not is_safe_name(episode):
        raise WebappError("недопустимое имя проекта или серии")

    project_dir = Path(projects_root) / project
    if not (project_dir / "project.json").is_file():
        raise WebappError(f"нет {project_dir / 'project.json'}")
    if versioned_project(project_dir):
        return start_production(runner, project_dir, {"episode": episode, "stage": stage})["task"]

    scripts_dir = Path(__file__).resolve().parent.parent
    if stage == "render":
        cmd = [sys.executable, str(scripts_dir / "render.py"),
               "--project", str(project_dir), "--episode", episode]
        kind = "render"
    else:
        cmd = [sys.executable, str(scripts_dir / "generate_batch.py"),
               "--project", str(project_dir), "--episode", episode,
               "--stage", stage, "--yes"]
        kind = "stage"

    try:
        return runner.start(cmd, {"kind": kind, "project": project,
                                  "autonomous": autonomous,
                                  "episode": episode, "stage": stage})
    except TaskBusyError as e:
        raise WebappError(str(e)) from None


def episode_estimate(project_dir: Path, episode: str,
                     knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Смета остатка эпизода — та же, что печатает `factory.py estimate`."""
    try:
        if versioned_project(project_dir):
            from factory.production import preview

            return _production_estimate_view(preview(project_dir, episode))
        return estimate.episode_estimate(project_dir, episode, knowledge_dir)
    except (estimate.EstimateError, ManifestError) as e:
        raise WebappError(str(e)) from None


def _production_estimate_view(value: dict) -> dict:
    rows = [{"stage": item["role"], "count": 1, "cost": item["estimate_usd"],
             "provider": item["provider"], "model": item["model"], "item_id": item["item_id"],
             **{key: item[key] for key in ("model_auto", "model_label", "model_reason") if item.get(key)}}
            for item in value["items"] if item["status"] == "ready" and item["estimate_usd"] is not None]
    return {**value, "rows": rows, "total": value["total_usd"]}


def _forecast_or_none(project_dir: Path, knowledge_dir) -> dict | None:
    if versioned_project(project_dir):
        return None
    try:
        return estimate.forecast(project_dir, knowledge_dir)
    except estimate.EstimateError:
        return None


def project_forecast(project_dir: Path,
                     knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Во сколько обойдётся готовое видео по брифу — до всякой раскадровки.

    Тот же расчёт, что печатает CLI: `estimate.forecast`. Панель показывает его
    там, где плана съёмки ещё нет, — иначе на вопрос «сколько это будет стоить»
    она отвечала «станет известно после раскадровки», имея на руках и
    длительность серии, и выбранные модели.
    """
    if versioned_project(project_dir):
        return {"total": 0.0, "rows": [], "episodes": len(episode_ids(project_dir)), "assumptions": [],
                "problems": ["Планирование внешних затрат начинается после выбора моделей и описания работ"]}
    try:
        return estimate.forecast(project_dir, knowledge_dir)
    except estimate.EstimateError as e:
        raise WebappError(str(e)) from None


def project_estimate(project_dir: Path,
                     knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Объединяет посерийные сметы медиаопераций по проекту.

    Причины, мешающие рассчитать отдельную серию, возвращаются в `problems`.
    """
    project_dir = Path(project_dir)
    if versioned_project(project_dir):
        rows = [episode_estimate(project_dir, ep, knowledge_dir) for ep in episode_ids(project_dir)]
        if rows:
            unique = {item["item_id"]: item["cost"] for row in rows for item in row["rows"]}
            return {"episodes": rows, "total": sum(unique.values()),
                    "problems": [f"{row['episode']}: {p}" for row in rows for p in row["problems"]],
                    "budget": rows[0]["budget"], "forecast": None}
        return {"episodes": [], "total": 0.0, "problems": [], "budget": None, "forecast": None}
    episodes: list[dict] = []
    problems: list[str] = []
    unplanned: list[str] = []
    counted_refs: set[str] = set()
    total = 0.0
    for ep in episode_ids(project_dir):
        if not (project_dir / "episodes" / ep / "shots.json").exists():
            # Ненаписанная раскадровка — состояние конвейера, а не сбой.
            # Пробрасывать сюда `[Errno 2] No such file or directory` значит
            # показать человеку перед стартом строку, которая читается как
            # поломка панели.
            # Цену такой серии называет ПРОГНОЗ (ниже, одной строкой на весь
            # проект): «станет известно после раскадровки» было отказом
            # отвечать на вопрос, ответ на который у панели есть.
            unplanned.append(ep)
            if not episode_ref_ids(project_dir, ep) - counted_refs:
                continue
        try:
            one = estimate.episode_estimate(project_dir, ep, knowledge_dir,
                                            counted_refs=counted_refs)
        except estimate.EstimateError as e:
            problems.append(f"{ep}: {e}")
            continue
        if one["rows"] or ep not in unplanned:
            episodes.append({"episode": ep, "rows": one["rows"],
                             "total": one["total"]})
        problems += [f"{ep}: {p}" for p in one["problems"]]
        total += one["total"]

    budget = None
    try:
        limit = load_project(project_dir / "project.json").raw.get("budget_usd")
    except (ProjectError, OSError, ValueError):
        limit = None
    if limit is not None:
        spent = Manifest(project_dir / "manifest.json").credits_total()
        budget = {"limit": float(limit), "spent": spent,
                  "left": float(limit) - spent}
    # Серии с готовой раскадровкой уже вошли в total.
    forecast = None
    if unplanned:
        try:
            forecast = estimate.forecast(project_dir, knowledge_dir,
                                         episode_count=len(unplanned))
            forecast["episodes_without_plan"] = unplanned
            # Что прогноз посчитать НЕ смог (ненастроенная роль звука,
            # непрочитанная карточка), человек обязан увидеть рядом с суммой:
            # иначе «от ~$0.15» читается как полная цена, а озвучки в ней нет.
            problems += [f"прогноз: {p}" for p in forecast["problems"]]
        except estimate.EstimateError as e:
            problems.append(f"прогноз не посчитать: {e}")

    return {"episodes": episodes, "total": total, "problems": problems,
            "budget": budget, "forecast": forecast}


def production_plan_view(project_dir: Path, episode: str) -> dict:
    from factory import production, takes
    from factory.production_plan import build_plan
    from factory.production_web import _safe_data

    if episode not in episode_ids(project_dir):
        raise WebappError("Укажите существующую серию проекта")
    root = Path(project_dir).resolve()
    manifest = Manifest(root / "manifest.json")
    project = load_project(root / "project.json")
    episode_project = takes.load_episode_project(root, episode, manifest)
    plan = build_plan(root, episode, project_override=episode_project, manifest=manifest)
    preview = _production_estimate_view(production._preview(root, plan, project, manifest))
    for unit in plan["units"]:
        selected = unit.get("selected")
        if selected:
            keys = ("take_id", "status", "sha256", "legacy", "input_sha", "properties", "selection_revision")
            unit["selected"] = {key: selected.get(key) for key in keys}
            unit["selected"]["file"] = _relative_file(root, selected["file"])
        params = unit["params"]
        for key in params.keys() & {"start_frame", "end_frame", "video", "audio"}:
            params[key] = _relative_file(root, params[key])
        if "refs" in params:
            params["refs"] = [_relative_file(root, path) for path in params["refs"]]
    models = episode_project.models
    audio_models = models["audio"] if isinstance(models.get("audio"), dict) else {}
    visual_pairs = {role: {"provider": getattr(episode_project, f"{role}_provider"),
                           "model": getattr(episode_project, f"{role}_model")}
                    for role in ("image", "video")}
    for role, pair in visual_pairs.items():
        if pair["model"] == WAVESPEED_AUTO_MODELS[role]:
            pair["model_label"] = WAVESPEED_AUTO_LABEL
    audio_pairs = {role: {"provider": episode_project.audio_provider(role),
                          "model": episode_project.audio_model(role)}
                   for role, value in audio_models.items() if not isinstance(value, dict) or "model" in value}
    launch = {"autonomy": project.raw.get("autonomy", "checkpoints"), "bypass_permission": project.bypass_permission,
              "visual_mode": episode_project.visual_mode,
              "genre": genre_summary(episode_project, production.KNOWLEDGE_DIR),
              "models": {**visual_pairs, "audio": audio_pairs}}
    recent = _latest_production_record(manifest)
    launch["active_run"] = recent["run_id"] if recent and recent["status"] in _ACTIVE_PRODUCTION else None
    plan.pop("archive_assets", None)
    return _safe_data({"plan": plan, "preview": preview, "launch": launch})


def production_catalog(project_dir: Path) -> dict:
    from factory import hardware, wangp_model_profiles
    from factory.production_web import _safe_data

    project = _model_project(project_dir)
    voices = {"engines": [], "profiles": []}
    try:
        from factory.providers.voicestudio import catalog
        voices = catalog()
    except (ImportError, OSError, ProviderError, ValueError):
        pass
    worker = _wangp_worker_status()
    installed = _wangp_catalog_for_view(worker) if project.schema_version == 2 else []
    roles = _model_roles(project, Path("knowledge"), installed, cached=worker.get("cached", False))
    computer = hardware.local_hardware()
    if project.schema_version == 2:
        wangp_model_profiles.enrich_roles(roles, computer)
    return _safe_data({"roles": roles, "hardware": computer, "text": text_choice(project_dir),
                       "voices": voices, "workers": {"wangp": worker},
                       "run": latest_production_run(project_dir)})


def _latest_production_record(manifest: Manifest) -> dict | None:
    runs = manifest.data.get("runs", {}).values()
    return max(runs, key=lambda run: (run["status"] in _ACTIVE_PRODUCTION, run["started_at"]), default=None)


def latest_production_run(project_dir: Path) -> dict | None:
    from factory.production import get_run

    recent = _latest_production_record(Manifest(project_dir / "manifest.json"))
    return get_run(project_dir, recent["run_id"]) if recent else None


def check_manual_action(runner, project_dir: Path | None, *, launches: bool = False,
                        reference_change: bool = False, include_attempts: bool = False) -> None:
    """Защита операций панели. Внутренние шаги прогона её не вызывают."""
    if runner.is_running():
        task = runner.current() or {}
        task_project = task.get("project")
        same_project = (project_dir is not None and task_project
                        and (project_dir.parent / task_project).resolve() == project_dir.resolve())
        # Разбор референса фиксирует ревизию входа. Ручная правка этого
        # референса отменяет публикацию анализа с предыдущей ревизией,
        # а повторный запуск отклоняет TaskRunner.start().
        concurrent_reference_change = reference_change and task.get("kind") == "references"
        if (launches or same_project) and not concurrent_reference_change:
            raise TaskBusyError("Идёт задача. Дождитесь её окончания или остановите её.")
    if project_dir is not None:
        manifest = Manifest(project_dir / "manifest.json")
        if include_attempts:
            project_edit.check_idle(manifest)
        else:
            project_edit.check_no_active_run(manifest)


def project_mutation_status(runner, project_dir: Path) -> dict:
    try:
        check_manual_action(runner, project_dir, include_attempts=True)
    except (TaskBusyError, ManifestConflict) as exc:
        return {"busy": True, "reason": str(exc)}
    return {"busy": False, "reason": None}


def start_production(runner, project_dir: Path, payload: dict) -> dict:
    with _PRODUCTION_START:
        return _start_production(runner, project_dir, payload)


def _start_production(runner, project_dir: Path, payload: dict) -> dict:
    from factory import production
    from factory.preprod import PAID_STAGES

    if runner.is_running():
        raise WebappError("Дождитесь окончания текущей задачи или остановите её")
    if not versioned_project(project_dir):
        raise WebappError("Для этого маршрута нужен проект формата 2")
    latest = _latest_production_record(Manifest(project_dir / "manifest.json"))
    if latest and latest["status"] in _ACTIVE_PRODUCTION:
        raise WebappError("У проекта уже есть активный прогон. Откройте его статус")
    mode = payload.get("mode", "checkpoints")
    if mode not in ("checkpoints", "full"):
        raise WebappError("Для прогона выберите checkpoints или full")
    bypass = payload.get("bypass_permission")
    if ("bypass_permission" in payload and type(bypass) is not bool) or (bypass and mode != "full"):
        raise WebappError("byPass permission доступен только при полном прогоне")
    episodes = payload.get("episodes")
    if episodes is None:
        episodes = [payload.get("episode")]
    known = episode_ids(project_dir)
    if not isinstance(episodes, list) or not episodes or any(not isinstance(ep, str) or ep not in known for ep in episodes):
        raise WebappError("Укажите существующие серии проекта")
    if len(episodes) != len(set(episodes)):
        raise WebappError("Серия повторяется в списке прогона")
    if mode == "checkpoints" and len(episodes) != 1:
        raise WebappError("Для отдельного шага выберите одну серию")
    item_id, stage = payload.get("item_id"), payload.get("stage")
    alias = {"storyboard": "storyboard_generate", "characters": "characters_generate"}
    if stage is not None:
        if not isinstance(stage, str) or alias.get(stage, stage) not in PAID_STAGES:
            raise WebappError("Укажите известную производственную стадию")
        stage = alias.get(stage, stage)
    if item_id is not None and (not isinstance(item_id, str) or not item_id):
        raise WebappError("Укажите ID единицы из плана")
    if mode == "full" and (stage or item_id):
        raise WebappError("Для полного прогона укажите серии без ограничения одной операции")
    grants = payload.get("grants", [])
    if not isinstance(grants, list):
        raise WebappError("Перечислите внешние разрешения списком")
    expected_plans, expected_inputs = payload.get("expected_plans"), payload.get("expected_inputs")
    for selection in (expected_plans, expected_inputs):
        if selection is not None and (not isinstance(selection, dict) or set(selection) != set(episodes)
                                      or not all(isinstance(value, str) and value for value in selection.values())):
            raise WebappError("Укажите версию для каждой выбранной серии")

    try:
        run = production.start_run(project_dir, episodes, mode=mode, grants=grants,
                                   limit_usd=payload.get("limit_usd"), expected_plans=expected_plans,
                                   expected_inputs=expected_inputs, bypass_permission=bypass,
                                   stage=stage, item_id=item_id)
    except production.ProductionConflict as exc:
        raise production.ProductionConflict(production._safe(exc)) from None
    except (ManifestError, ValueError, OSError) as exc:
        raise WebappError(production._safe(exc)) from None
    scripts = Path(__file__).resolve().parents[1]
    cmd = [sys.executable, str(scripts / "factory.py"), "run", "--project", str(project_dir),
           "--run-id", run["run_id"]]
    if mode == "checkpoints":
        cmd += ["--episode", episodes[0]]
    if item_id:
        cmd += ["--item", item_id]
    if stage:
        cmd += ["--stage", stage]
    try:
        task = runner.start(cmd, {"kind": "production", "project": project_dir.name,
                                  "episode": episodes[0] if len(episodes) == 1 else None,
                                  "stage": stage or mode, "run_id": run["run_id"]})
    except (OSError, TaskBusyError) as exc:
        production.finish_run(project_dir, run["run_id"], status="stopped", reason=production._safe(exc))
        raise WebappError(production._safe(exc)) from None
    return {"task": task, "run": run}


def cancel_production(runner, project_dir: Path, run_id: str) -> dict:
    from factory import production

    run = production.cancel_run(project_dir, run_id)
    task = runner.current()
    if task and task.get("project") == project_dir.name and task.get("run_id") == run_id:
        runner.cancel(terminate=False)
        task = runner.current()
    return {"run": run, "task": task, "cancelled": run["status"] == "cancelled"}


def start_audio_preview(runner, project_dir: Path, episode: str, fmt: str | None = None) -> dict:
    from factory.montage import FORMATS
    from factory.preprod import production_gate

    if runner.is_running():
        raise WebappError("Дождитесь окончания текущей задачи или остановите её")
    if episode not in episode_ids(project_dir):
        raise WebappError("Укажите существующую серию проекта")
    if fmt is not None and (not isinstance(fmt, str) or fmt not in FORMATS):
        raise WebappError("Укажите формат 16x9 или 9x16")
    if versioned_project(project_dir) and (issues := production_gate(project_dir, "render", episode)):
        raise WebappError(". ".join(issues))
    scripts = Path(__file__).resolve().parents[1]
    cmd = [sys.executable, str(scripts / "render.py"), "--project", str(project_dir),
           "--episode", episode, "--audio-only"]
    if fmt:
        cmd += ["--format", fmt]
    try:
        task = runner.start(cmd, {"project": project_dir.name, "episode": episode,
                                  "kind": "audio_preview", "stage": "audio_preview"})
    except (OSError, TaskBusyError) as exc:
        raise WebappError(str(exc)) from None
    return {"task": task, "file": f"episodes/{episode}/audio/mix.m4a"}


def keys_state(root: Path | str = Path(".")) -> list[dict]:
    """Состояние ключей: маски и роли, без значений."""
    return keys.read_state(root)


def set_key(root: Path | str, provider: str, value: str) -> dict:
    """Записать ключ провайдера. Отказ — по контракту запроса, не 500."""
    try:
        return keys.write_key(root, provider, value)
    except KeyError as e:
        raise WebappError(f"неизвестный провайдер: {provider}") from None
    except ValueError as e:
        raise WebappError(str(e)) from None
    except OSError as e:
        raise WebappError(f"не удалось записать .env: {e}") from None


def balances(knowledge_dir: Path | str = Path("knowledge")) -> list[dict]:
    """Балансы провайдеров — там, где провайдер умеет их отдавать.

    Ни одна строка не притворяется нулём: `null` значит «спросить нечем» или
    «ключа нет», и причина написана рядом. По балансу человек решает, хватит ли
    денег на съёмку, и выдуманное число здесь хуже отсутствующего.
    """
    rows = []
    for provider_name, spec in keys.PROVIDERS.items():
        row = {"provider": provider_name, "balance": None, "reason": ""}
        if provider_name == "Jev":
            row["reason"] = "Проверка фактов. Лимиты и расходы указаны в кабинете TypeSafe."
            row["console_url"] = spec["console_url"]
            rows.append(row)
            continue
        try:
            provider = get_provider(provider_name.lower(), knowledge_dir)
        except Exception as e:                       # noqa: BLE001 - см. reason
            row["reason"] = str(e)
            rows.append(row)
            continue

        if not provider.supports_balance:
            row["reason"] = "провайдер не отдаёт баланс через API"
        elif not os.environ.get(spec["env"]):
            row["reason"] = "ключ не задан"
        else:
            try:
                row["balance"] = provider.balance()
            except Exception as e:                   # noqa: BLE001 - см. reason
                row["reason"] = str(e)
        rows.append(row)
    return rows


# --- жанр, язык и режим в панели ------------------------------------------

def genre_summary(project, knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Карточка жанра в том виде, в каком её показывает панель.

    Панель перестраивается по жанру: у познавательного нет персонажей, значит нет
    ни стадии, ни кнопки, ни строки в лестнице. Один источник правды — карточка.
    """
    from factory.genres import KNOWN_STAGES, GenreError, load_genre

    try:
        card = load_genre(knowledge_dir, project.genre)
    except GenreError as e:
        # Карточка недоступна — панель всё равно должна открыться и показать
        # проект: иначе одна ненайденная карточка прячет и очередь приёмки, и
        # бюджет. Проблему показываем строкой, а не отказом на весь обзор.
        return {"id": project.genre, "label": project.genre,
                "stages": list(KNOWN_STAGES), "lipsync": True,
                "has_characters": True, "narrator": False, "fact_check": "none", "requires_research": False,
                "captions": "shorts_only", "visual_modes": [project.visual_mode],
                "default_visual_mode": project.visual_mode, "problem": str(e)}

    return {"id": card["id"], "label": card["label"], "stages": card["stages"],
            "lipsync": card["lipsync"], "has_characters": card["has_characters"],
            "narrator": card["narrator"], "fact_check": card["fact_check"],
            "requires_research": bool(card.get("requires_research")),
            "captions": card["captions"], "visual_modes": card["visual_modes"],
            "default_visual_mode": card["default_visual_mode"]}


def set_project_settings(project_dir: Path, changes: dict,
                         knowledge_dir: Path | str = Path("knowledge")) -> dict:
    root = Path(project_dir)
    try:
        with Manifest(root / "manifest.json").edit() as live:
            data = _apply_settings(root / "project.json", changes, knowledge_dir,
                                   versioned=live.data.get("schema_version") == 2)
            live.stage_file(root / "project.json", _brief_bytes(data))
    except (OSError, ManifestError, ProjectError) as exc:
        raise WebappError(str(exc)) from None
    return {"language": data.get("language"), "visual_mode": data.get("visual_mode"),
            "autonomy": data.get("autonomy", "checkpoints"), "segment_seconds": data.get("segment_seconds"),
            "budget_usd": data.get("budget_usd"), "bypass_permission": data.get("bypass_permission", False),
            "fps": data.get("fps"), "num_frames": data.get("num_frames"), "resolution": data.get("resolution"),
            "warnings": _mode_warnings(root, changes.get("visual_mode"))}


def _brief_bytes(data: dict) -> bytes:
    return project_edit.json_bytes(data)


def _apply_settings(path: Path, changes: dict, knowledge_dir, *, versioned: bool = False) -> dict:
    """Записать в бриф язык и режим кадров.

    Правится ТОЧЕЧНО, поверх прочитанного файла: в project.json лежат тема,
    бюджет и модели, и переписать его целиком значило бы потерять всё, чего
    панель не знает.
    """
    from factory.project import LANGUAGES

    unknown = sorted(set(changes) - set(SETTABLE_FIELDS))
    if unknown:
        raise WebappError(
            f"панель не настраивает {unknown}; известны: {list(SETTABLE_FIELDS)}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WebappError(f"непригодный project.json: {e}") from None

    if "language" in changes:
        code = changes["language"]
        if code not in LANGUAGES:
            raise WebappError(
                f"неизвестный язык {code!r}; известны: {sorted(LANGUAGES)}")
        data["language"] = code

    if "visual_mode" in changes:
        mode = changes["visual_mode"]
        genre = data.get("genre") or load_project(path).genre
        from factory.genres import GenreError, load_genre
        try:
            card = load_genre(knowledge_dir, genre)
        except GenreError as e:
            raise WebappError(str(e)) from None
        if mode not in card["visual_modes"]:
            raise WebappError(
                f"режим {mode!r} не разрешён жанром {card['label']!r} "
                f"(разрешены: {card['visual_modes']})")
        data["visual_mode"] = mode

    if "autonomy" in changes:
        mode = changes["autonomy"]
        modes = (*AUTONOMY_MODES, "manual") if versioned or data.get("schema_version") == 2 else AUTONOMY_MODES
        if mode not in modes:
            raise WebappError(
                f"неизвестный режим {mode!r}; известны: {list(modes)}")
        data["autonomy"] = mode
        if mode != "full" and "bypass_permission" in data:
            data["bypass_permission"] = False

    if "bypass_permission" in changes:
        value = changes["bypass_permission"]
        if type(value) is not bool:
            raise WebappError("byPass permission должен быть true или false")
        if value and data.get("autonomy") != "full":
            raise WebappError("byPass permission доступен только в режиме full")
        data["bypass_permission"] = value

    if "segment_seconds" in changes:
        data["segment_seconds"] = _checked_segment_seconds(
            data, changes["segment_seconds"], knowledge_dir)

    if "resolution" in changes:
        value = changes["resolution"]
        version = data.get("schema_version", 1)
        if not valid_resolution(value, version):
            presets = ", ".join(resolution_presets(version))
            suffix = " или точный размер ШИРИНАxВЫСОТА" if version == 2 else ""
            raise WebappError(f"Укажите разрешение {presets}{suffix}")
        data["resolution"] = value
    for key in ("fps", "num_frames"):
        if key not in changes:
            continue
        if data.get("schema_version", 1) != 2:
            raise WebappError(f"{key} доступен в проекте формата 2")
        value = changes[key]
        if value is None:
            data.pop(key, None)
            continue
        if type(value) not in ((int, float) if key == "fps" else (int,)) or not math.isfinite(value) or value <= 0:
            raise WebappError(f"{key}: укажите положительное {'число' if key == 'fps' else 'целое число'}")
        data[key] = value

    if "episode_duration_sec" in changes:
        # Та же проверка, что в мастере нового проекта: длительность —
        # положительное целое до потолка. Из неё считается прогноз стоимости,
        # поэтому «полчаса строкой» здесь дороже опечатки в имени.
        data["episode_duration_sec"] = _positive_int(
            changes["episode_duration_sec"], "длительность серии",
            MAX_DURATION_SEC)

    if "budget_usd" in changes:
        limit = changes["budget_usd"]
        if limit is None or limit == "":
            data.pop("budget_usd", None)
        else:
            if type(limit) not in (int, float) or not math.isfinite(limit):
                raise WebappError(
                    f"потолок бюджета — число долларов, получено {limit!r}")
            if limit < 0 or limit == 0 and data.get("schema_version", 1) == 1:
                raise WebappError("потолок бюджета должен быть больше нуля")
            data["budget_usd"] = float(limit)

    return data


def _checked_segment_seconds(data: dict, value, knowledge_dir) -> int:
    """Длительность отрезка, которую видеомодель проекта действительно держит.

    Проверяется тем же `validate_video_model`, что стоит на платной стадии:
    панель, записавшая недостижимое число, оставила бы карточку формально
    открытой и недостижимой гейтом — ровно то, ради чего заведено само поле
    (сетки моделей режимами `quality_mode` не исчерпываются).
    """
    from factory.models import ModelError, find_card, validate_video_model

    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WebappError(
            f"длительность отрезка — целое число секунд, получено {value!r}")

    probe = dict(data)
    probe["segment_seconds"] = value
    try:
        project = _project_from_data(probe)
        if project.video_model == WAVESPEED_AUTO_MODELS["video"]:
            allowed = _auto_video_durations(knowledge_dir)
            if allowed and value not in allowed:
                raise WebappError(f"Автоподбор WaveSpeed поддерживает длительности {allowed}")
            return value
        if project.schema_version == 2 and (not project.video_model or project.video_provider == "wangp"):
            entry = project.models["video"] or {}
            caps = entry.get("capabilities", {}) if isinstance(entry, dict) else {}
            allowed = caps.get("allowed_durations") or []
            if allowed and value not in allowed:
                raise WebappError(f"видеомодель поддерживает длительности {allowed}")
            return value
        card = find_card(Path(knowledge_dir), project.video_model)
    except (ModelError, ProjectError, OSError, ValueError) as e:
        raise WebappError(str(e)) from None

    problems = validate_video_model(card, value, project.video_provider)
    if problems:
        raise WebappError("; ".join(problems))
    return value


def _project_from_data(data: dict):
    """Бриф как объект, не трогая файл на диске.

    Нужен, чтобы проверить ещё не записанное значение теми же правилами, что
    прочитают его потом. Пишем во временный файл, потому что `load_project` —
    единственное место, где бриф превращается в объект, и второй разбор тех же
    полей разошёлся бы с ним в первый же день.
    """
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "project.json"
        probe.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return load_project(probe)


def _mode_warnings(project_dir: Path, mode: str | None) -> list[str]:
    """Серии, чья написанная раскадровка противоречит выбранному режиму.

    Режим — свойство ПЛАНА (`shots.stills_mode`), поэтому смена флага сама по
    себе не отменяет отрезки: конвейер продолжит снимать их по написанному
    плану. Молча оставить это значит списать деньги за то, что человек только
    что выключил.
    """
    if mode is None:
        return []
    from factory.shots import ShotsError, load_shots, stills_mode

    warnings: list[str] = []
    for episode in sorted(p.name for p in
                          (project_dir / "episodes").glob("*")
                          if (p / "shots.json").exists()):
        try:
            shots = load_shots(project_dir / "episodes" / episode / "shots.json",
                               project_dir, episode)
        except (ShotsError, OSError, ValueError):
            continue
        written = "stills" if stills_mode(shots) else "video"
        if written != mode:
            warnings.append(
                f"{episode}: раскадровка написана в режиме {written!r} — "
                "режим сменится только после того, как этап storyboard "
                "перепишет план")
    return warnings


# --- создание проекта ------------------------------------------------------

def _default_models() -> dict:
    return unconfigured_models()

# Что мастер спрашивает и в каких границах. Числа — не вкус, а защита от опечатки
# в поле ввода: сезон из тысячи серий и ролик на сутки заказывают не мышкой.
MAX_DURATION_SEC = project_edit.MAX_DURATION_SEC


def new_project_options(knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Из чего человек выбирает в мастере: жанры, форматы, языки.

    Список жанров берётся из карточек, а не из литерала в панели: карточка —
    единственное место, где записано, какие жанры существуют.
    """
    from factory.genres import GenreError, all_genres

    try:
        cards = all_genres(knowledge_dir)
    except GenreError as e:
        raise WebappError(str(e)) from None

    return {
        "genres": [{"id": c["id"], "label": c["label"],
                    # `animated` панель спрашивает не из любопытства: от него
                    # зависит выведенный `type`, а от типа — обязательность
                    # аудитории в брифе. Поле приходит с сервера, чтобы правило
                    # не пришлось повторять в браузере второй раз.
                    "animated": bool(c["animated"]),
                    "has_characters": bool(c["has_characters"]),
                    "fact_check": c["fact_check"],
                    "visual_modes": list(c["visual_modes"]),
                    "default_visual_mode": c["default_visual_mode"]}
                   for c in cards],
        "formats": [{"id": fid, "label": label}
                    for fid, label in FORMAT_LABELS.items()],
        "languages": [{"id": code, "label": label}
                      for code, label in LANGUAGES.items()],
        "limits": {"episodes": project_edit.MAX_EPISODES, "duration_sec": MAX_DURATION_SEC},
        "models": _default_models(),
    }


def _positive_int(value, field: str, limit: int) -> int:
    try:
        return project_edit.positive_int(value, field, limit)
    except project_edit.BriefError as exc:
        raise WebappError(str(exc)) from None


def project_edit_form(projects_root: Path | str, name: str,
                      knowledge_dir: Path | str = Path("knowledge")) -> dict:
    try:
        return project_edit.edit_form(projects_root, name, knowledge_dir)
    except (OSError, ValueError, TypeError) as exc:
        raise WebappError(str(exc)) from None


def project_deletion_info(projects_root: Path | str, name: str, *, runner=None) -> dict:
    try:
        return project_edit.deletion_info(projects_root, name, task_busy=bool(runner and runner.is_project_running(name)))
    except (OSError, project_edit.BriefError) as exc:
        raise WebappError(str(exc)) from None


def edit_project(projects_root: Path | str, name: str, changes: dict, revision: str,
                 knowledge_dir: Path | str = Path("knowledge"), *,
                 confirm_archive: str | None = None, runner=None) -> dict:
    try:
        with _PRODUCTION_START, (runner.guard_change(name) if runner else nullcontext()):
            return project_edit.edit(projects_root, name, changes, revision, knowledge_dir,
                                     confirm_archive=confirm_archive)
    except ManifestConflict:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise WebappError(str(exc)) from None


def delete_project(projects_root: Path | str, name: str, *,
                   confirm: str = "", revision: str | None = None, runner=None) -> dict:
    try:
        with _PRODUCTION_START, (runner.guard_change(name) if runner else nullcontext()):
            return project_edit.delete(projects_root, name, confirm=confirm, revision=revision)
    except ManifestConflict:
        raise
    except (OSError, ValueError) as exc:
        raise WebappError(str(exc)) from None


def create_project(projects_root: Path | str, data: dict,
                   knowledge_dir: Path | str = Path("knowledge")) -> dict:
    try:
        return project_edit.create(projects_root, data, knowledge_dir)
    except ManifestConflict:
        raise
    except (OSError, ValueError) as exc:
        raise WebappError(str(exc)) from None


# --- модели по ролям -------------------------------------------------------

# Роли конвейера и то, чем каждая закрывается. Ключ — путь в `models` брифа,
# значение — какие карточки годятся и как роль называется человеку.
#
# Список закрытый и живёт здесь один раз: имя роли приходит из браузера и
# становится ключом в project.json. «Что угодно» в ключах брифа — не свобода,
# а способ получить проект, который не читается.
# Подсказки по моделям и уровням усилия Claude Code из `factory/project.py`.
TEXT_EFFORTS = project_text_efforts
TEXT_MODEL_ALIASES = project_text_aliases


def text_choice(project_dir: Path,
                knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Настройки проекта и подсказки для выбора модели и усилия Claude Code.

    Доступность движков и каталог моделей OpenRouter возвращает `text_engines`.
    """
    try:
        project = load_project(Path(project_dir) / "project.json")
    except (ProjectError, OSError, ValueError) as e:
        raise WebappError(str(e)) from None

    chosen = project.text_choice
    return {**chosen,
            "engines": list(TEXT_ENGINES),
            "models": list(TEXT_MODEL_ALIASES),
            "efforts": list(TEXT_EFFORTS)}


MODEL_ROLES: dict[str, dict] = {
    "image": {"label": "Кадры", "type": "image", "kind": None,
              "note": "по кадру на каждый план раскадровки"},
    "video": {"label": "Отрезки", "type": "video", "kind": None,
              "note": "оживляет кадр; в режиме «кадры» не используется"},
    "audio.tts": {"label": "Озвучка", "type": "audio", "kind": "tts",
                  "note": "реплики персонажей и диктора"},
    "audio.music": {"label": "Музыка", "type": "audio", "kind": "music",
                    "note": "подложка эпизода"},
    "audio.sfx": {"label": "Эффекты", "type": "audio", "kind": "sfx",
                  "note": "точечные звуки по плану"},
    "audio.foley": {"label": "Фоли", "type": "audio", "kind": "foley",
                    "note": "фактура из готового отрезка"},
    "audio.lipsync": {"label": "Липсинк", "type": "audio", "kind": "lipsync",
                      "note": "губы под уже записанную реплику"},
}


def _checked_text_choice(choice: dict) -> dict:
    """Проверить выбор движка перед записью в бриф."""
    if not isinstance(choice, dict):
        raise WebappError("выбор движка текста должен быть объектом")
    try:
        engine, model, effort = checked_text_choice(
            choice.get("engine"), choice.get("model"), choice.get("effort"))
    except ProjectError as error:
        raise WebappError(str(error)) from None
    return {"engine": engine or TEXT_ENGINES[0], "model": model, "effort": effort}


def _role_current(project, role: str) -> dict:
    """Что выбрано сейчас: модель, провайдер, тир. Пусто — роль не объявлена.

    Роль без записи в брифе — обычное состояние, а не ошибка: проект без звука
    валиден, эпизод просто собирается молча.
    """
    try:
        if role.startswith("audio."):
            kind = role.split(".", 1)[1]
            raw = (project.models.get("audio") or {}).get(kind)
            current = {"model": project.audio_model(kind), "provider": project.audio_provider(kind),
                       "tier": project.audio_tier(kind)}
        else:
            raw = project.models.get(role)
            current = {"model": getattr(project, f"{role}_model"), "provider": getattr(project, f"{role}_provider"),
                       "tier": getattr(project, f"{role}_tier")}
        if isinstance(raw, dict):
            current.update({key: raw[key] for key in ("version", "capabilities") if key in raw})
        return current
    except (ProjectError, KeyError, AttributeError):
        return {"model": None, "provider": None, "tier": None}


def _installed_wangp() -> list[dict]:
    from factory.providers.wangp import list_models, worker_status

    worker = worker_status()
    if worker.get("status") != "idle":
        if worker.get("status") == "busy":
            raise ProviderError("WanGP занят. Дождитесь завершения задания и обновите каталог")
        raise ProviderError(worker.get("error") or "Запустите WanGP и дождитесь готовности каталога")
    # Ответ живого процесса должен явно подтверждать готовность каждой модели.
    return [{**row, "available": row.get("available") is True} for row in list_models()]


def _wangp_worker_status() -> dict:
    from factory.production import _safe

    try:
        from factory.providers.wangp import worker_status

        return dict(worker_status())
    except _WANGP_CATALOG_ERRORS as error:
        return {"status": "unavailable", "error": _safe(error) or "Не удалось проверить состояние WanGP"}


def _wangp_catalog_error(error: Exception) -> str:
    from factory.production import _safe

    detail = _safe(error)
    return f"Не удалось открыть каталог WanGP. {detail}" if detail else "Не удалось открыть каталог WanGP"


def _wangp_catalog_key(worker: dict) -> tuple:
    settings = tuple(os.environ.get(key) for key in ("CONTENT_FACTORY_WANGP_ROOT", "CONTENT_FACTORY_WANGP_PYTHON",
                                                     "CONTENT_FACTORY_LORA_DIR"))
    root = settings[0]
    stamps = []
    if root:
        for name in ("wgp.py", "shared/api.py"):
            try:
                stat = (Path(root) / name).stat()
            except OSError:
                stamps.append(None)
            else:
                stamps.append((stat.st_mtime_ns, stat.st_size))
    return worker.get("version"), settings, tuple(stamps)


def _wangp_catalog_for_view(worker: dict) -> list[dict]:
    identity = _wangp_catalog_key(worker)
    session = worker.get("worker")
    with _WANGP_CATALOG_LOCK:
        last_session = _WANGP_CATALOG_CACHE.get("session")
        if (_WANGP_CATALOG_CACHE.get("identity") != identity
                or last_session and session and last_session != session):
            _WANGP_CATALOG_CACHE.clear()
        previous = _WANGP_CATALOG_CACHE.get("models")
    if worker.get("status") in {"stopped", "busy"} and previous is not None:
        worker["cached"] = True
        return previous
    if worker.get("status") != "idle":
        return []
    try:
        rows = _installed_wangp()
    except _WANGP_CATALOG_ERRORS as error:
        worker["catalog_error"] = _wangp_catalog_error(error)
        return []
    with _WANGP_CATALOG_LOCK:
        _WANGP_CATALOG_CACHE.update(identity=identity, session=session, models=deepcopy(rows))
    return rows


def _local_candidates(models: list[dict], role: str, project, *, cached: bool = False) -> list[dict]:
    from factory.production import _safe
    from factory.production_plan import _video_length

    catalog_role = role.removeprefix("audio.")
    result = []
    for model in models:
        roles = model.get("roles")
        if (not isinstance(roles, (list, tuple)) or catalog_role not in roles
                or model.get("provider", "wangp") != "wangp" or not isinstance(model.get("model"), str)
                or not model["model"]):
            continue
        caps = model.get("capabilities")
        caps = caps if isinstance(caps, dict) else {}
        compatibility = _video_length({}, project, caps)[-1] if role == "video" else []
        availability_status = model.get("availability_status")
        available = model.get("available")
        confirmed = model.get("available", True) is True and availability_status in (None, "available")
        reason = model.get("reason")
        reason = _safe(reason) if isinstance(reason, str) else ""
        if not confirmed and not reason:
            reason = "Локальная модель недоступна" if available is False else "Готовность модели не подтверждена"
        reasons = list(dict.fromkeys(problem.rstrip(".") for problem in [reason, *compatibility] if problem))
        result.append({"model": model["model"], "provider": "wangp", "name": model.get("name"),
                       "version": model.get("version"), "capabilities": caps,
                       "status": "local", "execution": "local", "compatible": not compatibility,
                       "selectable": confirmed and not compatibility and not cached,
                       "local_available": None if cached else available,
                       "availability_status": availability_status,
                       "price": 0.0, "price_unit": "запрос", "reason": ". ".join(reasons),
                       "start_end": caps.get("supports_end_frame"), "refs": caps.get("supports_refs")})
    return result


def _wavespeed_contract_for_project(card: dict, provider: str, project, tier: str | None = None):
    if provider != "wavespeed" or not card["providers"][provider].get("contract"):
        return None
    from factory.providers.wavespeed_contract import resolve_contract

    params = {"resolution": project.resolution, "aspect_ratio": project.aspect}
    if card["type"] == "video":
        params["duration"] = project.segment_seconds
    if tier is not None:
        params["tier"] = tier
    return resolve_contract(card, params)


def _card_price(card: dict, provider: str, project) -> tuple[float | None, str]:
    """Цена карточки под ЭТОТ проект и ЗА ЧТО она — числом и единицей.

    Считается тем же `estimate_media_cost`, что и смета: показать в выборе одно
    число, а в смете другое — значит выбрать модель по цене, которой нет.

    Единица обязательна, потому что у ролей она разная. У звука по секунде
    (`mirelo_sfx_16` — $0.01/с, замерено) панель спрашивала цену за НОЛЬ секунд
    и честно показывала «$0.0000»: бесплатной модели не бывает, и такое число
    читается как поломка. Длительности звука до плана нет — показываем цену
    секунды и так и подписываем.
    """
    from factory.models import ModelError, estimate_media_cost

    pv = (card.get("providers") or {}).get(provider) or {}
    tier = pv.get("default_tier")
    entry = (pv.get("tiers") or {}).get(tier, pv) if pv.get("tiers") else pv
    kind = card.get("type")

    if kind == "video":
        duration, unit = project.segment_seconds, "отрезок"
    elif kind == "image":
        duration, unit = 0, "кадр"
    elif entry.get("usd_per_sec", pv.get("usd_per_sec")) is not None:
        duration, unit = 1, "с"          # цена СЕКУНДЫ звука
    else:
        duration, unit = 0, "вызов"

    if kind == "image" and provider == "wavespeed" and pv.get("contract"):
        unit = "кадр без референсов"
    try:
        contract = _wavespeed_contract_for_project(card, provider, project, tier)
        if contract is not None:
            return float(contract.estimate()), unit
        return (estimate_media_cost(card, provider, project.resolution,
                                    duration, tier), unit)
    except (ProviderError, ModelError, KeyError, TypeError, ValueError):
        return (None, unit)


def _role_problems(card: dict, spec: dict, provider: str, project, tier: str | None = None) -> list[str]:
    """Что мешает взять эту карточку в эту роль. Пусто — можно.

    ЕДИНСТВЕННОЕ место, где этот вопрос решается: его зовёт и список выбора, и
    запись выбора в бриф. Две проверки разошлись бы ровно тем, что панель
    предлагает модель, а сохранение её отбивает (D-3 — та же болезнь).
    """
    from factory.models import (validate_audio_model, validate_image_model,
                                validate_video_model)

    if spec["type"] == "image":
        problems = validate_image_model(card, provider)
    elif spec["type"] == "video":
        problems = validate_video_model(card, project.segment_seconds, provider)
    else:
        problems = validate_audio_model(card, provider, spec["kind"])
    if not problems:
        try:
            _wavespeed_contract_for_project(card, provider, project, tier)
        except ProviderError as exc:
            problems.append(str(exc))
    return problems


def _one_row_per_model(candidates: list[dict], current: dict) -> list[dict]:
    """Одна строка на модель — у самого дешёвого провайдера.

    Один и тот же `vidu_q2_turbo` у двух провайдеров — это не два выбора, а два
    ценника на одну работу: дороже берут ровно тогда, когда не заметили дешевле.
    Поэтому провайдера выбирает цена, а не человек.

    Два исключения, оба про честность списка:
    - выбираемое бьёт дешёвое. Строка, которую гейт всё равно отобьёт (сетка
      длительностей, чужой провайдер), не должна прятать ту, на которой реально
      можно снимать;
    - ТЕКУЩИЙ выбор остаётся всегда, даже если он дороже: иначе выпадающий
      список показывал бы не то, что записано в брифе.
    """
    def rank(c: dict) -> tuple:
        # Цены нет (skeleton без провайдеров) — в конец: сравнивать нечего.
        return (not c["selectable"], c["price"] is None, c["price"] or 0.0,
                c["provider"] or "")

    best: dict[str, dict] = {}
    for c in candidates:
        chosen = best.get(c["model"])
        if chosen is None or rank(c) < rank(chosen):
            best[c["model"]] = c

    rows = list(best.values())
    picked = {(c["model"], c["provider"]) for c in rows}
    for c in candidates:
        if ((c["model"], c["provider"]) == (current.get("model"),
                                            current.get("provider"))
                and (c["model"], c["provider"]) not in picked):
            # Вторая строка той же модели бывает ровно одна и ровно поэтому:
            # так записано в брифе. Она себя и называет, иначе читалась бы как
            # тот самый дубль, ради которого список и схлопнули.
            rows.append({**c, "current": True})
    return rows


def model_roles(project_dir: Path,
                knowledge_dir: Path | str = Path("knowledge")) -> list[dict]:
    """Роли проекта с кандидатами: что стоит, что подтверждено, что нельзя.

    Карточка со `status: skeleton` ПОКАЗЫВАЕТСЯ, но не выбирается: спрятать её
    значило бы скрыть от человека, что модель существует и ждёт живой пробы, а
    разрешить — обойти гейт трат, который стоит именно на статусе.

    Роли, которых нет у жанра (липсинк там, где губ в кадре нет), не
    показываются вовсе — тем же ответом, что даёт лестница стадий.
    """
    project = _model_project(project_dir)
    installed = []
    if project.schema_version == 2:
        try:
            installed = _installed_wangp()
        except _WANGP_CATALOG_ERRORS:
            pass
    return _model_roles(project, Path(knowledge_dir), installed)


def _model_project(project_dir: Path):
    try:
        return load_project(Path(project_dir) / "project.json")
    except (ProjectError, OSError, ValueError) as error:
        raise WebappError(str(error)) from None


def _model_roles(project, knowledge_dir: Path, installed: list[dict], *, cached: bool = False) -> list[dict]:
    from factory.genres import stage_allowed
    from factory.models import all_cards

    try:
        card_of_genre = project.genre_card(knowledge_dir)
    except (ProjectError, OSError, ValueError) as error:
        raise WebappError(str(error)) from None

    cards = all_cards(knowledge_dir)
    wangp_supported = project.schema_version == 2
    rows = []
    for role, spec in MODEL_ROLES.items():
        if role == "audio.lipsync" and not stage_allowed(card_of_genre, "lipsync"):
            continue

        candidates = []
        if wangp_supported and role in WAVESPEED_AUTO_MODELS:
            candidates.append({
                "model": WAVESPEED_AUTO_MODELS[role], "provider": "wavespeed",
                "name": WAVESPEED_AUTO_LABEL, "status": "automatic", "automatic": True,
                "selectable": True, "price": None, "price_unit": "", "reason": "",
            })
        for card in cards:
            if card.get("type") != spec["type"]:
                continue
            if spec["kind"] and card.get("audio_kind") != spec["kind"]:
                continue
            status = str(card.get("status", "")).split("#")[0].strip()
            providers = sorted(card.get("providers") or {})
            if not providers:
                # У карточки, ждущей живой пробы, блоки `providers` закрыты
                # комментарием — правило CLAUDE.md; у исторических карточек их
                # нет вовсе. Пропустить такую значит скрыть, что модель
                # существует; поэтому она в списке одной строкой и с причиной.
                candidates.append({
                    "model": card["id"], "provider": None, "status": status,
                    "name": card.get("display_name") or card["id"],
                    "selectable": False, "price": None, "price_unit": "",
                    "native_audio": bool(card.get("native_audio")),
                    "reason": "в карточке не объявлен ни один провайдер — "
                              "брать нечего, пока не будет живой пробы",
                })
                continue
            for provider in providers:
                # Годность решает ТОТ ЖЕ валидатор, что и запись выбора, — и
                # статус карточки, и сетку длительностей этого проекта. Своей
                # проверки здесь нет: предложить в списке то, что запись потом
                # отобьёт, значит дать человеку выбрать несуществующее.
                problems = _role_problems(card, spec, provider, project)
                price, price_unit = _card_price(card, provider, project)
                entry = card["providers"][provider]
                candidates.append({
                    "model": card["id"],
                    "provider": provider,
                    "name": card.get("display_name") or card["id"],
                    "status": status,
                    "selectable": not problems,
                    "price": price,
                    "price_unit": price_unit,
                    # У видеомодели со своим звуком отрезок приходит с готовой
                    # дорожкой. Панель это показывает, потому что от этого
                    # зависит, нужен ли фоли отдельной генерацией.
                    "native_audio": bool(card.get("native_audio")),
                    # Стык кадров (end_frame) — НЕ условие выбора: он
                    # необязателен с 2026-09-03. Но раскадровка, где стыки
                    # есть, на такой модели откажет гейтом платной стадии,
                    # поэтому панель говорит об этом заранее, а не молчит.
                    # Референсы — то же самое у кадров. Вопрос, которого у роли
                    # нет, остаётся None: «нет стыка кадров» на модели картинок
                    # значило бы ровно ничего.
                    "start_end": (
                        bool(entry.get("supports_start_end"))
                        if spec["type"] == "video" else None),
                    "refs": (entry.get("supports_refs", card.get("supports_refs")) is not False
                             if spec["type"] == "image" else None),
                    "reason": "; ".join(problems),
                })

        current = _role_current(project, role)
        if wangp_supported:
            candidates.extend(_local_candidates(installed, role, project, cached=cached))
            key = (current["model"], current["provider"])
            if (current["model"] and current["provider"] in {"wangp", "voicestudio"}
                    and not any((c["model"], c["provider"]) == key for c in candidates)):
                candidates.append({**current, "status": "local", "execution": "local", "price": 0.0,
                                   "price_unit": "запрос", "selectable": False,
                                   "reason": "Нет подтверждения этой версии в локальном каталоге"})
        else:
            candidates = _one_row_per_model(candidates, current)
        rows.append({
            "role": role, "label": spec["label"], "note": spec["note"],
            "wangp_supported": wangp_supported,
            "current": current,
            "candidates": sorted(candidates,
                                 key=lambda c: (not c.get("automatic"), c["model"], c["provider"] or "")),
        })
    return rows


def set_project_models(project_dir: Path, changes: dict,
                       knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Записать выбор моделей в бриф. Гейты — те же, что у платных стадий.

    Проверяем ДО записи: карточка существует, объявлена у выбранного провайдера,
    не `skeleton`, а для видео — ещё и держит длительность отрезка этого проекта.
    Записать негодную модель значит отложить отказ до момента, когда человек уже
    нажал «снимать».
    """
    if not isinstance(changes, dict):
        raise WebappError("выбор моделей должен быть объектом")
    project_dir = Path(project_dir)
    path = project_dir / "project.json"
    try:
        with Manifest(project_dir / "manifest.json").edit() as live:
            project = load_project(path)
            data = _apply_models(project, changes, knowledge_dir)
            _project_from_data(data)
            live.stage_file(path, _brief_bytes(data))
    except (OSError, ManifestError, ProjectError) as exc:
        raise WebappError(str(exc)) from None
    return {"models": data["models"]}


def _apply_models(project, changes: dict, knowledge_dir) -> dict:
    from factory.genres import stage_allowed
    from factory.models import all_cards

    data = project.raw
    models = data.setdefault("models", {})
    text = changes.get("text")
    if text is not None:
        models["text"] = _checked_text_choice(text)
    installed = None
    cards = all_cards(Path(knowledge_dir)) if any(role != "text" for role in changes) else []

    for role, choice in changes.items():
        if role == "text":
            continue
        if role not in MODEL_ROLES:
            raise WebappError(
                f"неизвестная роль {role!r}; известны {sorted(MODEL_ROLES)}")
        if not isinstance(choice, dict):
            raise WebappError(f"{role}: ждали объект с полями model и provider")
        model = str(choice.get("model") or "").strip()
        provider = str(choice.get("provider") or "").strip()
        tier = choice.get("tier") or None
        if provider == "wangp" and project.schema_version != 2:
            raise WebappError("Переведите проект в формат версии 2, чтобы выбрать WanGP")
        if not provider or not model and project.schema_version == 1:
            raise WebappError(f"{role}: нужны и model, и provider")
        entry: dict = {"model": model or None, "provider": provider}
        if tier:
            entry["tier"] = str(tier)
        if model in WAVESPEED_AUTO_MODELS.values():
            validate_wavespeed_auto_model(role, entry, project.schema_version)
        elif model and provider == "wangp":
            if role == "audio.lipsync" and not stage_allowed(project.genre_card(knowledge_dir), "lipsync"):
                raise WebappError("Липсинк недоступен для жанра проекта")
            if installed is None:
                try:
                    installed = _installed_wangp()
                except _WANGP_CATALOG_ERRORS as error:
                    raise WebappError(_wangp_catalog_error(error)) from None
            candidate = next((row for row in _local_candidates(installed, role, project) if row["model"] == model), None)
            if candidate is None or not candidate["selectable"]:
                raise WebappError(f"{role}: {candidate['reason'] if candidate else 'модели нет в локальном каталоге WanGP'}")
            entry.update(version=candidate["version"], capabilities=candidate["capabilities"])
        elif model and provider == "voicestudio":
            raise WebappError("Движок VoiceStudio выбирается отдельно в профиле говорящего")
        elif model:
            card = next((card for card in cards if card["id"] == model and provider in (card.get("providers") or {})), None)
            if card is None:
                raise WebappError(f"{role}: нет выбранной пары {provider}/{model}")
            if problems := _role_problems(card, MODEL_ROLES[role], provider, project, entry.get("tier")):
                raise WebappError(f"{role}: " + "; ".join(problems))
        if role.startswith("audio."):
            models.setdefault("audio", {})[role.split(".", 1)[1]] = entry
        else:
            models[role] = entry

    return data


# --- окружение -------------------------------------------------------------

def environment_state(repo_root: Path | str = Path(".")) -> list[dict]:
    """Чего не хватает на машине — для баннера в панели.

    Список и формулировки живут в `factory/environment.py`, здесь только
    доставка: панель обязана говорить то же, что скажет `render.py`, отказываясь
    собирать эпизод.
    """
    from factory import environment

    return environment.check(repo_root)


# --- микшер ----------------------------------------------------------------

def mixer(project_dir: Path) -> dict:
    """Что сейчас в микшере проекта: дорожки, герои, дакинг, мастеринг.

    Значения и их дефолты живут в `montage.mix_settings` — там же, откуда их
    берёт монтажный лист. Панель не держит своей копии: сведение, которое
    человек видит, и сведение, которое уезжает в рендер, обязаны быть одним.

    Герои берутся из сценариев серий: микшеру нужен состав, а состав объявлен
    во frontmatter сценария и больше нигде.
    """
    from factory import montage
    from factory.preprod import episode_cast

    project_dir = Path(project_dir)
    try:
        project = load_project(project_dir / "project.json")
        settings = montage.mix_settings(project)
    except (ProjectError, montage.MontageError, OSError, ValueError) as e:
        raise WebappError(str(e)) from None

    cast: list[str] = []
    for episode in episode_ids(project_dir):
        for name in episode_cast(project_dir, episode):
            if name not in cast:
                cast.append(name)

    return {
        "tracks": [{"id": track, "label": montage.TRACK_LABELS[track],
                    "volume": settings["volumes"][track],
                    "default": montage.DEFAULT_VOLUMES[track],
                    "muted": track in settings["muted"]}
                   for track in montage.TRACKS],
        "speakers": [{"name": name,
                      "gain": settings["speakers"].get(name, 1.0)}
                     for name in cast],
        "duck": settings["duck"],
        "target_lufs": settings["target_lufs"],
        "max_volume": montage.MAX_VOLUME,
    }


def set_mixer(project_dir: Path, changes: dict) -> dict:
    """Записать микшер в бриф. Проверяет ТОТ ЖЕ `mix_settings`, что и рендер.

    Своей валидации здесь нет: разойдись она с монтажной — панель приняла бы
    значение, на котором рендер откажет.
    """
    from factory import montage

    project_dir = Path(project_dir)
    path = project_dir / "project.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WebappError(f"project.json не читается: {e}") from None

    block = dict(data.get("mix") or {})
    if "volumes" in changes:
        volumes = dict(block.get("volumes") or {})
        volumes.update(changes["volumes"] or {})
        block["volumes"] = volumes
    if "muted" in changes:
        block["muted"] = changes["muted"] or []
    if "speakers" in changes:
        speakers = dict(block.get("speakers") or {})
        speakers.update(changes["speakers"] or {})
        block["speakers"] = speakers
    if "duck" in changes:
        duck = dict(block.get("duck") or {})
        duck.update(changes["duck"] or {})
        block["duck"] = duck
    if "target_lufs" in changes:
        block["target_lufs"] = changes["target_lufs"]

    data["mix"] = block
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    try:
        montage.mix_settings(load_project(tmp))
    except (ProjectError, montage.MontageError, OSError, ValueError) as e:
        tmp.unlink(missing_ok=True)
        raise WebappError(str(e)) from None
    tmp.replace(path)
    return mixer(project_dir)


# --- кастинг голосов -------------------------------------------------------

# Модель речи, чьи голоса показывает панель. Пока она одна: у ElevenLabs и Qwen
# свои наборы, и общий список предлагал бы голос, которого у выбранной модели
# нет. Когда моделей станет две, имя придёт из project.json.
VOICE_MODEL = "gemini_2_5_pro_tts"


def voice_catalog(language: str = "ru",
                  knowledge_dir: Path | str = Path("knowledge")) -> dict:
    """Голоса всех моделей речи — деревом: модель, пол, голос.

    Моделей может стать несколько (у каждого провайдера свой набор), поэтому
    ответ — СПИСОК моделей, а не одна. Список берётся из карточек голосов:
    добавить провайдера значит положить рядом ещё одну карточку, а не править
    панель.

    Пол — из карточки голосов, а не из имени пресета: имена о тембре не говорят
    ничего. Голоса без описания (у `Algieba` его нет в исходной карте) не
    прячутся, а идут отдельной группой: выбрать вслепую нечего, но и делать вид,
    что пресета не существует, нельзя.

    Описания в ответ не кладутся: в списке человек ориентируется по маркерам, а
    решает всё равно прослушиванием.
    """
    from factory import voices

    if language not in voices.SAMPLE_TEXT:
        raise WebappError(
            f"неизвестный язык проб {language!r}; "
            f"известны {sorted(voices.SAMPLE_TEXT)}")

    models = []
    for model in voices.available_models(knowledge_dir):
        try:
            rows = voices.catalog(knowledge_dir, model, language)
        except voices.VoicesError as e:
            raise WebappError(str(e)) from None

        groups: dict[str, list[dict]] = {"female": [], "male": [], "unknown": []}
        for row in rows:
            groups[row["gender"]].append({
                "preset": row["preset"],
                "markers": row["markers"],
                "sample": row["sample"],
                "sample_url": (f"/voice-sample/{model}/{language}/"
                               f"{row['preset']}.mp3") if row["sample"] else None,
            })
        models.append({
            "id": model,
            "label": voices.model_label(knowledge_dir, model),
            "groups": [{"id": gid, "label": voices.GENDER_LABELS[gid],
                        "voices": groups[gid]}
                       for gid in ("female", "male", "unknown") if groups[gid]],
            "missing": sum(1 for row in rows if not row["sample"]),
            "total": len(rows),
        })

    return {
        "language": language,
        "phrase": voices.SAMPLE_TEXT[language],
        "models": models,
        "missing": sum(m["missing"] for m in models),
        "total": sum(m["total"] for m in models),
    }


def voice_sample_file(model: str, language: str, preset: str,
                      knowledge_dir: Path | str = Path("knowledge")) -> Path:
    """Файл пробы для отдачи по HTTP. Все три имени приходят из URL."""
    from factory import voices

    if not all(is_safe_name(part) for part in (model, language, preset)):
        raise WebappError("недопустимое имя модели, языка или пресета")
    path = voices.sample_path(knowledge_dir, model, language, preset)
    root = Path(knowledge_dir)
    if not inside(root, path):
        raise WebappError(f"путь вне {root}")
    if not path.is_file():
        raise WebappError(f"пробы {preset} на языке {language} ещё нет")
    return path.resolve()


def run_voice_samples(runner, language: str = "ru", model: str = VOICE_MODEL,
                      voices_wanted: list[str] | None = None) -> dict:
    """Снять недостающие пробы — тем же CLI, каким их снимает человек.

    Задача сервера, а не вкладки: тридцать генераций идут минутами, и закрытая
    вкладка не должна обрывать оплаченную работу. Логику гейта трат и сметы
    панель не дублирует — она внутри `voice_samples.py`.
    """
    from factory import voices as voices_mod

    if language not in voices_mod.SAMPLE_TEXT:
        raise WebappError(f"неизвестный язык проб {language!r}")
    # Имя модели приходит из браузера и становится аргументом команды: список
    # закрытый, и берётся он из карточек — там же, где панель взяла его для
    # показа. Второго списка моделей речи не заводить.
    known = voices_mod.available_models(Path("knowledge"))
    if model not in known:
        raise WebappError(
            f"неизвестная модель голосов {model!r}; известны {known}")

    scripts_dir = Path(__file__).resolve().parent.parent
    cmd = [sys.executable, str(scripts_dir / "voice_samples.py"),
           "--model", model, "--language", language]
    for preset in voices_wanted or []:
        if not is_safe_name(preset):
            raise WebappError(f"недопустимое имя пресета {preset!r}")
        cmd += ["--voice", preset]

    try:
        return runner.start(cmd, {"kind": "voices", "project": None,
                                  "episode": None, "stage": "voice_samples"})
    except TaskBusyError as e:
        raise WebappError(str(e)) from None


# --- текстовые стадии ------------------------------------------------------

def text_stages(project_dir: Path,
                knowledge_dir: Path | str = Path("knowledge"), *,
                fact_check: dict | None = None) -> list[dict]:
    """Текстовые стадии, которые есть у жанра этого проекта.

    Панель не показывает кнопку того, чего в жанре не существует: у
    познавательного нет персонажей, и кнопка «Персонажи» была бы обещанием,
    которое гейт немедленно нарушит.
    """
    from factory.genres import GenreError, load_genre, stage_allowed
    from factory.text.stages import STAGES

    try:
        project = load_project(Path(project_dir) / "project.json")
        card = load_genre(knowledge_dir, project.genre)
    except (ProjectError, GenreError, OSError, ValueError) as e:
        raise WebappError(str(e)) from None

    requires_check = card.get("fact_check") == "required"
    if requires_check and fact_check is None:
        from factory.text.factcheck import availability

        ok, reason = availability()
        fact_check = {"available": ok, "reason": reason}

    rows = []
    for stage in STAGES.values():
        if stage.pipeline_stage and not stage_allowed(card, stage.pipeline_stage):
            continue
        # Проверка фактов существует ровно там, где жанр её объявил. Показать
        # её мультфильму значило бы предложить работу, которой нет; спрятать у
        # познавательного — пообещать одобрение, которое гейт не даст.
        if stage.requires_fact_check and not requires_check:
            continue
        # Причина недоступности приходит вместе со стадией, а не считается в
        # браузере: ответ на «почему нельзя» в продукте один, и формулирует его
        # тот же код, что отбивает запуск.
        blocked = fact_check["reason"] if stage.requires_fact_check and fact_check else ""
        rows.append({"id": stage.id, "label": stage.label,
                     "interactive": stage.interactive,
                     "blocked": blocked,
                     "outputs": list(stage.outputs)})
    return rows


def text_engines() -> dict:
    """Чем можно писать тексты на этой машине и какие модели предложить."""
    from factory.text import catalog
    from factory.text.codex_models import codex_models
    from factory.text.factcheck import availability

    models: list[dict] = []
    problem = ""
    try:
        models = catalog.text_models()
    except catalog.CatalogError as e:
        problem = str(e)

    engines = text_engine.engine_states()
    can_check, why_not = availability(states=engines)
    return {"engines": engines, "models": models, "codex_models": codex_models(), "problem": problem,
            "fact_check": {"available": can_check, "reason": why_not}}


def run_text_stage(project_dir: Path, stage_id: str, *, request: str = "",
                   episode: str | None = None, model: str | None = None,
                   engine: str | None = None, effort: str | None = None,
                   codex_override: bool = False,
                   repo_root: Path | str = Path(".")) -> dict:
    """Провести текстовую стадию: собрать промпт, спросить модель, записать файлы.

    Питч ничего не записывает: это разговор, и пока человек не выбрал вариант,
    записывать нечего. Остальные стадии пишут только в объявленные выходы.
    """
    from factory.text import factcheck as factcheck_mod
    from factory.text import stages as text_stages_mod
    from factory.text.engine import TextEngineError

    try:
        project = load_project(Path(project_dir) / "project.json")
        choice = checked_fact_check_choice if stage_id == FACT_CHECK_STAGE else checked_text_choice
        engine, model, effort = choice(
            engine, model, effort, project=project, codex_override=codex_override)
    except (OSError, ValueError) as exc:
        raise WebappError(str(exc)) from None

    if stage_id == FACT_CHECK_STAGE:
        if not episode:
            raise WebappError("проверка фактов идёт по серии: выбери серию")
        try:
            chosen = text_engine.pick_engine(engine)
            result = factcheck_mod.run(project_dir, repo_root, episode,
                                       engine=chosen, model=model, effort=effort)
        except (TextEngineError, factcheck_mod.FactCheckError) as e:
            raise WebappError(str(e)) from None
        return {"stage": stage_id, "engine": chosen.name, "model": model,
                "judge": result["judge"], "judge_model": result["judge_model"],
                "answer": result["answer"], "written": result["written"],
                "verdict": result["verdict"]}

    try:
        expected = (text_stages_mod.stage_versions(project_dir, stage_id, episode)
                    if project.schema_version == 2 else None)
        prompt = text_stages_mod.build_prompt(
            stage_id, project_dir, repo_root, request=request, episode=episode)
        if expected is not None:
            text_stages_mod.check_stage_versions(project_dir, expected)
    except (OSError, ManifestError, text_stages_mod.StageError) as e:
        raise WebappError(str(e)) from None

    try:
        chosen = text_engine.pick_engine(engine)
        answer = text_stages_mod.ask(chosen, prompt.system, prompt.user,
                                     project_dir=project_dir, stage_id=stage_id,
                                     episode=episode, model=model, effort=effort)
    except TextEngineError as e:
        raise WebappError(str(e)) from None

    written: list[str] = []
    try:
        if prompt.stage.outputs:
            files = text_stages_mod.parse_files(answer)
            written = text_stages_mod.write_files(
                stage_id, project_dir, files, episode=episode, expected=expected)
        elif expected is not None:
            text_stages_mod.check_stage_versions(project_dir, expected)
    except (OSError, ManifestError, text_stages_mod.StageError) as e:
        raise WebappError(str(e)) from None

    return {"stage": stage_id, "engine": chosen.name, "model": model,
            "answer": answer, "written": written}


def run_text_task(runner, projects_root: Path, project: str, stage_id: str, *,
                  request: str = "", episode: str | None = None,
                  model: str | None = None, engine: str | None = None,
                  effort: str | None = None, codex_override: bool = False,
                  autonomous: bool = False,
                  repo_root: Path | str = Path(".")) -> dict:
    """Текстовая стадия как долгая задача сервера.

    Задача может идти несколько минут и продолжится после закрытия вкладки.
    """
    if not isinstance(stage_id, str) or stage_id not in TEXT_RUNNABLE:
        raise WebappError(
            f"неизвестная текстовая стадия {stage_id!r}; "
            f"известны: {sorted(TEXT_RUNNABLE)}")
    if not isinstance(project, str) or not is_safe_name(project) or (
            episode is not None and (not isinstance(episode, str) or episode and not is_safe_name(episode))):
        raise WebappError("недопустимое имя проекта или серии")
    if not isinstance(request, str):
        raise WebappError("запрос к текстовой стадии должен быть строкой")

    project_dir = Path(projects_root) / project
    if not (project_dir / "project.json").is_file():
        raise WebappError(f"нет {project_dir / 'project.json'}")
    try:
        brief = load_project(project_dir / "project.json")
        if stage_id == FACT_CHECK_STAGE:
            engine, model, effort = checked_fact_check_choice(
                engine, model, effort, project=brief, codex_override=codex_override)
            blockers, _ = stage_problems(project_dir, stage_id, episode)
            if blockers:
                raise WebappError(". ".join(blockers))
        else:
            checked_text_choice(engine, model, effort, project=brief, codex_override=codex_override)
    except (OSError, ValueError) as error:
        raise WebappError(str(error)) from None

    scripts_dir = Path(__file__).resolve().parent.parent
    cmd = [sys.executable, str(scripts_dir / "text_stage.py"),
           "--project", str(project_dir), "--stage", stage_id]
    if episode:
        cmd += ["--episode", episode]
    if model:
        cmd += ["--model", model]
    if engine:
        cmd += ["--engine", engine]
    if effort:
        cmd += ["--effort", effort]
    if codex_override:
        cmd.append("--codex-override")
    if request.strip():
        cmd += ["--request", request.strip()]
    if autonomous:
        cmd.append("--autonomous")

    try:
        return runner.start(cmd, {"kind": "text", "project": project,
                                  "autonomous": autonomous,
                                  "episode": episode, "stage": stage_id})
    except TaskBusyError as e:
        raise WebappError(str(e)) from None


def reference_action(runner, project_dir: Path, payload: dict) -> dict:
    """Мутации одного набора визуальных референсов."""
    action = payload.get("action")
    ref_id = payload.get("id")
    revision = payload.get("revision")
    if action == "delete":
        references.delete_reference(project_dir, ref_id, revision)
        return {"deleted": True}
    if action == "remove_file":
        return {"reference": references.remove_file(project_dir, ref_id, revision, payload.get("index"))}
    if action == "update":
        changes = {key: payload[key] for key in ("instructions", "enabled", "episode") if key in payload}
        if not changes:
            raise WebappError("Укажите изменившиеся поля референса.")
        if "instructions" in changes and not isinstance(changes["instructions"], str):
            raise WebappError("Инструкции должны быть строкой.")
        if "enabled" in changes and type(changes["enabled"]) is not bool:
            raise WebappError("Для активности референса укажите true или false.")
        return {"reference": references.update_reference(project_dir, ref_id, revision, **changes)}
    if action == "analyze":
        return {"task": run_reference_task(
            runner, project_dir, ref_id, revision, prompt=payload.get("prompt", ""),
            episode=payload.get("episode"), engine=payload.get("engine"),
            model=payload.get("model"), effort=payload.get("effort"),
            codex_override=payload.get("codex_override", False))}
    raise WebappError("Неизвестное действие с референсом.")


def run_reference_task(runner, project_dir: Path, ref_id: str, revision: int, *,
                       prompt: str = "", episode: str | None = None,
                       engine: str | None = None, model: str | None = None,
                       effort: str | None = None, codex_override: bool = False) -> dict:
    """Сохранить инструкции только при успешном и не отменённом разборе."""
    from factory.text.references import prepare_analysis

    try:
        prepared = prepare_analysis(
            project_dir, ref_id, revision, prompt=prompt, episode=episode, engine=engine,
            model=model, effort=effort, codex_override=codex_override, inherit_brief=True)
    except (OSError, text_engine.TextEngineError) as error:
        raise WebappError(str(error)) from None

    started = False
    work = None
    try:
        work = tempfile.TemporaryDirectory(prefix="factory-reference-analysis-")
        directory = Path(work.name).resolve()
        if inside(project_dir, directory):
            raise WebappError("Для разбора нужен временный каталог вне проекта.")
        prompt_file = directory / "prompt.txt"
        result_file = directory / "result.txt"
        prompt_file.write_bytes(prepared.prompt.encode("utf-8"))
        script = Path(__file__).resolve().parents[1] / "analyze_references.py"
        cmd = [sys.executable, str(script), "--project", str(project_dir),
               "--id", ref_id, "--revision", str(revision), "--engine", prepared.engine_name,
               "--prompt-file", str(prompt_file), "--result-file", str(result_file)]
        for flag, value in (("episode", prepared.episode), ("model", prepared.model), ("effort", prepared.effort)):
            if value is not None:
                cmd.append(f"--{flag}={value}")
        if codex_override:
            cmd.append("--codex-override")

        def finalize(success: bool) -> str | None:
            try:
                try:
                    if not success:
                        return None
                    instructions = result_file.read_bytes().decode("utf-8")
                finally:
                    work.cleanup()
                prepared.save(instructions)
            except references.ReferenceError as error:
                return str(error)
            except (OSError, UnicodeError):
                return "Не удалось получить или сохранить инструкции референса."
            return None

        task = runner.start(cmd, {"kind": "references", "stage": "references",
                                  "project": project_dir.name, "episode": prepared.episode,
                                  "reference_id": ref_id, "autonomous": False},
                            finalize=finalize)
        started = True
        return task
    except OSError:
        raise WebappError("Не удалось запустить разбор референса.") from None
    finally:
        if not started and work is not None:
            work.cleanup()
