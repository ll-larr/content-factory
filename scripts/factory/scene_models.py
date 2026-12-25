"""Подбор моделей WaveSpeed для конкретного образа, кадра или отрезка."""
from __future__ import annotations

import re
from dataclasses import dataclass

from factory.models import ModelError, duration_problem, validate_image_model, validate_video_model
from factory.project import WAVESPEED_AUTO_MODELS
from factory.providers.base import ProviderError
from factory.providers.wavespeed import WaveSpeedProvider


_IMAGE_MODELS = (
    "gpt_image_2_6_sunburst", "nano_banana_3", "gpt_image_2_5_sunburst", "seedream_5_5",
    "flux_image_3_1", "muse_image_2", "kling_image_4_0", "ideogram_4_6", "mai_image_2_7", "krea_3",
)
_VIDEO_MODELS = (
    "seedance_2_6", "kling_4_0", "pixverse_7", "kling_4_5_preview", "gemini_omni_1_2_flash",
    "muse_video_2", "vidu_q4", "happywan", "magi_2", "minimax_hailuo",
)
AUTO_CANDIDATES = {
    WAVESPEED_AUTO_MODELS["image"]: _IMAGE_MODELS,
    WAVESPEED_AUTO_MODELS["video"]: _VIDEO_MODELS,
}

_SCENE_FIELDS = ("scene_type", "shot_type", "shot_size", "visual_style", "type", "title", "description",
                 "prompt", "action", "character_action")
_PLACEHOLDER = re.compile(r"\{\{[^{}]*\}\}")
_NEGATED = re.compile(
    r"\b(?:no|without|avoid|exclude|без|исключ\w*|не (?:добавл\w*|показыва\w*|говор\w*|разговарива\w*))"
    r"\b[^,.!?;\n]*",
    re.IGNORECASE,
)
_TEXT_SPACE = re.compile(
    r"\b(?:(?:space|room|margin) (?:reserved )?for (?:on.screen )?"
    r"(?:typography|text|subtitles?|captions?|lettering)|"
    r"(?:мест\w*|пространств\w*|пол[ея]|област\w*) (?:под|для) "
    r"(?:букв\w*|надпис\w*|текст\w*|титр\w*|субтитр\w*|типографик\w*))\b",
    re.IGNORECASE,
)
_PATTERNS = {name: re.compile(rf"\b(?:{terms})\b", re.IGNORECASE) for name, terms in {
    "typography": (r"typography|title card|(?:readable|visible|printed|on.screen) text|(?:sign|screen|poster|label) reads|"
                   r"lettering|subtitles|text overlay|текст на (?:экран\w*|плакат\w*|таблич\w*|вывеск\w*)|"
                   r"читаем\w* (?:текст\w*|надпис\w*)|надпис\w*|вывеск\w*|субтитр\w*|типографик\w*"),
    "diagram": r"diagram\w*|infographic\w*|schematic\w*|схем\w*|инфографик\w*|диаграмм\w*|черт[её]ж\w*",
    "dialogue": (r"dialog(?:ue)?s?|convers(?:es?|ation)|speaks?|whisper\w*|talk(?:s|ing)?(?: to)?|"
                 r"диалог\w*|разговор\w*|разговар\w*|бесед\w*|говорит\w*|шепч\w*|произнос\w*|реплик\w*"),
    "closeup": r"close.up|extreme close.up|крупн\w* план\w*",
    "expression": r"facial expression\w*|microexpressions?|мимик\w*|микровыражен\w*|выражени\w* лица",
    "action": (r"action|chase|sprints?|run(?:s|ning)?|jump\w*|fight\w*|leap\w*|rush\w*|fast.paced|"
               r"погон\w*|бег\w*|беж\w*|прыж\w*|прыга\w*|драк\w*|сраж\w*|рыв\w*|мч\w*|экшен\w*|динамич\w*"),
    "movement": (r"walk\w*|cross\w*|climb\w*|turns?|steps?|reaches?|moves? toward|dances?|"
                 r"ид[её]т\w*|переход\w*|проход\w*|поднима\w*|шаг\w*|движ\w*|поворач\w*|танцу\w*"),
    "moving_camera": (r"camera (?:moves?|pans?|tracks?|orbits?|follows?|sweeps?|dollies)|tracking shot|"
                      r"dolly (?:in|out)|камер\w* (?:движ\w*|следу\w*|облета\w*|панорам\w*)|"
                      r"проезд камер\w*|наезд камер\w*|обл[её]т камер\w*|панорамировани\w*"),
    "complex_camera": r"multiple camera moves|complex camera|сложн\w* (?:движени\w* камер\w*|траектори\w*)",
    "long_motion": (r"long take|continuous (?:take|tracking|shot|pan)|unbroken shot|"
                    r"непрерывн\w* (?:проход\w*|проезд\w*|панорам\w*|съ[её]мк\w*)|длинн\w* проход\w*"),
    "composition": (r"mise.en.sc[eè]ne|complex composition|precise composition|"
                    r"сложн\w* (?:композици\w*|мизансцен\w*)|точн\w* (?:композици\w*|расстановк\w*)"),
    "layout": (r"spatial layout|object placement|foreground.*background|"
               r"расстановк\w* (?:предмет\w*|объект\w*)|передн\w* план\w*.*дальн\w* план\w*"),
    "anime": r"anime|manga|cel.shad\w*|stylized animation|аниме|манг\w*|сел.шейдинг\w*|стилизованн\w* анимаци\w*",
    "illustration": r"cartoon|hand.drawn|animated|мульт\w*|рисованн\w*|иллюстраци\w*",
    "demonstration": (r"demonstrat\w*|tutorial|product demo|how (?:it|this) works|"
                      r"демонстраци\w*|как (?:он\w* )?работает|инструкци\w*"),
    "background": (r"background plate|establishing shot|crowd\w*|empty (?:street|room|hall)|"
                   r"общий план|массовк\w*|пуст\w* (?:улиц\w*|комнат\w*|платформ\w*|зал\w*)"),
    "variants": r"variations?|series of frames|serial frames|серийн\w* (?:кадр\w*|вариаци\w*)|вариант\w* того же кадра",
    "local_edit": (r"local edit|inpaint\w*|edit only|replace only|swap only|"
                   r"локальн\w* правк\w*|замен\w* только|исправ\w* только"),
    "style": r"style exploration|style study|palette study|поиск стил\w*|проб\w* палитр\w*",
    "poses": r"pose sequence|series of poses|сери\w* поз|смен\w* поз",
    "draft": r"draft take|test take|чернов\w* (?:план\w*|проб\w*|вариант\w*)|черновик\w*",
    "economy": r"budget|low.cost|cost|cheap|economy|бюджет\w*|эконом\w*",
    "quality": r"quality|cinematic|high.detail|качество|киношн\w*|детализаци\w*",
    "consistency": r"consistency|identity|character consistency|continuity|узнаваемость|постоянство|сохран\w* внешност\w*",
}.items()}


@dataclass(frozen=True)
class SceneModel:
    card: dict | None = None
    reason: str | None = None
    problem: str | None = None


def with_pending_media(params: dict, future: dict) -> dict:
    """Заменители для проверки и расчёта цены до появления принятых входов."""
    request = dict(params)
    for field, dependencies in future.items():
        if not dependencies:
            continue
        if field == "refs":
            request[field] = [*(request.get(field) or ()),
                              *(f"https://pending.invalid/ref-{n}.png" for n in range(len(dependencies)))]
        elif not request.get(field):
            request[field] = f"https://pending.invalid/{field}"
    return request


def _words(value, role: str):
    if isinstance(value, str):
        yield value.replace("_", " ").replace("ё", "е")
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _words(item, role)
    elif isinstance(value, dict):
        if role in value:
            yield from _words(value[role], role)
        else:
            for key, enabled in value.items():
                if enabled is True:
                    yield from _words(key, role)


def _signals(role: str, entries) -> tuple[set[str], set[str], bool]:
    text = "\n".join(word for entry in entries for field in _SCENE_FIELDS
                     for word in _words(entry.get(field), role))
    text = _NEGATED.sub("", _PLACEHOLDER.sub("", text))
    text_with_visible_labels = _TEXT_SPACE.sub("", text)
    signals = {name for name, pattern in _PATTERNS.items() if name not in {"economy", "quality", "consistency"}
               and pattern.search(text_with_visible_labels if name == "typography" else text)}
    if any(entry.get("on_screen_text") or entry.get("visible_text") for entry in entries):
        signals.add("typography")
    priority = "\n".join(word for entry in entries for field in ("priority", "priorities")
                         for word in _words(entry.get(field), role))
    priorities = {name for name, pattern in _PATTERNS.items() if pattern.search(_NEGATED.sub("", priority))}
    camera_ids = {camera["id"] for entry in entries if isinstance(camera := entry.get("camera"), dict)
                  and isinstance(camera.get("id"), str)}
    if camera_ids & {"push_in", "pan", "orbit", "parallax"}:
        signals.add("moving_camera")
    if camera_ids & {"orbit", "parallax"}:
        signals.add("complex_camera")
    actor_movement = ("action" in signals or "movement" in signals
                      or any(_NEGATED.sub("", action).strip() for entry in entries
                             for action in _words(entry.get("action", entry.get("character_action")), role)))
    return signals, priorities, actor_movement


def _images(project, signals: set[str], priorities: set[str], cast_size: int, portrait: bool) -> tuple[tuple, str]:
    if "typography" in signals | priorities:
        return ("ideogram_4_6", "gpt_image_2_6_sunburst"), "в кадре нужна читаемая надпись"
    if "style" in signals | priorities:
        return ("krea_3", "gpt_image_2_5_sunburst"), "нужна проба палитры и стиля"
    if portrait:
        if project.genre in {"animation", "anime"} or signals & {"anime", "illustration"}:
            return ("gpt_image_2_5_sunburst", "kling_image_4_0"), "нужен рисованный лист образа персонажа"
        return ("kling_image_4_0", "nano_banana_3"), "нужен лист образа персонажа в нескольких ракурсах"
    if "local_edit" in signals | priorities:
        return ("mai_image_2_7", "nano_banana_3"), "в кадре указана локальная правка"
    if signals & {"diagram", "demonstration"}:
        return ("gpt_image_2_6_sunburst", "ideogram_4_6"), "кадр помогает объяснить предмет или явление"
    if "composition" in signals or cast_size >= 3 and "dialogue" not in signals:
        return ("gpt_image_2_6_sunburst", "flux_image_3_1"), (
            "нужна точная композиция" if "composition" in signals else "в кадре три персонажа или больше"
        )
    if "layout" in signals:
        return ("flux_image_3_1", "gpt_image_2_6_sunburst"), "задано расположение объектов по планам"
    if project.format == "shorts_9x16" and "action" in signals:
        return ("nano_banana_3", "gpt_image_2_5_sunburst"), "кадр для динамичного вертикального ролика"
    if "dialogue" in signals:
        return ("nano_banana_3", "gpt_image_2_6_sunburst"), "кадр связан с репликой персонажа"
    if project.genre in {"animation", "anime"} or signals & {"anime", "illustration"}:
        return ("gpt_image_2_5_sunburst", "nano_banana_3"), "кадр для рисованной сцены"
    if "variants" in signals:
        return ("seedream_5_5", "nano_banana_3"), "нужна серия вариантов одной сцены"
    if cast_size or "consistency" in priorities:
        return ("nano_banana_3", "gpt_image_2_6_sunburst"), (
            "в кадре важно сохранить узнаваемую внешность персонажей" if cast_size
            else "для кадра указан приоритет визуального совпадения"
        )
    if "background" in signals:
        return ("muse_image_2", "seedream_5_5"), "нужен общий план, фон или массовка"
    if project.genre == "educational":
        return ("gpt_image_2_6_sunburst", "ideogram_4_6"), "нужна иллюстрация для объясняющего ролика"
    return ("gpt_image_2_6_sunburst", "seedream_5_5"), "для постановочного кадра важна композиция"


def _videos(project, signals: set[str], preferences: set[str], movement: bool,
            cast_size: int, request: dict) -> tuple[tuple, str]:
    if request.get("end_frame"):
        return ("kling_4_0", "seedance_2_6", "kling_4_5_preview", "vidu_q4"), "заданы начальный и конечный кадры"
    if "dialogue" in signals:
        return ("muse_video_2", "kling_4_5_preview", "seedance_2_6"), "в сцене есть реплика или разговор персонажей"
    if "complex_camera" in signals:
        if request["resolution"] in {"1080p", "1920x1080"} and project.format == "wide_16x9" and "quality" in preferences:
            return ("magi_2", "seedance_2_6"), "задано сложное движение камеры с приоритетом широкого кадра в 1080p"
        return ("seedance_2_6", "happywan"), (
            "нужно совместить действие персонажа и движение камеры" if movement
            else "задано сложное движение камеры"
        )
    if "long_motion" in signals or (request["duration"] >= 12 and "moving_camera" in signals):
        return ("happywan", "seedance_2_6"), "нужно показать протяжённое движение одним планом"
    if "poses" in signals:
        return ("kling_4_0", "seedance_2_6"), "внутри отрезка задана смена поз"
    if signals & {"diagram", "demonstration", "typography"}:
        return ("gemini_omni_1_2_flash", "seedance_2_6"), (
            "в визуальном ряду важна читаемая надпись" if "typography" in signals
            else "отрезок показывает схему или демонстрацию"
        )
    if project.format == "shorts_9x16" and "action" in signals:
        return ("pixverse_7", "seedance_2_6"), "для вертикального ролика нужны быстрые движения"
    if "anime" in signals:
        return ("vidu_q4", "pixverse_7"), "в сцене указана стилизация под аниме"
    if project.genre in {"animation", "anime"} or "illustration" in signals:
        return ("pixverse_7", "vidu_q4"), "нужно оживить рисованную сцену"
    if movement and "moving_camera" in signals:
        return ("seedance_2_6", "happywan"), "нужно совместить действие персонажа и движение камеры"
    if "action" in signals:
        return ("seedance_2_6", "pixverse_7"), "в сцене задано быстрое действие"
    if cast_size >= 3 and movement:
        return ("seedance_2_6", "kling_4_0"), "в сцене с движением нужно удержать общий план нескольких персонажей"
    if "expression" in signals or "closeup" in signals:
        return ("kling_4_5_preview", "kling_4_0", "seedance_2_6"), (
            "нужно передать движения и выражение лица" if "expression" in signals
            else "мелкие движения должны читаться в крупном плане"
        )
    if "draft" in signals | preferences:
        return ("minimax_hailuo", "pixverse_7"), "задан черновой вариант движения"
    if project.genre == "educational":
        return ("gemini_omni_1_2_flash", "seedance_2_6"), "нужно оживить иллюстрацию к объясняющему ролику"
    return ("kling_4_5_preview", "seedance_2_6", "kling_4_0"), "для постановочного плана важна естественность движения"


def _problem(adapter: WaveSpeedProvider, card: dict, role: str, params: dict) -> str | None:
    if not card or card.get("type") != role or "wavespeed" not in card.get("providers", {}):
        return "нет карточки WaveSpeed для этой роли"
    try:
        pv = adapter._pv(card)
        if role == "image":
            problems = validate_image_model(card, "wavespeed", bool(params.get("refs")))
        else:
            if params.get("audio"):
                return "режим видеогенерации по звуковой дорожке недоступен в WaveSpeed"
            if params.get("refs") and params.get("end_frame"):
                return "дополнительные референсы нельзя совместить с конечным кадром"
            if params.get("refs") and pv.get("supports_refs", card.get("supports_refs")) is not True:
                return "модель не принимает дополнительные референсы видео"
            if pv.get("supports_start_frame", card.get("supports_start_frame")) is False:
                return "модель не принимает обязательный стартовый кадр"
            problems = validate_video_model(card, params["duration"], "wavespeed", bool(params.get("end_frame")))
            if duration := duration_problem(card, "wavespeed", params["duration"]):
                problems.append(duration)
        if problems:
            return problems[0]
        # Новый контракт проверяет разрешение и пропорции конкретного режима,
        # включая допустимые алиасы. Старые карточки задают их общим списком.
        resolutions = pv.get("resolutions") if not pv.get("contract") else None
        if resolutions and params["resolution"] not in resolutions:
            return f"нет разрешения {params['resolution']}"
        aspects = pv.get("aspect_ratios", card.get("aspect_ratios")) if not pv.get("contract") else None
        if aspects and params["aspect_ratio"] not in aspects:
            return f"нет формата {params['aspect_ratio']}"
        refs = len(params.get("refs") or ())
        limit = pv.get("max_refs")
        if type(limit) is int and refs > limit:
            return f"предел референсов модели {limit}, в плане их {refs}"
        problems = adapter._contract_problems(card, pv, adapter._concrete_id(card, None), params)
        return problems[0] if problems else None
    except (ModelError, ProviderError, KeyError, ValueError, TypeError) as exc:
        return str(exc)


def choose_scene_model(adapter: WaveSpeedProvider, lookup, role: str, project, params: dict, *,
                       entries=(), cast_size: int = 0, portrait: bool = False, dialogue: bool = False) -> SceneModel:
    """Проверяет исходные данные каждого варианта до расчёта подписи материала."""
    entries = tuple(entries) or ({"prompt": params.get("prompt")},)
    signals, priorities, movement = _signals(role, entries)
    if dialogue:
        signals.add("dialogue")
    if role == "image":
        order, why = _images(project, signals, priorities, cast_size, portrait)
    else:
        order, why = _videos(project, signals, priorities, movement, cast_size, params)

    candidates = tuple(dict.fromkeys((*order, *AUTO_CANDIDATES[WAVESPEED_AUTO_MODELS[role]])))
    economy = "economy" in priorities and "quality" not in priorities
    best, lowest, first_problem = None, None, None
    for model_id in candidates:
        card = lookup("wavespeed", model_id)
        problem = _problem(adapter, card, role, params)
        if problem:
            if best is None and first_problem is None:
                first_problem = (card.get("display_name", model_id), problem)
            continue
        if best is None:
            best = card
        if not economy:
            break
        try:
            amount = adapter.estimate(model_id, params)
        except (ModelError, ProviderError, ValueError, TypeError):
            continue
        if lowest is None or amount < lowest[0]:
            lowest = (amount, card)

    if best is None:
        bounds = f"{params['aspect_ratio']}, {params['resolution']}"
        if role == "video":
            bounds += f", {params['duration']:g} с"
        _, detail = first_problem
        return SceneModel(problem=f"Автоподбор WaveSpeed: нет совместимой модели ({bounds}). {detail}")
    if lowest is not None:
        return SceneModel(lowest[1], f"Задан приоритет стоимости. У модели наименьшая цена среди совместимых "
                                     f"вариантов для {params['resolution']} и формата {params['aspect_ratio']}.")
    reason = why[0].upper() + why[1:] + "."
    if first_problem is not None:
        name, detail = first_problem
        reason += f" {name} не подходит для этих входов: {detail}. Выбрана совместимая модель."
    return SceneModel(best, reason)
