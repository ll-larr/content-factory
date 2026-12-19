"""Текстовые стадии: промпт из скилла и разбор ответа модели.

Методику из скиллов получает каждый текстовый движок.
"""
import json
from pathlib import Path

import pytest
import text_stage

from factory.text import stages

REPO = Path(__file__).resolve().parents[1]
RETENTION_HEADING = "## Удержание внимания"

ANSWER = """Готово, вот файлы.

=== FILE: bible/idea.md ===
Смотрительница маяка и жестяная ворона.
=== END FILE ===

=== FILE: bible/style-guide.md ===
Холодный свет, тёплая жесть.
=== END FILE ===
"""


@pytest.fixture
def project(tmp_path):
    pdir = tmp_path / "проект"
    (pdir / "bible").mkdir(parents=True)
    (pdir / "episodes" / "ep01").mkdir(parents=True)
    (pdir / "project.json").write_text(json.dumps({
        "name": "проект", "type": "series", "genre": "animation",
        "theme": "маяк", "episodes": 1, "episode_duration_sec": 60,
        "language": "ru",
        "models": {"image": {"model": "z_image_turbo"},
                   "video": {"model": "vidu_q2_turbo"}},
    }, ensure_ascii=False), encoding="utf-8")
    (pdir / "bible" / "idea.md").write_text(
        "---\nstatus: draft\n---\nстарая идея\n", encoding="utf-8")
    return pdir


# --- описание стадий -------------------------------------------------------

def test_every_stage_points_at_an_existing_skill():
    for stage in stages.STAGES.values():
        path = REPO / ".claude" / "skills" / stage.skill / "SKILL.md"
        assert path.is_file(), stage.skill


def test_stages_cover_the_text_half():
    assert set(stages.STAGES) >= {"pitch", "story", "script", "characters",
                                  "storyboard", "audio_plan"}


# --- сборка промпта --------------------------------------------------------

def test_prompt_carries_skill_body_not_frontmatter(project):
    built = stages.build_prompt("pitch", project, REPO, request="давай про маяк")

    assert "Питч (три варианта идеи)" in built.system
    assert "name: factory-pitch" not in built.system, "frontmatter скилла машине не нужен"


def test_prompt_carries_genre_card(project):
    built = stages.build_prompt("story", project, REPO, request="")
    assert "Мультфильм" in built.system
    assert "canonical:appearance" in built.system or "каноническая внешность" in built.system


def test_prompt_carries_input_artifacts(project):
    built = stages.build_prompt("story", project, REPO, request="")
    assert "старая идея" in built.user
    assert "маяк" in built.user, "тема проекта — часть задания"


def test_prompt_carries_human_request(project):
    built = stages.build_prompt("story", project, REPO, request="больше про ворону")
    assert "больше про ворону" in built.user


def test_prompt_names_expected_output_files(project):
    """Модель должна знать, какие файлы от неё ждут, иначе ответит прозой."""
    built = stages.build_prompt("story", project, REPO, request="")
    assert "bible/idea.md" in built.user
    assert "=== FILE:" in built.system


def test_unknown_stage_is_rejected(project):
    with pytest.raises(stages.StageError):
        stages.build_prompt("нет-такой", project, REPO, request="")


def test_stage_absent_in_genre_is_rejected(project):
    """У познавательного нет персонажей — стадию нельзя даже собрать."""
    _update_brief(project, genre="educational")

    with pytest.raises(stages.StageError) as e:
        stages.build_prompt("characters", project, REPO, request="")
    assert "educational" in str(e.value)


def _update_brief(project, **changes):
    path = project / "project.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("version", [1, 2])
def test_brief_without_retention_mode_uses_natural(project, version):
    _update_brief(project, schema_version=version)
    old_brief = stages.build_prompt("script", project, REPO, episode="ep01")

    _update_brief(project, retention_mode="natural")
    assert old_brief == stages.build_prompt("script", project, REPO, episode="ep01")
    assert f"{RETENTION_HEADING} — Естественное" in old_brief.system


@pytest.mark.parametrize(("mode", "label", "rule"), [
    ("natural", "Естественное", "Дополнительная интрига необязательна"),
    ("enhanced", "Усиленное", "цепочку связанных вопросов и промежуточных ответов"),
    ("maximum", "Максимальное", "цепочкой коротких самостоятельных ответов"),
])
def test_pitch_gets_only_selected_retention_mode(project, mode, label, rule):
    _update_brief(project, retention_mode=mode)
    prompt = stages.build_prompt("pitch", project, REPO)

    assert f"{RETENTION_HEADING} — {label}" in prompt.system
    for candidate in ("Дополнительная интрига необязательна",
                      "цепочку связанных вопросов и промежуточных ответов",
                      "цепочкой коротких самостоятельных ответов"):
        assert (candidate in prompt.system) == (candidate == rule)
    assert "name: factory-story-loops" not in prompt.system
    assert "На ночном рынке девочка" not in prompt.system
    assert prompt.outputs == ()


@pytest.mark.parametrize(("stage_id", "rule"), [
    ("pitch", "В каждом варианте обозначь цель"),
    ("story", "Подготовь значимые развязки ранними деталями"),
    ("script", "какой исход он предскажет по ранней"),
    ("storyboard", "момент раскрытия из утверждённого сценария"),
    ("audio_plan", "Сохрани утверждённые реплики"),
])
def test_retention_targets_stage_and_preserves_output_contract(project, stage_id, rule):
    _update_brief(project, schema_version=2, retention_mode="maximum")
    args = {"episode": "ep01", "request": "Дай дождю звучать тише"}
    enabled = stages.build_prompt(stage_id, project, REPO, **args)
    _update_brief(project, retention_mode="off")
    off = stages.build_prompt(stage_id, project, REPO, **args)

    heading = f"\n\n{RETENTION_HEADING} — Максимальное\n\n"
    prefix, _, after_heading = enabled.system.partition(heading)
    rules, format_heading, format_rules = after_heading.partition("\n\n## Формат ответа")
    rules = " ".join(rules.split())
    assert rule in rules
    assert "Текущий запрос автора имеет приоритет" in rules
    assert "хронометраж" in rules and "существующие ID" in rules
    assert prefix + format_heading + format_rules == off.system
    assert enabled.user == off.user and args["request"] in enabled.user
    assert enabled.outputs == off.outputs


@pytest.mark.parametrize(("stage_id", "genre", "mode"), [
    ("script", "animation", "off"),
    ("characters", "animation", "maximum"),
    ("research", "educational", "maximum"),
    ("factcheck", "educational", "maximum"),
])
def test_disabled_or_excluded_stage_preserves_old_prompt_without_reading_retention_skill(
        project, monkeypatch, stage_id, genre, mode):
    _update_brief(project, genre=genre, retention_mode=mode)
    read_skill = stages.skill_body
    skill = stages.STAGES[stage_id].skill

    def read_stage_skill(repo_root, name):
        assert name == skill
        return read_skill(repo_root, name)

    monkeypatch.setattr(stages, "skill_body", read_stage_skill)
    prompt = stages.build_prompt(stage_id, project, REPO, episode="ep01")

    genre_card = REPO / "knowledge" / "genres" / f"{genre}.md"
    assert prompt.system == "\n\n".join([
        read_skill(REPO, skill),
        "## Жанр проекта\n\n" + genre_card.read_text(encoding="utf-8"),
        stages._format_rules(),
    ])
    assert RETENTION_HEADING not in prompt.user


def test_retention_applies_educational_and_shorts_rules(project):
    _update_brief(project, type="shorts", genre="educational", duration_sec=30,
                  retention_mode="maximum")
    prompt = stages.build_prompt("script", project, REPO, episode="ep01")
    rules = prompt.system.split(RETENTION_HEADING, 1)[1].split("## Формат ответа", 1)[0]

    assert "В первые секунды" in rules
    assert "проверяемый вопрос" in rules and "обозначай неопределённость" in rules
    assert "Сосредоточь короткую историю на одном ясном вопросе или цели" in rules
    assert '"duration_sec": 30' in prompt.user


@pytest.mark.parametrize("genre", ["animation", "anime", "live_action", "educational"])
@pytest.mark.parametrize("stage_id", ["pitch", "story", "script", "storyboard", "audio_plan"])
def test_retention_selects_genre_rules_for_current_stage(project, genre, stage_id):
    _update_brief(project, genre=genre, retention_mode="enhanced")
    prompt = stages.build_prompt(stage_id, project, REPO, episode="ep01")
    rules = prompt.system.split(RETENTION_HEADING, 1)[1].split("## Формат ответа", 1)[0]

    for rule_genre, marker in (
        ("animation", "на визуальной загадке или действии"),
        ("anime", "передавая их через паузы и реакции"),
        ("live_action", "из конфликта интересов и скрытых мотивов"),
        ("educational", "Выбирай проверяемый вопрос"),
    ):
        expected = genre == rule_genre and (genre == "educational" or stage_id in ("pitch", "story", "script"))
        assert (marker in rules) == expected


# --- разбор ответа ---------------------------------------------------------

def test_parses_file_blocks():
    files = stages.parse_files(ANSWER)
    assert files["bible/idea.md"].strip().startswith("Смотрительница")
    assert "Холодный свет" in files["bible/style-guide.md"]


def test_answer_without_blocks_is_an_error():
    with pytest.raises(stages.StageError):
        stages.parse_files("просто текст без файлов")


def test_write_files_refuses_paths_outside_stage_outputs(project):
    """Модель пишет только туда, куда стадии положено, — и никуда больше."""
    with pytest.raises(stages.StageError):
        stages.write_files("story", project, {"secrets.txt": "у"})


def test_write_files_refuses_escaping_paths(project):
    with pytest.raises(stages.StageError):
        stages.write_files("story", project, {"../../etc/passwd": "у"})


def test_write_files_saves_declared_outputs(project):
    written = stages.write_files("story", project, stages.parse_files(ANSWER))

    assert (project / "bible" / "idea.md").read_text(encoding="utf-8").count(
        "Смотрительница") == 1
    assert set(written) == {"bible/idea.md", "bible/style-guide.md"}


def test_written_artifact_keeps_draft_frontmatter(project):
    """status ставит только approve — стадия пишет черновик, а не одобренное."""
    stages.write_files("story", project, stages.parse_files(ANSWER))

    body = (project / "bible" / "idea.md").read_text(encoding="utf-8")
    assert "status: draft" in body


def test_pitch_writes_nothing(project):
    """Питч — разговор: пока вариант не выбран, записывать нечего."""
    assert stages.STAGES["pitch"].outputs == ()
    with pytest.raises(stages.StageError):
        stages.write_files("pitch", project, {"bible/idea.md": "x"})


# --- сырой ответ стадии остаётся на диске (2026-09-09) ---------------------

class SavingEngine:
    name = "fake"
    label = "фейковый движок"

    def __init__(self, answer="=== FILE: bible/idea.md ===\nтело\n=== END FILE ==="):
        self.answer = answer

    def complete(self, system, user, *, model=None, effort=None):
        return self.answer


@pytest.mark.parametrize("engine_name", ["claude-code", "codex", "openrouter"])
def test_text_stage_cli_sends_same_retention_prompt_to_each_engine(project, monkeypatch, engine_name):
    _update_brief(project, retention_mode="enhanced")
    expected = stages.build_prompt("pitch", project, REPO)
    sent = []

    class Engine(SavingEngine):
        def complete(self, system, user, **kwargs):
            sent.append((system, user))
            return "Варианты питча"

    def pick_engine(name):
        assert name == engine_name
        return Engine()

    monkeypatch.setattr(text_stage, "pick_engine", pick_engine)
    monkeypatch.setattr(text_stage, "load_env", lambda _: None)
    assert text_stage.main(["--project", str(project), "--stage", "pitch", "--engine", engine_name]) == 0
    assert sent == [(expected.system, expected.user)]
    assert f"{RETENTION_HEADING} — Усиленное" in expected.system


def test_answer_is_saved_next_to_the_project(project):
    """За ответ уже заплачено токенами: он не должен жить только в консоли."""
    answer = stages.ask(SavingEngine(), "система", "задание",
                        project_dir=project, stage_id="story")

    saved = project / stages.LAST_ANSWER
    assert answer in saved.read_text(encoding="utf-8")
    assert "story" in saved.read_text(encoding="utf-8"), "видно, чей это ответ"


def test_episode_answer_is_saved_inside_the_episode(project):
    stages.ask(SavingEngine(), "система", "задание", project_dir=project,
               stage_id="script", episode="ep01")

    assert (project / "episodes" / "ep01" / stages.LAST_ANSWER).is_file()


def test_saving_never_breaks_the_stage(project, monkeypatch):
    """Не записался черновик — стадия всё равно должна отдать ответ."""
    def boom(*a, **k):
        raise OSError("диск только для чтения")

    monkeypatch.setattr(stages.Path, "write_text", boom)

    assert stages.ask(SavingEngine("ответ"), "с", "з", project_dir=project,
                      stage_id="story") == "ответ"
