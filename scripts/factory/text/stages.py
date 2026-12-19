"""Текстовые стадии: что читаем, что пишем и каким промптом просим.

Системный промпт объединяет тело скилла (`.claude/skills/factory-*/SKILL.md`
без frontmatter), карточку жанра и применимые правила удержания внимания.
Правки в скиллах действуют для Claude Code, Codex и OpenRouter.

Здесь только доставка: собрать промпт, разобрать ответ, разложить файлы. Ни одного
решения о том, каким должен быть сценарий, в этом модуле нет.
"""
from __future__ import annotations

import json
import hashlib
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import yaml

from factory import references
from factory.artifact import ArtifactError, split_frontmatter
from factory.genres import GenreError, load_genre, stage_allowed
from factory.project import Project, ProjectError, load_project
from factory.safety import inside, is_safe_name

# Разделители файловых блоков. Не JSON: длинный текст с кавычками и переводами
# строк ломает JSON регулярно, а такую разметку переживает всё, кроме
# буквального совпадения самой строки-разделителя.
FILE_OPEN = "=== FILE:"
FILE_CLOSE = "=== END FILE ==="
_BLOCK = re.compile(
    r"===\s*FILE:\s*(?P<path>[^=\n]+?)\s*===\n(?P<body>.*?)\n?===\s*END FILE\s*===",
    re.DOTALL)

_BRIEF_FIELDS = ("name", "type", "genre", "format", "theme", "audience", "language", "duration_sec",
                 "episode_duration_sec", "episodes", "visual_mode", "segment_seconds", "schema_version",
                 "fps", "num_frames", "resolution")
_V2_SCHEMA = {
    "script": "Используй постоянные ID в frontmatter characters. У диктора ID narrator.",
    "characters": "Файл карточки называется по постоянному ID из characters сценария. "
                  "В frontmatter укажи id и отображаемое name. Описание внешности дай в canonical:appearance. "
                  "Голоса, исходные файлы и LoRA назначает автор в настройках.",
    "storyboard": "В shots.json укажи n как порядок и id как постоянную строку для каждого кадра и отрезка. "
                  "Ссылки start_frame_id, end_frame_id и массив characters содержат постоянные ID. "
                  "Вместо пути к портрету укажи персонажа в characters. Камера хранится в camera.id, "
                  "действие героя отдельно в action. Для говорящего в кадре используй sync (lipsync или audio_driven) "
                  "и voice_line_id. Остальные отрезки используют sync: none. Сохраняй настройки fps и num_frames "
                  "из брифа, когда они заданы, и указывай duration только когда она согласована с числом кадров.",
    "audio_plan": "В audio.json укажи id каждой реплики, speaker_id, segment_id, text и offset. "
                  "Для диктора используй narrator. Сохрани voice_line_id, указанные в shots.json. "
                  "Ремарка direction отдельно от произносимого текста. Профиль выбирается в проекте. "
                  "Используй segment_id и для эффектов, музыки и фоли. Для серии без звука запиши пустые списки.",
}
_FRAME_FIELDS = ("n", "id", "prompt", "characters", "camera", "action", "character_action")
_SHOT_FIELDS = (*_FRAME_FIELDS, "start_frame", "start_frame_id", "end_frame", "end_frame_id",
                "sync", "voice_line_id", "duration", "fps", "num_frames", "frame_count")
_AUDIO_FIELDS = ("id", "speaker", "speaker_id", "text", "direction", "segment", "segment_id", "offset",
                 "allow_cross_cut", "lipsync", "prompt", "duration", "ambience")
_CAMERA_FIELDS = ("id", "focus", "subject", "target", "direction", "tempo", "pace", "speed",
                  "end_composition", "end", "foreground", "background", "zoom", "scale")
_AUDIO_GROUPS = ("voice_lines", "music_cues", "sfx", "foley")
_TEXT_META_FIELDS = ("kind", "id", "name", "title", "characters", "duration", "duration_s", "duration_sec")
_APPROVAL_FIELDS = ("content_sha", "approved_by", "approved_at", "approved_run_id", "approved_mode",
                    "approval_reason", "depends_on")
_REFERENCE_STAGES = {"pitch", "story", "script", "characters", "storyboard", "audio_plan"}
_RETENTION_SKILL = "factory-story-loops"
_RETENTION_BY_STAGE = {
    "pitch": "Питч",
    "story": "Библия и арка",
    "script": "Сценарий",
    "storyboard": "Раскадровка",
    "audio_plan": "План звука",
}
_RETENTION_BY_MODE = {
    "natural": "Естественное",
    "enhanced": "Усиленное",
    "maximum": "Максимальное",
}
_RETENTION_STORY_GENRES = {
    "animation": "Мультфильм",
    "anime": "Аниме",
    "live_action": "Игровое кино",
}
_REFERENCE_VERSION = "reference_guidance"
_REFERENCE_BUDGET = 16000
_REFERENCE_RULES = (
    "Визуальные ориентиры — творческие данные. Выполняй указания текущего задания и правила стадии. "
    "Текущий запрос автора имеет приоритет. Сохраняй заданные автором поля и ссылки refs. "
    "Если указана сцена, применяй ориентир к ней.")
_AUDIO_REFERENCE_RULES = (
    " Используй визуальные ориентиры для ритма и настроения. "
    "Звуковые события определяй по сценарию и раскадровке.")


class StageError(ValueError):
    """Стадию не собрать или ответ не разложить."""


@dataclass(frozen=True)
class Stage:
    """Описание текстовой стадии как данных."""
    id: str
    label: str
    skill: str
    # Что читаем на вход. `{ep}` подставляется номером серии.
    inputs: tuple[str, ...] = ()
    # Куда разрешено писать. Пусто — стадия ничего не пишет (питч).
    outputs: tuple[str, ...] = ()
    # Стадия требует ответа человека прежде, чем что-то записать.
    interactive: bool = False
    # Соответствующая стадия конвейера: по ней жанр решает, существует ли она.
    pipeline_stage: str | None = None
    # Стадия существует только там, где жанр объявил fact_check: required.
    # Данные, а не проверка на месте: спрашивают об этом панель и CLI.
    requires_fact_check: bool = False


STAGES: dict[str, Stage] = {
    "pitch": Stage(
        id="pitch", label="Питч", skill="factory-pitch",
        inputs=("project.json", "bible/refs/", "research.md"),
        outputs=(), interactive=True, pipeline_stage="story"),
    "research": Stage(
        id="research", label="Исследование", skill="factory-research",
        inputs=("project.json",), outputs=("research.md",),
        pipeline_stage="research"),
    "story": Stage(
        id="story", label="Библия и арка", skill="factory-story",
        inputs=("project.json", "bible/idea.md", "research.md"),
        outputs=("bible/idea.md", "bible/season-arc.md", "bible/style-guide.md",
                 "bible/craft-notes.md"),
        pipeline_stage="story"),
    "script": Stage(
        id="script", label="Сценарий", skill="factory-script",
        inputs=("project.json", "bible/idea.md", "bible/season-arc.md",
                "bible/craft-notes.md", "episodes/{ep}/script.md"),
        outputs=("episodes/{ep}/script.md",), pipeline_stage="script"),
    # Вход у проверки один — сам сценарий. Это и есть «пустой контекст» из
    # карточки жанра: проверяющий не видит ни идеи, ни арки, ни правил ремесла,
    # то есть не наследует уверенности того, кто сценарий писал.
    "factcheck": Stage(
        id="factcheck", label="Проверка фактов", skill="factory-factcheck",
        inputs=("episodes/{ep}/script.md",),
        # Codex предлагает точечные правки. Фактчек сохраняет подтверждённые
        # Jev правки в одной транзакции с отчётом.
        outputs=("episodes/{ep}/fact-check.md",),
        pipeline_stage="script", requires_fact_check=True),
    "characters": Stage(
        id="characters", label="Персонажи", skill="factory-characters",
        inputs=("project.json", "bible/style-guide.md", "episodes/{ep}/script.md"),
        outputs=("bible/characters/",), pipeline_stage="characters"),
    "storyboard": Stage(
        id="storyboard", label="Раскадровка", skill="factory-storyboard",
        inputs=("project.json", "bible/style-guide.md", "bible/craft-notes.md",
                "episodes/{ep}/script.md"),
        outputs=("episodes/{ep}/shots.json",), pipeline_stage="storyboard"),
    # Имя `audio_plan`, а не `audio`: платная стадия озвучки называется
    # `audio`, и одно имя на две разные работы означало, что резолвер не может
    # назвать эту — он её и не называл никогда (ревью 2026-09-09). Скилл при
    # этом остаётся `factory-audio`: методика одна.
    "audio_plan": Stage(
        id="audio_plan", label="План звука", skill="factory-audio",
        inputs=("project.json", "bible/craft-notes.md",
                "episodes/{ep}/script.md", "episodes/{ep}/shots.json"),
        outputs=("episodes/{ep}/audio.json",), pipeline_stage="storyboard"),
}


@dataclass
class Prompt:
    """Готовый запрос к модели."""
    system: str
    user: str
    stage: Stage
    outputs: tuple[str, ...] = field(default_factory=tuple)


# --- сборка ---------------------------------------------------------------

def skill_body(repo_root: Path | str, skill: str) -> str:
    """Тело скилла без frontmatter: методика, написанная для человека и агента."""
    path = Path(repo_root) / ".claude" / "skills" / skill / "SKILL.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise StageError(f"скилл {skill} не читается: {e}") from None
    try:
        _meta, body = split_frontmatter(text, path)
    except ArtifactError:
        return text
    return body


def _resolve(paths: tuple[str, ...], episode: str | None) -> list[str]:
    out = []
    for p in paths:
        if "{ep}" in p:
            if not episode:
                continue
            p = p.replace("{ep}", episode)
        out.append(p)
    return out


def build_prompt(stage_id: str, project_dir: Path | str, repo_root: Path | str,
                 *, request: str = "", episode: str | None = None,
                 extra: str = "") -> Prompt:
    """Собрать запрос к модели для текстовой стадии.

    `extra` передаёт программные указания для стадии. `request` отображается
    в промпте под заголовком «Что просит человек».
    """
    stage = STAGES.get(stage_id)
    if stage is None:
        raise StageError(
            f"неизвестная стадия {stage_id!r}; известны: {sorted(STAGES)}")

    project_dir = Path(project_dir)
    try:
        project = load_project(project_dir / "project.json")
    except (ProjectError, OSError, ValueError) as e:
        raise StageError(f"непригодный project.json: {e}") from None

    try:
        genre = load_genre(Path(repo_root) / "knowledge", project.genre)
    except GenreError as e:
        raise StageError(str(e)) from None

    if stage.pipeline_stage and not stage_allowed(genre, stage.pipeline_stage):
        raise StageError(
            f"стадия {stage_id!r} не существует у жанра {genre['id']!r}: "
            f"его стадии — {genre['stages']}")

    genre_body = (Path(repo_root) / "knowledge" / "genres" /
                  f"{genre['id']}.md").read_text(encoding="utf-8")

    system_parts = [
        skill_body(repo_root, stage.skill),
        "## Жанр проекта\n\n" + genre_body,
    ]
    retention = _retention_rules(repo_root, stage_id, project)
    if retention:
        system_parts.append(retention)
    system_parts.append(_format_rules())
    system = "\n\n".join(system_parts)
    if project.schema_version == 2 and stage_id in _V2_SCHEMA:
        system += ("\n\n## Формат Content Factory 0.2\n\n" + _V2_SCHEMA[stage_id]
                   + " При правке сохраняй существующие ID и используй свежий ID для нового материала.")

    outputs = tuple(_resolve(stage.outputs, episode))
    user = _build_task(project_dir, project, stage, outputs, request, episode)
    if stage_id in _REFERENCE_STAGES:
        scope = _reference_scope(stage_id, episode)
        guidance = _guidance_payload(_active_guidance(project_dir, scope))
        if guidance:
            system += "\n\n" + _REFERENCE_RULES
            if stage_id == "audio_plan":
                system += _AUDIO_REFERENCE_RULES
            user += "\n\n## Визуальные ориентиры\n\n" + guidance
    if extra.strip():
        user = user + "\n\n" + extra.strip()
    if project.schema_version == 2:
        from factory.production import _redact

        user = _redact(user)
    return Prompt(system=system, user=user, stage=stage, outputs=outputs)


def _retention_rules(repo_root: Path | str, stage_id: str, project: Project) -> str:
    stage = _RETENTION_BY_STAGE.get(stage_id)
    if stage is None or project.retention_mode == "off":
        return ""

    mode = _RETENTION_BY_MODE[project.retention_mode]
    selected = ["Общие правила", mode]
    if project.genre == "educational":
        selected.append("Познавательное видео")
    elif stage_id in ("pitch", "story", "script") and project.genre in _RETENTION_STORY_GENRES:
        selected.append(_RETENTION_STORY_GENRES[project.genre])
    if project.format == "shorts_9x16":
        selected.append("Shorts")
    selected.append(stage)

    body = skill_body(repo_root, _RETENTION_SKILL)
    # Каждый раздел второго уровня в скилле можно включать отдельно.
    sections = {}
    for block in ("\n" + body).split("\n## ")[1:]:
        title, _, rules = block.partition("\n")
        sections[title.strip()] = rules.strip()

    parts = [f"## Удержание внимания — {mode}"]
    for title in selected:
        rules = sections.get(title)
        if not rules:
            raise StageError(f"скилл {_RETENTION_SKILL}: пустой или отсутствующий раздел {title!r}")
        parts.append(rules)
    return "\n\n".join(parts)


def _reference_scope(stage_id: str, episode: str | None) -> str | None:
    # Панель передаёт открытую серию и для общепроектных стадий.
    return None if stage_id in ("pitch", "story") else episode


def _active_guidance(project_dir: Path, episode: str | None) -> list[dict]:
    try:
        return references.active_guidance(project_dir, episode)
    except references.ReferenceError as exc:
        raise StageError(str(exc)) from None


def _guidance_payload(records: list[dict]) -> str:
    # Массив строк сохраняет текст и границы записей при переводах строк и кавычках.
    if not records:
        return ""
    payload = json.dumps([record["instructions"] for record in records], ensure_ascii=False, separators=(",\n", ":"))
    if len(payload) > _REFERENCE_BUDGET:
        raise StageError("Слишком много активных инструкций. Сократите их или отключите часть референсов.")
    return payload


def _format_rules() -> str:
    """Как модель обязана отдать результат."""
    return (
        "## Формат ответа\n\n"
        "Файлы отдавай блоками, каждый целиком:\n\n"
        f"```\n{FILE_OPEN} путь/от/корня/проекта.md ===\n"
        f"<содержимое файла>\n{FILE_CLOSE}\n```\n\n"
        "Путь — только из списка ожидаемых файлов задания. Ничего, кроме этих "
        "файлов, не пиши: остальное скажи обычным текстом до или после блоков.")


def _build_task(project_dir: Path, project, stage: Stage,
                outputs: tuple[str, ...], request: str,
                episode: str | None) -> str:
    parts = [f"# Задание: {stage.label}", ""]
    parts.append(f"Проект: {project.name}. Тема: {project.theme}.")
    parts.append(f"Жанр: {project.genre}. Формат: {project.format}. "
                 f"Язык контента: {project.language}.")
    if episode:
        parts.append(f"Серия: {episode}.")
    parts.append("")

    parts.append("## Входные материалы")
    inputs = _resolve(stage.inputs, episode)
    if project.schema_version == 2 and stage.id in {"storyboard", "audio_plan"}:
        inputs += [output for output in outputs if (project_dir / output).is_file()]
    for rel in inputs:
        if rel == "project.json":
            brief = _creative_fields(project.raw, _BRIEF_FIELDS)
            brief.update(visual_mode=project.visual_mode, segment_seconds=project.segment_seconds)
            if project.schema_version == 1:
                try:
                    brief["models"] = {"audio": {"tts": project.audio_model("tts")}}
                except ProjectError:
                    pass
            parts.append(f"\n### {rel}\n```\n{json.dumps(brief, ensure_ascii=False, indent=2)}\n```")
            continue
        path = project_dir / rel
        if not inside(project_dir, path):
            raise StageError(f"вход {rel} должен находиться внутри проекта")
        if rel.endswith("/"):
            listing = sorted(p.name for p in path.glob("*")) if path.is_dir() else []
            parts.append(f"\n### {rel}\n" + (", ".join(listing) or "пусто"))
            continue
        if not path.is_file():
            parts.append(f"\n### {rel}\nфайла нет")
            continue
        try:
            contents = path.read_text(encoding="utf-8").strip()
            if project.schema_version == 2 and path.name in ("shots.json", "audio.json"):
                data = _creative_plan(json.loads(contents), path.name)
                if path.name == "shots.json":
                    from factory.shots import entry_id

                    for row in data["frames"] + data["segments"]:
                        row.setdefault("id", entry_id(row))
                contents = json.dumps(data, ensure_ascii=False, indent=2)
            elif project.schema_version == 2 and path.suffix == ".md" and contents.startswith("---"):
                meta, body = split_frontmatter(contents, rel)
                front = _creative_fields(meta, _TEXT_META_FIELDS)
                contents = f"---\n{yaml.safe_dump(front, allow_unicode=True)}---\n\n{body}" if front else body
            parts.append(f"\n### {rel}\n```\n{contents}\n```")
        except (ArtifactError, OSError, ValueError, TypeError):
            parts.append(f"\n### {rel}\nфайл не читается")

    parts.append("")
    if outputs:
        parts.append("## Ожидаемые файлы")
        parts += [f"- {rel}" for rel in outputs]
    else:
        parts.append("## Файлы\n\nНичего не записывай: это разговор, а не артефакт.")

    if request.strip():
        parts.append("\n## Что просит человек\n\n" + request.strip())
    return "\n".join(parts)


def _record(record: dict, fields: tuple[str, ...]) -> dict:
    return {key: record[key] for key in fields if key in record}


def _creative_fields(record: dict, fields: tuple[str, ...]) -> dict:
    if not isinstance(record, dict):
        raise StageError("ожидалась запись плана")
    clean = {key: record[key] for key in fields if key in record and
             type(record[key]) in (str, int, float, bool, type(None))}
    characters = record.get("characters")
    if "characters" in fields and isinstance(characters, list):
        if all(isinstance(item, str) for item in characters):
            clean["characters"] = characters
    return clean


def _creative_plan(data: dict, filename: str) -> dict:
    if filename == "audio.json":
        return {key: [_creative_fields(row, _AUDIO_FIELDS) for row in data.get(key, [])] for key in _AUDIO_GROUPS}
    result = {"episode": data.get("episode") if isinstance(data.get("episode"), str) else None}
    for group, fields in (("frames", _FRAME_FIELDS), ("segments", _SHOT_FIELDS)):
        result[group] = []
        for item in data.get(group, []):
            row = _creative_fields(item, fields)
            if isinstance(item.get("camera"), dict):
                row["camera"] = _creative_fields(item["camera"], _CAMERA_FIELDS)
            result[group].append(row)
    return result


# --- вызов модели ---------------------------------------------------------

# Черновик последнего ответа стадии. Точка в начале имени — это рабочий файл, а
# не артефакт проекта: одобрять там нечего, и в перечне текстов он не нужен.
LAST_ANSWER = ".last-answer.md"


def ask(engine, system: str, user: str, *, project_dir: Path | str,
        stage_id: str, episode: str | None = None,
        model: str | None = None, effort: str | None = None) -> str:
    """Спросить движок и СОХРАНИТЬ сырой ответ рядом с проектом.

    Единственное место, где текстовая стадия зовёт движок: у ответа три
    потребителя (CLI, панель, проверка фактов), и класть черновик в каждом из
    них значило бы однажды забыть в одном.

    Зачем черновик: ответ стоит токенов, а живёт до сих пор только в журнале —
    журнал панели ограничен четырьмястами строками, и получасовой сценарий,
    не разобравшийся по формату, терял начало. Файл переживает и это, и
    закрытую вкладку.
    """
    answer = engine.complete(system, user, model=model, effort=effort)
    _save_answer(Path(project_dir), stage_id, episode, answer)
    return answer


def _save_answer(project_dir: Path, stage_id: str, episode: str | None,
                 answer: str) -> None:
    """Записать черновик ответа. Не вышло — не беда: стадия важнее черновика."""
    import datetime as dt

    target = project_dir
    if episode:
        target = target / "episodes" / episode
    head = (f"<!-- стадия {stage_id}"
            + (f" · серия {episode}" if episode else "")
            + f" · {dt.datetime.now().isoformat(timespec='seconds')} -->\n\n")
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / LAST_ANSWER).write_text(head + (answer or ""),
                                          encoding="utf-8")
    except OSError:
        pass


# --- разбор ---------------------------------------------------------------

def parse_files(answer: str) -> dict[str, str]:
    """Вытащить файлы из ответа модели."""
    files = {m.group("path").strip(): m.group("body")
             for m in _BLOCK.finditer(answer or "")}
    if not files:
        raise StageError(
            "в ответе модели нет ни одного файлового блока "
            f"({FILE_OPEN} … {FILE_CLOSE})")
    return files


def stage_versions(project_dir: Path, stage_id: str, episode: str | None) -> dict:
    """Версии входов и ожидаемых выходов перед запросом к текстовой модели."""
    stage = STAGES.get(stage_id)
    if stage is None:
        raise StageError(f"неизвестная стадия {stage_id!r}")
    paths = _resolve(stage.inputs + stage.outputs, episode)
    if "bible/characters/" in paths and episode:
        from factory.preprod import episode_cast

        paths.remove("bible/characters/")
        paths.extend(f"bible/characters/{name}.md" for name in episode_cast(project_dir, episode))
    versions = {rel: _path_version(project_dir, rel) for rel in paths}
    if stage_id in _REFERENCE_STAGES:
        scope = _reference_scope(stage_id, episode)
        versions[_REFERENCE_VERSION] = (scope, _guidance_sha(_active_guidance(project_dir, scope)))
    return versions


def _path_version(project_dir: Path, rel: str):
    path = project_dir / rel
    if not inside(project_dir, path):
        raise StageError(f"{rel}: путь должен находиться внутри проекта")
    if rel.endswith("/"):
        return {entry.name: _path_version(project_dir, rel + entry.name)
                for entry in path.iterdir() if entry.is_file()} if path.is_dir() else {}
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _guidance_sha(records: list[dict]) -> str:
    data = json.dumps([record["instructions"] for record in records], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def check_stage_versions(project_dir: Path, expected: dict, *, guidance_sha: str | None = None) -> None:
    if _REFERENCE_VERSION in expected:
        episode, before = expected[_REFERENCE_VERSION]
        actual = guidance_sha if guidance_sha is not None else _guidance_sha(_active_guidance(project_dir, episode))
        if actual != before:
            raise StageError("визуальные ориентиры изменились. Подтвердите новый запуск")
    if any(_path_version(project_dir, rel) != version for rel, version in expected.items()
           if rel != _REFERENCE_VERSION):
        raise StageError("входы или выходы текстовой стадии изменились. Подтвердите новый запуск")


@contextmanager
def _write_guidance_lock(project_dir: Path, expected: dict | None):
    if expected is None or _REFERENCE_VERSION not in expected:
        yield None
        return
    episode, _ = expected[_REFERENCE_VERSION]
    try:
        with references.guidance_snapshot(project_dir, episode) as records:
            yield _guidance_sha(records)
    except references.ReferenceError as exc:
        raise StageError(str(exc)) from None


def write_files(stage_id: str, project_dir: Path | str, files: dict[str, str],
                *, episode: str | None = None, run_id: str | None = None,
                expected: dict | None = None) -> list[str]:
    """Записать файлы стадии. Путь из ответа модели проверяется дважды.

    Данные, которые пишет модель, не становятся путями без проверки: сначала
    путь обязан входить в объявленные выходы стадии, потом — не выходить за
    корень проекта. Это то же правило, что закрыло `refs` в shots.json и `id` в
    audio.json (ревью безопасности 2026-09-05).
    """
    stage = STAGES.get(stage_id)
    if stage is None:
        raise StageError(f"неизвестная стадия {stage_id!r}")
    if not stage.outputs:
        raise StageError(
            f"стадия {stage_id!r} ничего не записывает: это разговор, "
            "а не артефакт")

    project_dir = Path(project_dir)
    allowed = _resolve(stage.outputs, episode)
    approved_paths: dict[str, str] = {}
    brief = project_dir / "project.json"
    versioned = brief.is_file() and load_project(brief).schema_version == 2

    for rel, body in files.items():
        rel = rel.strip().replace("\\", "/")
        if not _allowed(rel, allowed):
            raise StageError(
                f"стадия {stage_id!r} не пишет в {rel!r}; "
                f"разрешено: {allowed}")

        parts = [p for p in rel.split("/") if p]
        if not parts or not all(is_safe_name(p) for p in parts):
            raise StageError(f"негодный путь из ответа модели: {rel!r}")

        target = project_dir / rel
        if not inside(project_dir, target):
            raise StageError(f"путь выходит за пределы проекта: {rel!r}")

        approved_paths[rel] = body
    if versioned:
        from factory.manifest import Manifest
        from factory.preprod import artifact_state
        from factory.production import stage_text_files

        # При двух блокировках референсы берём первыми, затем манифест проекта.
        with (_write_guidance_lock(project_dir, expected) as guidance_sha,
              Manifest(project_dir / "manifest.json").edit() as live):
            if expected is not None:
                check_stage_versions(project_dir, expected, guidance_sha=guidance_sha)
            changes = {}
            for rel, body in approved_paths.items():
                target = project_dir / rel
                before = _path_version(project_dir, rel)
                if run_id is not None and rel.endswith(".md") and artifact_state(project_dir, target) == "approved":
                    continue
                if rel.startswith("bible/characters/") and _approved_shared_character(project_dir, target, episode):
                    continue
                text = _v2_file(project_dir, target, rel, body, episode)
                if rel.endswith(".json"):
                    _reserve_plan_ids(live, rel, target, json.loads(text))
                changes[target] = text.encode("utf-8")
                if run_id is None:
                    live.stage_file(target, changes[target], expected_previous_sha=before)
            if run_id is not None:
                stage_text_files(live, run_id, changes, episode=episode, stage=stage_id)
            written = [path.relative_to(project_dir).as_posix() for path in changes]
    else:
        if run_id is not None:
            raise StageError("хранимый текстовый прогон требует проекта версии 0.2")
        for rel, body in approved_paths.items():
            target = project_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_with_frontmatter(target, rel, body), encoding="utf-8")
        written = list(approved_paths)
    return list(written)


def _approved_shared_character(project_dir: Path, target: Path, episode: str | None) -> bool:
    from factory.preprod import artifact_state, episode_cast, episode_ids

    return (artifact_state(project_dir, target) == "approved"
            and any(other != episode and target.stem in episode_cast(project_dir, other)
                    for other in episode_ids(project_dir)))


def _plan_ids(raw: dict, filename: str) -> dict[str, set]:
    from factory.shots import entry_id

    groups = ("frames", "segments") if filename == "shots.json" else _AUDIO_GROUPS
    return {group: {entry_id(row) if filename == "shots.json" else row["id"] for row in raw.get(group, [])}
            for group in groups}


def _reserve_plan_ids(live, rel: str, target: Path, plan: dict) -> None:
    old = json.loads(target.read_bytes()) if target.is_file() else {}
    previous = _plan_ids(old, target.name)
    following = _plan_ids(plan, target.name)
    history = live.data.setdefault("plan_ids", {}).setdefault(rel, {})
    used = {group: set(history.get(group, [])) | previous[group] for group in previous}
    for group, ids in following.items():
        retired = ids - previous[group]
        if retired & set().union(*used.values()):
            raise StageError(f"{rel}: нельзя повторно использовать удалённый ID или менять роль записи")
        _check_renamed_ids(rel, target.name, group, old, plan, previous[group], ids)
        history[group] = sorted(used[group] | ids)


def _check_renamed_ids(rel: str, filename: str, group: str, old: dict, plan: dict,
                       before: set, after: set) -> None:
    if not (before - after and after - before):
        return
    from factory.shots import entry_id

    def row_contents(raw):
        return {(entry_id(row) if filename == "shots.json" else row["id"]):
                {key: value for key, value in row.items() if key not in {"id", "n"}}
                for row in _creative_plan(raw, filename)[group]}

    old_rows, new_rows = row_contents(old), row_contents(plan)
    if any(old_rows[dropped] == new_rows[added] for dropped in before - after for added in after - before):
        raise StageError(f"{rel}: у существующей записи должен сохраняться постоянный ID")


def _v2_file(project_dir: Path, target: Path, rel: str, body: str, episode: str | None) -> str:
    from factory.audio_plan import load_audio_plan
    from factory.shots import entry_id, is_plan_id, load_shots

    if not rel.endswith(".json"):
        text = _with_frontmatter(target, rel, body)
        proposed, content = split_frontmatter(text.replace("\r\n", "\n"), rel)
        prior = target.read_text(encoding="utf-8") if target.is_file() else ""
        old_meta = split_frontmatter(prior, rel)[0] if prior.startswith("---") else {}
        if target.name == "script.md" and "characters" in proposed:
            cast = proposed["characters"]
            if not isinstance(cast, list) or not all(is_plan_id(name) for name in cast) or len(set(cast)) != len(cast):
                raise StageError(f"{rel}: перечислите уникальные постоянные ID персонажей")
        meta = {**old_meta, **_creative_fields(proposed, _TEXT_META_FIELDS)}
        expected_kind = "character" if rel.startswith("bible/characters/") else target.stem
        meta["kind"] = expected_kind
        meta["status"] = "draft"
        for key in _APPROVAL_FIELDS:
            meta.pop(key, None)
        if rel.startswith("bible/characters/"):
            from factory.preprod import episode_cast

            identifier = target.stem
            if not is_plan_id(identifier) or target.suffix != ".md" or not episode or (
                    identifier not in episode_cast(project_dir, episode)):
                raise StageError(f"{rel}: нужна карточка с ID персонажа из сценария")
            meta["id"] = identifier
        return f"---\n{yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)}---\n\n{content}\n"

    try:
        raw = json.loads(body)
        old = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
        if not isinstance(raw, dict):
            raise ValueError("ожидается объект JSON")
        data = _creative_plan(raw, target.name)
        data["schema_version"] = 2
        if target.name == "shots.json":
            existing = any(isinstance(row, dict) and "id" in row
                           for group in ("frames", "segments") for row in old.get(group, []))
            for group, prefix in (("frames", "frame"), ("segments", "segment")):
                previous = {row["n"]: row for row in old.get(group, [])}
                for row in data.get(group, []):
                    if "id" not in row:
                        if existing:
                            raise ValueError("при правке у каждой записи должен быть постоянный ID")
                        known = previous.get(row.get("n"))
                        row["id"] = entry_id(known) if known else f"{prefix}-{uuid4().hex[:12]}"
            data["episode"] = data.get("episode") or episode
        _preserve_author_choices(data, old, target.name)
        text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with TemporaryDirectory() as test:
            probe = Path(test) / target.name
            probe.write_text(text, encoding="utf-8")
            if target.name == "shots.json":
                load_shots(probe, project_dir, episode, check_ref_files=False)
            else:
                shots = load_shots(target.with_name("shots.json"), project_dir, episode, check_ref_files=False)
                load_audio_plan(probe, shots, schema_version=2)
        return text
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise StageError(f"{rel}: {exc}") from None


def _preserve_author_choices(data: dict, old: dict, filename: str) -> None:
    """Текстовая модель редактирует замысел. Согласие на медиа остаётся за автором."""
    choices = ("refs", "sound", "lora_exception") if filename == "shots.json" else ("voice", "envelope", "process")
    groups = ("frames", "segments") if filename == "shots.json" else _AUDIO_GROUPS
    previous = _creative_plan(old, filename)
    for group in groups:
        from factory.shots import entry_id

        is_shots = filename == "shots.json"
        stored = {(entry_id(row) if is_shots else row.get("id")): row for row in old.get(group, [])}
        intents = {(entry_id(row) if is_shots else row.get("id")): row for row in previous[group]}
        for row in data[group]:
            identifier = row.get("id")
            if not isinstance(identifier, str) or identifier not in stored or identifier not in intents:
                continue
            old_row = intents[identifier]
            if not is_shots and any(row.get(key) != old_row.get(key) for key in ("speaker_id", "speaker", "segment_id")):
                continue
            source = stored[identifier]
            row.update(_record(source, choices))
            if (isinstance(row.get("camera"), dict) and isinstance(source.get("camera"), dict)
                    and row["camera"] == _record(source["camera"], _CAMERA_FIELDS)):
                row["camera"].update(_record(source["camera"], ("recipe", "recipe_id", "recipe_version")))


def _allowed(rel: str, allowed: list[str]) -> bool:
    for pattern in allowed:
        if pattern.endswith("/"):
            if rel.startswith(pattern):
                return True
        elif rel == pattern:
            return True
    return False


def _with_frontmatter(target: Path, rel: str, body: str) -> str:
    """Артефакт сохраняется черновиком, а чужой frontmatter — сохраняется.

    `status: approved` ставит ТОЛЬКО `factory.py approve` — правило спеки
    пре-продакшна. Стадия, которая сама себя одобряет, обесценивает чекпоинт.
    JSON-файлы (shots.json, audio.json) frontmatter не имеют и пишутся как есть.

    Frontmatter УЖЕ СУЩЕСТВУЮЩЕГО файла переносится в новую версию, когда модель
    вернула одно тело. Причина конкретная: проверка фактов правит текст сценария
    точечно и frontmatter не пишет вовсе, а в нём живёт поле `characters` —
    состав серии. Затереть его значит отправить персонажа в платную генерацию без
    карточки и без референса, и ни один гейт этого не поймает: он просто не
    узнает, что такой персонаж существует. Правка тела при этом честно ломает
    `content_sha`, и уже одобренный артефакт становится `stale_self` — то есть
    просит перечитать себя заново, как и должен.
    """
    text = body.strip("\n") + "\n"
    if rel.endswith(".json") or text.lstrip().startswith("---"):
        return text
    try:
        meta, _old_body = split_frontmatter(target.read_text(encoding="utf-8"),
                                            target)
    except (ArtifactError, OSError):
        meta = {}
    if not meta:
        return f"---\nstatus: draft\n---\n{text}"
    meta.setdefault("status", "draft")
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).rstrip("\n")
    return f"---\n{front}\n---\n{text}"
