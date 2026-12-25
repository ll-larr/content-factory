"""Смета остатка работ по эпизоду — числами, а не печатью.

Раньше расчёт жил внутри `factory.py estimate` и сразу печатался. Панели нужны
те же числа, и единственный способ не завести вторую, слегка иную смету — вынести
расчёт сюда. CLI стал печаталкой поверх этой функции.

Смета складывает то, что ЕЩЁ предстоит: сгенерированное и принятое не считается,
платить второй раз за принятый кадр не придётся.
"""
from __future__ import annotations

from pathlib import Path

from factory import production, takes
from factory.audio_plan import load_audio_plan
from factory.manifest import Manifest, ManifestError
from factory.models import ModelError, all_cards
from factory.preprod import episode_ref_ids
from factory.project import ProjectError, WAVESPEED_AUTO_MODELS, load_project
from factory.providers import get_provider
from factory.providers.base import ProviderError
from factory.providers.wavespeed import WaveSpeedProvider
from factory.scene_models import choose_scene_model, with_pending_media
from factory.shots import ShotsError, load_shots, stills_mode

KNOWLEDGE_DIR = Path("knowledge")

# Статусы, за которые платить больше не нужно. `generated` тоже здесь: работа
# сделана и ждёт человека, а не машину.
PAID_FOR = {"done", "accepted_with_notes", "generated"}


class EstimateError(ValueError):
    """Смету не посчитать: негодные входные данные эпизода."""


# --- прогноз до раскадровки ------------------------------------------------
#
# Смета выше считает ФАКТ: сколько единиц в плане и почём. Прогноз отвечает на
# другой вопрос — «во сколько обойдётся готовое видео», — и задают его ДО того,
# как план написан. Считать его можно, потому что всё нужное в брифе уже есть:
# длительность серии, число серий, длительность отрезка и выбранные модели.
#
# Числа ниже — ДОПУЩЕНИЯ ПЛАНИРОВЩИКА, а не замеры, и они называются человеку
# вслух (`assumptions` в ответе). Врать точностью тут хуже, чем не отвечать:
# прогноз — нижняя граница, «от ~$X», и по ходу он растёт.

# Сколько держится кадр в режиме stills. Настоящую длительность задаёт реплика,
# к нему привязанная, и меряет её монтаж; здесь — оценка сверху по числу
# кадров, то есть снизу по цене.
FORECAST_STILL_SECONDS = 20

# Средняя длина реплики диктора. TTS платится ЗА ВЫЗОВ, поэтому цена зависит от
# числа реплик, а не от секунд: реплика в 12 секунд — обычная фраза-другая.
FORECAST_LINE_SECONDS = 12


def forecast(project_dir: Path | str,
             knowledge_dir: Path | str = KNOWLEDGE_DIR, *,
             episode_count: int | None = None) -> dict:
    """Прогноз по брифу на весь проект или только на серии без плана.

    Возвращает ту же форму, что и `episode_estimate`, плюс `assumptions`:
    строки о том, из чего собран расчёт. Музыка, эффекты и фоли в прогноз НЕ
    входят — их в плане может не быть вовсе, и включать их в нижнюю границу
    значило бы завысить её.
    """
    project_dir = Path(project_dir)
    try:
        project = load_project(project_dir / "project.json")
    except (ProjectError, OSError, ValueError) as e:
        raise EstimateError(f"непригодный project.json: {e}") from None

    episodes = (int(project.raw.get("episodes") or 1)
                if episode_count is None else episode_count)
    seconds = project.raw.get("episode_duration_sec") or project.raw.get("duration_sec")
    if not seconds:
        raise EstimateError(
            "в брифе нет длительности серии — прогнозировать нечего")
    seconds = int(seconds)

    stills = project.visual_mode == "stills"
    rows: list[dict] = []
    problems: list[str] = []
    assumptions = [
        f"{episodes} × {seconds} с из брифа",
        f"реплика диктора ≈ {FORECAST_LINE_SECONDS} с (TTS платится за вызов)",
    ]

    if stills:
        frames = _ceil_div(seconds, FORECAST_STILL_SECONDS) * episodes
        segments = 0
        assumptions.append(f"кадр держится ≈ {FORECAST_STILL_SECONDS} с")
    else:
        segments = _ceil_div(seconds, project.segment_seconds) * episodes
        # По кадру на отрезок: отрезку нужен стартовый кадр, а стык планов
        # делает монтаж (`end_frame` по умолчанию не ставится).
        frames = segments
        assumptions.append(
            f"отрезок {project.segment_seconds} с, по кадру на отрезок")

    if frames:
        _forecast_visual(rows, problems, assumptions, project, knowledge_dir, "image", "storyboard", frames)
    if segments:
        _forecast_visual(rows, problems, assumptions, project, knowledge_dir, "video", "segments", segments)

    lines = _ceil_div(seconds, FORECAST_LINE_SECONDS) * episodes
    _add_row(rows, problems, "voice_lines", lines, lambda: _unit(
        project.audio_provider("tts"), project.audio_model("tts"), knowledge_dir,
        {"tier": project.audio_tier("tts"), "duration": 0}))

    return {"rows": rows, "total": sum(r["cost"] for r in rows),
            "problems": problems, "assumptions": assumptions,
            "episodes": episodes}


def _ceil_div(value: int, by: int) -> int:
    return -(-int(value) // int(by))


def _unit(provider_name: str, model: str, knowledge_dir, params: dict) -> float:
    if not model:
        raise EstimateError("выберите модель для оценки")
    return get_provider(provider_name, knowledge_dir).estimate(model, params)


def _forecast_visual(rows, problems, assumptions, project, knowledge_dir, role, stage, count) -> None:
    model = getattr(project, f"{role}_model")
    provider = getattr(project, f"{role}_provider")
    params = {"resolution": project.resolution, "tier": getattr(project, f"{role}_tier")}
    if role == "video":
        params["duration"] = project.segment_seconds
    if model != WAVESPEED_AUTO_MODELS[role]:
        _add_row(rows, problems, stage, count, lambda: _unit(provider, model, knowledge_dir, params))
        return

    cards = {card["id"]: card for card in all_cards(Path(knowledge_dir))
             if "wavespeed" in (card.get("providers") or {})}
    params["aspect_ratio"] = project.aspect
    if role == "video":
        params = with_pending_media(params, {"start_frame": ["forecast"]})
    selection = choose_scene_model(WaveSpeedProvider(knowledge_dir), lambda _, name: cards.get(name, {}),
                                   role, project, params)
    if selection.card is None:
        problems.append(f"{stage}: {selection.problem}")
        return
    model = selection.card["id"]
    label = selection.card.get("display_name") or model
    stage_label = "кадров" if role == "image" else "отрезков"
    assumptions.append(f"Для прогноза {stage_label} использована {label}. Автоподбор уточнит модель по каждой сцене.")
    _add_row(rows, problems, stage, count, lambda: _unit(provider, model, knowledge_dir, params))
    if rows and rows[-1]["stage"] == stage:
        rows[-1].update(provider=provider, model=model)


def _add_row(rows: list[dict], problems: list[str], stage: str, count: int,
             unit) -> None:
    """Строка прогноза; несчитаемая роль уходит в problems, а не роняет ответ.

    Ровно та же дисциплина, что и в смете: человек должен увидеть и цену
    известного, и список неизвестного.
    """
    try:
        rows.append({"stage": stage, "count": count, "cost": count * unit()})
    except (ProjectError, ModelError, ProviderError, ValueError) as e:
        problems.append(f"{stage}: {e}")


def episode_estimate(project_dir: Path | str, episode: str,
                     knowledge_dir: Path | str = KNOWLEDGE_DIR, *,
                     counted_refs: set[str] | None = None) -> dict:
    """Что осталось снять в эпизоде и во сколько это обойдётся.

    Возвращает `{"rows": [{"stage", "count", "cost"}], "total": float,
    "budget": {"limit", "spent", "left"} | None, "problems": [str]}`.

    `problems` — то, что помешало посчитать отдельную строку (не открыта карточка
    модели, роль не сконфигурирована). Это не повод отказать во всей смете:
    человек должен увидеть и цену известного, и список неизвестного.
    """
    project_dir = Path(project_dir)
    episode_dir = project_dir / "episodes" / episode

    try:
        project = load_project(project_dir / "project.json")
    except (ProjectError, OSError, ValueError) as e:
        raise EstimateError(f"непригодный project.json: {e}") from None

    manifest = Manifest(project_dir / "manifest.json")
    if takes.is_versioned(manifest):
        return _production_estimate(project_dir, episode, counted_refs=counted_refs)
    problems: list[str] = []

    def pending(item_id: str) -> bool:
        try:
            return manifest.get(item_id)["status"] not in PAID_FOR
        except ManifestError:
            return True

    rows: list[dict] = []

    # Референсы нужны до раскадровки. Общий герой оплачивается один раз.
    refs = episode_ref_ids(project_dir, episode)
    if counted_refs is not None:
        refs -= counted_refs
        counted_refs.update(refs)
    count = sum(pending(key) for key in refs)
    if count:
        _add_row(rows, problems, "characters", count, lambda: _unit(
            project.image_provider, project.image_model, knowledge_dir,
            {"resolution": project.resolution, "tier": project.image_tier}))
    path = episode_dir / "shots.json"
    if not path.exists() and refs:
        return _summary(project, manifest, rows, problems)
    try:
        shots = load_shots(path, project_dir, episode)
    except (ShotsError, OSError) as e:
        raise EstimateError(f"нет пригодного shots.json: {e}") from None

    frames = [f for f in shots["frames"]
              if pending(f"{episode}/storyboard/{f['n']:03d}")]
    if frames:
        try:
            provider = get_provider(project.image_provider, knowledge_dir)
            unit = provider.estimate(project.image_model,
                                     {"resolution": project.resolution,
                                      "tier": project.image_tier})
            rows.append({"stage": "storyboard", "count": len(frames),
                         "cost": len(frames) * unit})
        except (ProjectError, ModelError, ValueError) as e:
            problems.append(f"кадры: {e}")

    # В режиме кадров отрезки не снимаются вовсе: эпизод собирается из кадров
    # под озвучку. Это дешевле съёмки примерно в десять раз и для познавательного
    # жанра — норма, а не экономия.
    segments = [] if stills_mode(shots) else [
        s for s in shots["segments"]
        if pending(f"{episode}/segments/{s['n']:03d}")]
    if segments:
        try:
            provider = get_provider(project.video_provider, knowledge_dir)
            unit = provider.estimate(project.video_model,
                                     {"resolution": project.resolution,
                                      "tier": project.video_tier,
                                      "duration": project.segment_seconds})
            rows.append({"stage": "segments", "count": len(segments),
                         "cost": len(segments) * unit})
        except (ProjectError, ModelError, ValueError) as e:
            problems.append(f"отрезки: {e}")

    audio_file = episode_dir / "audio.json"
    if audio_file.exists():
        try:
            plan = load_audio_plan(audio_file, shots)
        except (ValueError, OSError) as e:
            problems.append(f"план звука непригоден: {e}")
            plan = None
        if plan is not None:
            rows.extend(_audio_rows(plan, project, episode, pending,
                                    knowledge_dir, problems))

    return _summary(project, manifest, rows, problems)


def _production_estimate(project_dir: Path, episode: str, *, counted_refs: set[str] | None) -> dict:
    try:
        overview = production.preview(project_dir, episode)
    except (OSError, ValueError, ProviderError) as exc:
        raise EstimateError(production._safe(exc)) from exc
    stages = {"portrait": "characters", "image": "storyboard", "video": "segments", "tts": "voice_lines",
              "music": "music_cues", "sfx": "sfx", "foley": "foley", "lipsync": "lipsync"}
    rows = {}
    problems = list(overview["problems"])
    local = {"jobs": 0, "frames": 0, "seconds": 0.0, "voice_lines": 0}
    for item in overview["items"]:
        if not item["required"] or item["status"] in {"current", "review"}:
            continue
        if counted_refs is not None and item["item_id"].startswith("bible/"):
            shared = f"{item['item_id']}@{item['input_sha'] or item['model']}"
            if shared in counted_refs:
                continue
            counted_refs.add(shared)
        stage = stages[item["role"]]
        key = (stage, item["provider"], item["model"])
        row = rows.setdefault(key, {"stage": stage, "provider": item["provider"], "model": item["model"],
                                    "count": 0, "cost": 0.0, "ready_cost": 0.0, "unknown_price": 0, "waiting": 0,
                                    "execution": item["execution"]})
        if item.get("model_label"):
            row["model_label"] = item["model_label"]
        problems.extend(f"{item['item_id']}: {problem}" for problem in item["problems"])
        if item["status"] not in {"queued", "running", "unknown", "cancel_requested"}:
            row["count"] += 1
            if item["estimate_usd"] is None and item["execution"] == "external":
                row["unknown_price"] += 1
            if item["estimate_usd"] is not None:
                row["cost"] += item["estimate_usd"]
                if item["status"] == "ready":
                    row["ready_cost"] += item["estimate_usd"]
            if item["execution"] == "local":
                local["jobs"] += 1
                local["frames"] += item["role"] in {"image", "portrait"}
                local["voice_lines"] += item["role"] == "tts" and item["kind"] != "voice_sample"
                if item["role"] in {"video", "lipsync"}:
                    local["seconds"] += item["duration_s"] or 0
        row["waiting"] += item["status"] != "ready"
    return {"rows": list(rows.values()), "total": sum(row["cost"] for row in rows.values()),
            "ready_total": overview["total_usd"], "local_volume": local, "budget": overview["budget"],
            "problems": list(dict.fromkeys(problems)), "production": overview}


def _summary(project, manifest, rows: list[dict], problems: list[str]) -> dict:
    total = sum(row["cost"] for row in rows)

    budget = None
    limit = project.raw.get("budget_usd")
    if limit is not None:
        spent = manifest.credits_total()
        budget = {"limit": float(limit), "spent": spent,
                  "left": float(limit) - spent}

    return {"rows": rows, "total": total, "budget": budget, "problems": problems}


# Какие строки сметы закрывает каждая ЗАПУСКАЕМАЯ стадия. Одна стадия делает
# несколько строк: `audio` снимает и реплики, и музыку, и эффекты. Соответствие
# живёт здесь, рядом с самими строками: панель, посчитавшая его по-своему,
# обещала бы кнопкой не то число, что смета (D-3).
STAGE_ROWS = {
    "characters": ("characters",),
    "storyboard": ("storyboard",),
    "segments": ("segments",),
    "audio": ("voice_lines", "music_cues", "sfx"),
    "foley": ("foley",),
    "lipsync": ("lipsync",),
}


def remaining_units(project_dir: Path | str, episode: str, run_stage: str,
                    knowledge_dir: Path | str = KNOWLEDGE_DIR) -> int | None:
    """Сколько единиц этой стадии ещё не снято. None — сосчитать нечем.

    Нужно КНОПКЕ: платная стадия, прерванная на середине, запускается снова и
    доснимает остаток, но подпись у неё та же, что в первый раз. Человек,
    принявший девяносто кадров и увидевший «раскадровка» опять, читает это как
    «всё заново за мои деньги» (живой прогон 2026-09-11). Считается тем же
    `episode_estimate`, что и цена: два ответа на «сколько осталось» разошлись
    бы в первый же день.
    """
    names = STAGE_ROWS.get(run_stage)
    if not names:
        return None
    try:
        rows = episode_estimate(project_dir, episode, knowledge_dir)["rows"]
    except EstimateError:
        return None
    return sum(row["count"] for row in rows if row["stage"] in names)


def _lipsync_allowed(project) -> bool:
    """Допускает ли жанр липсинк.

    Карточка жанра — единственный источник ответа; смета обязана совпадать с
    гейтом, иначе человек увидит цену того, что запущено не будет.
    """
    from factory.genres import GenreError

    try:
        return bool(project.genre_card()["lipsync"])
    except (GenreError, OSError):
        return True


def _audio_rows(plan: dict, project, episode: str, pending, knowledge_dir,
                problems: list[str]) -> list[dict]:
    """Строки сметы по звуку: реплики, музыка, эффекты, фоли и липсинк."""
    rows: list[dict] = []

    for list_name, role, prefix in (("voice_lines", "tts", "audio"),
                                    ("music_cues", "music", "audio"),
                                    ("sfx", "sfx", "audio"),
                                    ("foley", "foley", "foley")):
        entries = [e for e in plan.get(list_name, [])
                   if pending(f"{episode}/{prefix}/{e['id']}")]
        if not entries:
            continue
        try:
            model = project.audio_model(role)
            provider = get_provider(project.audio_provider(role), knowledge_dir)
        except (ProjectError, ModelError) as e:
            problems.append(f"{list_name}: {e}")
            continue
        # Длительность обязана попасть в смету: эффекты и музыка на WaveSpeed
        # тарифицируются ПОСЕКУНДНО (замер 2026-09-05), и счёт по числу единиц
        # занизил смету эпизода впятеро — $0.19 против $1.04 списанных.
        # У реплик длительности нет: TTS платится за вызов.
        try:
            cost = sum(provider.estimate(model, {
                           "tier": project.audio_tier(role),
                           "duration": (project.segment_seconds if role == "foley"
                                        else e.get("duration", 0))})
                       for e in entries)
        except (ModelError, ValueError) as e:
            problems.append(f"{list_name}: {e}")
            continue
        rows.append({"stage": list_name, "count": len(entries), "cost": cost})

    lip = [e for e in plan.get("voice_lines", [])
           if e.get("lipsync") and pending(f"{episode}/lipsync/{e['segment']:03d}")]
    if lip and not _lipsync_allowed(project):
        problems.append("липсинк не считается: жанр его не допускает")
        lip = []
    if lip:
        try:
            model = project.audio_model("lipsync")
            provider = get_provider(project.audio_provider("lipsync"), knowledge_dir)
            unit = provider.estimate(model, {"tier": project.audio_tier("lipsync")})
            rows.append({"stage": "lipsync", "count": len(lip),
                         "cost": len(lip) * unit})
        except (ProjectError, ModelError, ValueError) as e:
            problems.append(f"lipsync: {e}")

    return rows
