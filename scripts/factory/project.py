"""Загрузка и валидация project.json (бриф проекта, спека §4)."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

VALID_QUALITY = {"high": 5, "budget": 10}  # режим -> секунд на отрезок (спека §4)
VALID_STRICTNESS = {"low", "medium", "high"}
VALID_RESOLUTIONS = ("720p", "1080p")
RETENTION_MODES = ("off", "natural", "enhanced", "maximum")
DEFAULT_RETENTION_MODE = "natural"


def resolution_presets(schema_version: int) -> tuple[str, ...]:
    return ("480p", *VALID_RESOLUTIONS) if schema_version == 2 else VALID_RESOLUTIONS


def valid_resolution(value, schema_version: int) -> bool:
    return isinstance(value, str) and (value in resolution_presets(schema_version) or schema_version == 2 and
                                       re.fullmatch(r"[1-9]\d{0,4}x[1-9]\d{0,4}", value) is not None)

# Языки, на которых конвейер умеет делать контент. Список открытый: добавить
# язык — значит дописать сюда строку и убедиться, что у выбранной модели речи
# есть для него `language_map` (иначе поле language не уедет провайдеру вовсе).
LANGUAGES = {"ru": "Русский", "en": "English"}

# Дефолтный видео/фото-провайдер по типу контента (FINAL §4); переопределяется
# полем provider в models.image/models.video.
DEFAULT_PROVIDER_BY_TYPE = {
    "film": "wavespeed",
    "series": "wavespeed",
    "shorts": "wavespeed",
    "animated_film": "runware",
    "animated_series": "runware",
}

WAVESPEED_AUTO_MODELS = {"image": "wavespeed_auto_image", "video": "wavespeed_auto_video"}

# Разложение старого поля `type` на жанр и формат. Раньше они были смешаны в
# одном значении, и «shorts» смешивал формат с жанром: познавательный шортс
# выразить было нечем. Старые проекты не ломаем — за их генерации заплачено.
TYPE_TO_GENRE_FORMAT = {
    "film": ("live_action", "wide_16x9"),
    "series": ("live_action", "wide_16x9"),
    "animated_film": ("animation", "wide_16x9"),
    "animated_series": ("animation", "wide_16x9"),
    "shorts": ("live_action", "shorts_9x16"),
}

# Форматы и соотношение сторон, которое каждый диктует генерации.
#
# Форматов ДВА, а не три (решение 2026-09-08). «Полный метр» и «сериал»
# различались только структурой брифа — одна длительность против количества
# серий, — а картинку давали одну и ту же, 16:9. Выбор между ними был выбором
# без последствий: метр это сериал из одной серии, и человек теперь пишет
# «серий: 1» вместо того, чтобы угадывать, какой из двух пунктов его.
FORMAT_ASPECT = {
    "wide_16x9": "16:9",
    "shorts_9x16": "9:16",
}

# Старые имена форматов. Брифы, созданные до слияния, читаются как были: за их
# генерации заплачено. Единственное место, где живёт это соответствие.
FORMAT_ALIASES = {
    "film_16x9": "wide_16x9",
    "series_16x9": "wide_16x9",
}

# Человеческие имена форматов — для мастера создания проекта в панели.
FORMAT_LABELS = {
    "wide_16x9": "Горизонтальное (16:9)",
    "shorts_9x16": "Вертикальное, шортс (9:16)",
}


def normalize_format(fmt: str) -> str:
    """Формат из брифа в текущем виде: старое имя разворачивается в новое."""
    return FORMAT_ALIASES.get(fmt, fmt)


def type_for(genre_card: dict, fmt: str) -> str:
    """Легаси-поле `type` из настоящей модели данных — жанра и формата.

    Единственное место, где `type` ВЫВОДИТСЯ. Само поле осталось только ради
    старых проектов (за их генерации заплачено) и двух карт, которые на нём
    висят: `REQUIRED_BY_TYPE` и `DEFAULT_PROVIDER_BY_TYPE`. Новый проект,
    созданный в панели, знает жанр и формат — и `type` для него вычисляется
    здесь, а не набирается человеком: набранный руками он однажды разойдётся с
    жанром, и никто не заметит.

    Рисованное отличается от снятого полем `animated` карточки жанра — тем же,
    что легаси-`type` и пытался закодировать словом `animated_*`.
    """
    fmt = normalize_format(fmt)
    if fmt not in FORMAT_ASPECT:
        raise ProjectError(
            f"unknown format: {fmt!r} (known: {sorted(FORMAT_ASPECT)})")
    if fmt == "shorts_9x16":
        # Отдельного `animated_shorts` в легаси-типах не было и не будет:
        # заводить новый `type` ради вертикального мультфильма значит
        # продлевать жизнь полю, которое мы и так держим только из-за старых
        # проектов. Жанр при этом никуда не девается — он в `genre`.
        return "shorts"
    # `film`/`animated_film` больше не ВЫВОДЯТСЯ: горизонтальный проект — всегда
    # сериал, у которого может быть одна серия. Читаться старые брифы с этими
    # типами продолжают (REQUIRED_BY_TYPE их знает).
    return "animated_series" if bool(genre_card.get("animated")) else "series"

# Обязательные поля по типам контента (ТЗ п.1.1–1.5)
REQUIRED_BY_TYPE = {
    "film": ["duration_sec", "theme"],
    "series": ["theme", "episodes", "episode_duration_sec"],
    "animated_film": ["duration_sec", "theme", "audience"],
    "animated_series": ["theme", "audience", "episodes", "episode_duration_sec"],
    "shorts": ["duration_sec", "theme"],
}


# Чем пишутся ТЕКСТЫ проекта. Хранится в брифе рядом с моделями медиа, потому
# что вопрос тот же — «какой моделью это делается», — и человек ищет ответ там
# же. До 2026-09-10 выбора не было вовсе: для Claude Code модель не
# передавалась, работало то, что настроено в CLI на машине, и узнать это из
# панели было нельзя.
TEXT_ENGINES = ("claude-code", "codex", "openrouter")

# Уровни усилия, которые принимает Claude Code (`claude --effort`). Список снят
# с `--help` живого CLI, а не выдуман.
TEXT_EFFORTS = ("low", "medium", "high", "xhigh", "max")
CODEX_BASE_EFFORTS = ("none", "minimal", *TEXT_EFFORTS)

# Псевдонимы моделей, которые принимает `claude --model`. Полное имя
# (`claude-fable-5`) тоже принимается — поэтому поле остаётся свободной
# строкой, а список нужен панели, чтобы человеку было из чего выбирать.
TEXT_MODEL_ALIASES = ("opus", "sonnet", "fable", "haiku")


class ProjectError(ValueError):
    pass


def checked_retention_mode(value: object) -> str:
    if not isinstance(value, str) or value not in RETENTION_MODES:
        raise ProjectError(f"Для retention_mode допустимы {', '.join(RETENTION_MODES)}")
    return value


def _text_option(value, label: str) -> str | None:
    if value is None:
        return None
    if (not isinstance(value, str) or len(value) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ProjectError(f"{label} должно быть строкой до 256 символов")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ProjectError(f"{label} содержит недопустимые символы") from None
    return value.strip() or None


def checked_text_choice(engine: str | None, model: str | None, effort: str | None, *,
                        project: Project | None = None, codex_override: bool = False,
                        images: bool = False) -> tuple[str | None, str | None, str | None]:
    """Проверить настройки и, если указан проект, применить значения из брифа."""
    if type(codex_override) is not bool:
        raise ProjectError("Для codex_override укажите true или false")
    if codex_override and engine != "codex":
        raise ProjectError("Переопределение настроек Codex требует engine=codex")

    labels = ("имя движка", "имя модели", "усилие")
    engine, model, effort = map(_text_option, (engine, model, effort), labels)
    if project is not None and not codex_override:
        resolved = project.resolve_text_choice(engine=engine, model=model, effort=effort)
        engine, model, effort = map(_text_option, resolved, labels)
    if engine is not None and engine not in TEXT_ENGINES:
        raise ProjectError(f"неизвестный движок {engine!r}; известны {list(TEXT_ENGINES)}")
    if engine == "codex":
        if effort is not None or model and images:
            from factory.text.codex_models import codex_models

            rows = codex_models()
            known = next((row for row in rows if row["id"] == model), None)
            if known is not None:
                if effort is not None and effort not in known["efforts"]:
                    levels = ", ".join(known["efforts"]) or "по умолчанию"
                    raise ProjectError(f"Выбранная модель Codex не принимает это усилие. Допустимо: {levels}")
                if images and known["supports_images"] is False:
                    raise ProjectError("Выбранная модель Codex не принимает изображения")
            elif (effort is not None and effort not in CODEX_BASE_EFFORTS
                  and not any(effort in row["efforts"] for row in rows)):
                raise ProjectError("Усилие Codex неизвестно. Выберите значение из каталога или оставьте по умолчанию")
    elif effort is not None and effort not in TEXT_EFFORTS:
        raise ProjectError(f"неизвестное усилие {effort!r}; известны {list(TEXT_EFFORTS)}")
    return engine, model, effort


def checked_fact_check_choice(engine: str | None, model: str | None, effort: str | None, *,
                              project: Project | None = None,
                              codex_override: bool = False) -> tuple[str | None, str | None, str | None]:
    """Выбрать параметры Codex для проверки фактов."""
    if engine is not None:
        engine, _, _ = checked_text_choice(engine, None, None, codex_override=codex_override)
    if engine is not None and engine != "codex":
        model = effort = None
    return checked_text_choice("codex", model, effort, project=project, codex_override=codex_override)


def unconfigured_models() -> dict:
    return {"image": {"provider": "wangp", "model": None},
            "video": {"provider": "wangp", "model": None},
            "audio": {"tts": {"provider": "voicestudio", "model": None}}}


@dataclass
class Project:
    name: str
    type: str
    genre: str
    format: str
    visual_mode: str
    theme: str
    language: str
    models: dict
    quality_mode: str
    review_strictness: str
    max_rejections: int
    resolution: str
    raw: dict
    retention_mode: str = DEFAULT_RETENTION_MODE

    @property
    def schema_version(self) -> int:
        return self.raw.get("schema_version", 1)

    @property
    def bypass_permission(self) -> bool:
        return self.raw.get("autonomy") == "full" and self.raw.get("bypass_permission") is True

    @property
    def aspect(self) -> str:
        """Соотношение сторон уходит в генерацию и в монтаж.

        Раньше считалось на месте как `"9:16" if project.type == "shorts"` в двух
        разных файлах; теперь его диктует формат, и жанр на него не влияет —
        познавательное бывает и горизонтальным, и вертикальным.
        """
        return FORMAT_ASPECT[self.format]

    @property
    def text_choice(self) -> dict:
        """Настройки текста из брифа с Claude Code как движком по умолчанию.

        Пустые модель и усилие оставляют выбор за CLI. OpenRouter требует
        указать модель перед запуском.
        """
        entry = self.models.get("text") or {}
        if not isinstance(entry, dict):
            raise ProjectError("Настройки текстового движка в брифе должны быть объектом")
        engine = entry.get("engine") or TEXT_ENGINES[0]
        return {"engine": engine,
                "model": entry.get("model") or None,
                "effort": entry.get("effort") or None}

    @property
    def text_engine_explicit(self) -> bool:
        return bool((self.models.get("text") or {}).get("engine"))

    def resolve_text_choice(self, *, engine: str | None = None, model: str | None = None,
                            effort: str | None = None) -> tuple[str | None, str | None, str | None]:
        """Настройки запуска. Если движок не выбран, его определит доступность."""
        saved = self.text_choice
        if engine and engine != saved["engine"]:
            return engine, model, effort
        if self.text_engine_explicit or saved["model"] or saved["effort"]:
            engine = engine or saved["engine"]
        if model is not None and model != saved["model"]:
            return engine, model, effort
        return engine, model or saved["model"], effort or saved["effort"]

    def genre_card(self, knowledge_dir="knowledge") -> dict:
        """Карточка жанра: стадии, запреты, язык раскадровки.

        Гейтам, смете и панели нужна не строка жанра, а его правила, и правила
        эти живут в одном месте — `knowledge/genres/<id>.md`.
        """
        from factory.genres import load_genre
        return load_genre(knowledge_dir, self.genre)

    @property
    def segment_seconds(self) -> int:
        """Длительность отрезка: явная из брифа, иначе из режима качества.

        `quality_mode` даёт только 5 и 10 секунд, а сетки моделей этим не
        исчерпываются: veo 3.1 принимает 4, 6 и 8, и без явного переопределения
        модель формально открыта, но недостижима — гейт отбивает её сообщением
        про сетку длительностей ДО трат.
        """
        explicit = self.raw.get("segment_seconds")
        if explicit is not None:
            return int(explicit)
        return VALID_QUALITY[self.quality_mode]

    def _entry(self, key: str) -> tuple[str | None, str | None, str | None]:
        """Разобрать models[key] (строка или объект) → (model, provider, tier).

        Строка → провайдер по умолчанию из типа контента, tier=None.
        Объект {model, provider?, tier?} → явные значения с фолбэком провайдера.
        """
        raw = self.models[key]
        default_provider = DEFAULT_PROVIDER_BY_TYPE.get(self.type, "wavespeed")
        if raw is None and self.schema_version == 2:
            return (None, "wangp", None)
        if isinstance(raw, dict):
            return (raw["model"], raw.get("provider", default_provider), raw.get("tier"))
        return (raw, default_provider, None)

    @property
    def video_model(self) -> str | None:
        return self._entry("video")[0]

    @property
    def video_provider(self) -> str:
        return self._entry("video")[1]

    @property
    def video_tier(self) -> str | None:
        return self._entry("video")[2]

    @property
    def image_model(self) -> str | None:
        return self._entry("image")[0]

    @property
    def image_provider(self) -> str:
        return self._entry("image")[1]

    @property
    def image_tier(self) -> str | None:
        return self._entry("image")[2]

    # ---- звук (дизайн 2026-09-04 §4) ----
    # Провайдер звука по умолчанию НЕ зависит от типа контента, в отличие от
    # картинки и видео: аудио-моделей на Runware нет вовсе (modelSearch
    # 2026-09-04 по tts/sfx/music/foley — пусто), и «дефолт по типу» отправил бы
    # мультсериал туда, где TTS не существует.
    AUDIO_DEFAULT_PROVIDER = "wavespeed"

    def _audio_entry(self, role: str) -> tuple[str, str, str | None]:
        block = self.models.get("audio")
        if not isinstance(block, dict):
            raise ProjectError(
                "models.audio не объявлен — стадии звука недоступны; "
                "проект без звука валиден, эпизод собирается молча")
        if role not in block:
            raise ProjectError(
                f"models.audio.{role} не объявлен (есть: {sorted(block)})")
        raw = block[role]
        if isinstance(raw, dict):
            if "model" not in raw:
                raise ProjectError(f"models.audio.{role}: нет обязательного 'model'")
            return (raw["model"], raw.get("provider", self.AUDIO_DEFAULT_PROVIDER),
                    raw.get("tier"))
        return (raw, self.AUDIO_DEFAULT_PROVIDER, None)

    def audio_model(self, role: str) -> str:
        return self._audio_entry(role)[0]

    def audio_provider(self, role: str) -> str:
        return self._audio_entry(role)[1]

    def audio_tier(self, role: str) -> str | None:
        return self._audio_entry(role)[2]


def _genre_and_format(data: dict, ptype: str) -> tuple[str, str]:
    """Жанр и формат: явные поля сильнее выведенных из старого `type`."""
    from factory.genres import GenreError, all_genres

    default_genre, default_format = TYPE_TO_GENRE_FORMAT[ptype]
    genre = data.get("genre", default_genre)
    fmt = normalize_format(data.get("format", default_format))

    try:
        known = {card["id"] for card in all_genres(data.get("_knowledge", "knowledge"))}
    except GenreError:
        # Каталог жанров недоступен (например, запуск не из корня репозитория).
        # Это не повод не открыть проект: жанр проверят гейты, когда до них
        # дойдёт, и сообщение там будет точнее.
        known = None

    if known is not None and genre not in known:
        raise ProjectError(
            f"unknown genre: {genre!r} (known: {sorted(known)})")
    if fmt not in FORMAT_ASPECT:
        raise ProjectError(
            f"unknown format: {fmt!r} (known: {sorted(FORMAT_ASPECT)})")
    return genre, fmt


def _visual_mode(data: dict, genre: str) -> str:
    """Видеоряд или кадры под озвучку.

    Режим объявляет карточка жанра: кино слайдшоу не снимают, а познавательному
    видеоряд чаще не нужен вовсе — и это его норма, а не экономия.
    """
    from factory.genres import GenreError, load_genre

    try:
        card = load_genre(data.get("_knowledge", "knowledge"), genre)
    except GenreError:
        return data.get("visual_mode", "video")

    mode = data.get("visual_mode", card["default_visual_mode"])
    if mode not in card["visual_modes"]:
        raise ProjectError(
            f"visual_mode {mode!r} не разрешён жанром {genre!r} "
            f"(разрешены: {card['visual_modes']})")
    return mode


def validate_wavespeed_auto_model(role: str, entry, version: int) -> None:
    model = entry.get("model") if isinstance(entry, dict) else entry
    if model not in WAVESPEED_AUTO_MODELS.values():
        return
    if version != 2 or model != WAVESPEED_AUTO_MODELS.get(role):
        raise ProjectError(f"models.{role}: этот вариант автоподбора доступен только для своей роли в проекте версии 2")
    if not isinstance(entry, dict) or entry.get("provider") != "wavespeed":
        raise ProjectError(f"models.{role}: для автоподбора выберите WaveSpeed")
    if entry.get("tier") is not None:
        raise ProjectError(f"models.{role}: автоподбор WaveSpeed сам определяет параметры модели")


def load_project(path: Path) -> Project:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ProjectError("project.json: expected an object")
    version = data.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ProjectError(f"unsupported project schema_version: {version!r}")
    if "bypass_permission" in data and type(data["bypass_permission"]) is not bool:
        raise ProjectError("bypass_permission must be true or false")
    retention_mode = checked_retention_mode(data.get("retention_mode", DEFAULT_RETENTION_MODE))

    ptype = data.get("type")
    if ptype not in REQUIRED_BY_TYPE:
        raise ProjectError(f"unknown project type: {ptype!r}")

    missing = [f for f in REQUIRED_BY_TYPE[ptype] if f not in data]
    if missing:
        raise ProjectError(f"missing required fields for {ptype}: {missing}")

    if "name" not in data:
        raise ProjectError("missing required field: 'name'")

    if not isinstance(data.get("models"), dict):
        raise ProjectError("models is required")

    for m in ("image", "video"):
        if m not in data["models"]:
            raise ProjectError(f"models.{m} is required")
        # Объектная форма {model, provider?, tier?, resolution?} — обязателен model
        entry = data["models"][m]
        if isinstance(entry, dict) and "model" not in entry:
            raise ProjectError(f"models.{m} object is missing required 'model'")
        validate_wavespeed_auto_model(m, entry, version)

    audio = data["models"].get("audio")
    if isinstance(audio, dict):
        for role, entry in audio.items():
            validate_wavespeed_auto_model(f"audio.{role}", entry, version)

    # Разрешение: top-level или models.video.resolution; default 720p
    resolution = data.get("resolution")
    video_entry = data["models"]["video"]
    if resolution is None and isinstance(video_entry, dict):
        resolution = video_entry.get("resolution")
    resolution = resolution or "720p"
    if not valid_resolution(resolution, version):
        presets = ", ".join(resolution_presets(version))
        exact = " or an exact WIDTHxHEIGHT size" if version == 2 else ""
        raise ProjectError(f"unknown resolution: {resolution!r} (allowed: {presets}{exact})")

    quality = data.get("quality_mode", "high")
    if quality not in VALID_QUALITY:
        raise ProjectError(f"unknown quality_mode: {quality!r}")

    seconds = data.get("segment_seconds")
    if seconds is not None:
        # Дробная или нулевая длительность до сети не дойдёт ни у одной модели,
        # а разбираться в отказе провайдера дороже, чем отказать по брифу.
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise ProjectError(
                f"segment_seconds must be a positive integer, got {seconds!r}")
    fps = data.get("fps")
    if fps is not None and (type(fps) not in (int, float) or not math.isfinite(fps) or fps <= 0):
        raise ProjectError("fps must be a positive number")
    num_frames = data.get("num_frames")
    if num_frames is not None and (type(num_frames) is not int or num_frames <= 0):
        raise ProjectError("num_frames must be a positive integer")

    genre, fmt = _genre_and_format(data, ptype)
    visual_mode = _visual_mode(data, genre)

    strictness = data.get("review_strictness", "medium")
    if strictness not in VALID_STRICTNESS:
        raise ProjectError(f"unknown review_strictness: {strictness!r}")

    max_rejections = data.get("max_rejections", 2)
    if (isinstance(max_rejections, bool) or not isinstance(max_rejections, int)
            or max_rejections < 0):
        raise ProjectError(
            f"max_rejections must be a non-negative int, got {max_rejections!r}")

    return Project(
        name=data["name"], type=ptype, genre=genre, format=fmt,
        visual_mode=visual_mode, theme=data["theme"],
        language=data.get("language", "en"), models=data["models"],
        quality_mode=quality, review_strictness=strictness,
        max_rejections=max_rejections, resolution=resolution, raw=data, retention_mode=retention_mode,
    )
