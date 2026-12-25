"""Тесты панели управления (scripts/factory/webapp.py).

HTTP здесь не поднимается: проверяется чистая логика — сбор состояния проекта,
действия и containment при отдаче файлов. Сервер (scripts/serve.py) остаётся
тонкой обёрткой над этими функциями.
"""
import json
from pathlib import Path

import pytest

from factory import webapp

# Панель работает из корня репозитория; тесты чдирят в tmp, поэтому
# карточки моделей передаются явным путём.
KNOWLEDGE = Path(__file__).resolve().parents[1] / "knowledge"
REPO_ROOT = Path(__file__).resolve().parents[1]
from factory.manifest import Manifest

PROJECT = {
    "name": "pilot", "type": "animated_series", "theme": "маяк",
    "audience": "9-12", "episodes": 1, "episode_duration_sec": 60,
    "language": "ru", "budget_usd": 20.0,
    "models": {"image": {"model": "z_image_turbo", "provider": "wavespeed"},
               "video": {"model": "seedance_2_0", "provider": "wavespeed"}},
}


@pytest.fixture
def root(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    (projects / "pilot" / "episodes" / "ep01").mkdir(parents=True)
    (projects / "pilot" / "project.json").write_text(
        json.dumps(PROJECT, ensure_ascii=False), encoding="utf-8")
    (projects / "pilot" / "episodes" / "ep01" / "shots.json").write_text(json.dumps({
        "episode": "ep01",
        "frames": [{"n": 1, "prompt": "a"}, {"n": 2, "prompt": "b"}],
        "segments": [{"n": 1, "start_frame": 1, "prompt": "m"}],
    }), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return projects


# --- список проектов -------------------------------------------------------

def test_list_projects(root):
    assert webapp.list_projects(root) == ["pilot"]


def test_list_projects_skips_dirs_without_brief(root):
    (root / "мусор").mkdir()
    assert webapp.list_projects(root) == ["pilot"]


# --- состояние проекта -----------------------------------------------------

def test_overview_reports_type_and_budget(root):
    data = webapp.project_overview(root / "pilot")
    assert data["type"] == "animated_series"
    assert data["budget"]["limit"] == 20.0
    assert data["budget"]["spent"] == 0.0


def test_overview_lists_episodes_and_items(root):
    m = Manifest(root / "pilot" / "manifest.json")
    m.add("ep01/storyboard/001", kind="frame")
    m.set_status("ep01/storyboard/001", "generating")
    m.set_status("ep01/storyboard/001", "generated", file="x.png")
    m.save()
    data = webapp.project_overview(root / "pilot")
    ep = data["episodes"][0]
    assert ep["id"] == "ep01"
    waiting = [i for i in ep["items"] if i["status"] == "generated"]
    assert waiting and waiting[0]["id"] == "ep01/storyboard/001"


def test_overview_reports_next_stage(root):
    data = webapp.project_overview(root / "pilot")
    # бесплатная половина не закрыта — резолвер зовёт на story
    assert data["next"]["stage"] == "story"


def _production_project(root):
    webapp.create_project(root, {"name": "production-fixture", "genre": "live_action", "theme": "Дождь",
                                 "format": "wide_16x9", "episodes": 1, "episode_duration_sec": 5}, KNOWLEDGE)
    project = root / "production-fixture"
    webapp.set_project_settings(project, {"autonomy": "full", "bypass_permission": True})
    return project


class ProductionRunner:
    def __init__(self):
        self.started = []

    def is_running(self):
        return False

    def start(self, cmd, meta):
        self.started.append((cmd, meta))
        return meta


@pytest.mark.parametrize(("override", "bypass"), [({}, True), ({"bypass_permission": False}, False)])
def test_panel_full_start_pins_project_bypass_or_explicit_override(root, override, bypass):
    project = _production_project(root)
    runner = ProductionRunner()
    with pytest.raises(webapp.WebappError, match="серии"):
        webapp.start_production(runner, project, {"mode": "full"})

    payload = {"mode": "full", "episodes": ["ep01"], **override}
    run = webapp.start_production(runner, project, payload)["run"]
    assert run["bypass_permission"] is bypass
    with pytest.raises(webapp.WebappError, match="прогон|задач"):
        webapp.start_production(runner, project, payload)
    assert len(runner.started) == 1


def test_checkpoint_start_binds_stage_to_run_record(root):
    project = _production_project(root)
    runner = ProductionRunner()
    run = webapp.start_production(runner, project, {"episode": "ep01", "stage": "storyboard",
                                                    "bypass_permission": False})["run"]
    assert run["stage"] == "storyboard_generate"
    assert run["item_id"] is None


def test_panel_plan_quote_uses_a_single_read_and_redacts_machine_values(root, monkeypatch):
    from factory import production, production_plan

    project = _production_project(root)
    directory = project / "episodes" / "ep01"
    secret = "local-test-secret-value"
    monkeypatch.setenv("CONTENT_FACTORY_TEST_API_KEY", secret)
    (directory / "shots.json").write_text(json.dumps({
        "episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": f"Draw a light {secret} C:\\private\\voice.wav"}],
    }), encoding="utf-8")
    (directory / "audio.json").write_text("{}", encoding="utf-8")
    build = production_plan.build_plan
    reads = []

    def counted(*args, **kwargs):
        reads.append(args)
        return build(*args, **kwargs)

    monkeypatch.setattr(production_plan, "build_plan", counted)
    monkeypatch.setattr(production, "build_plan", counted)
    combined = webapp.production_plan_view(project, "ep01")
    assert len(reads) == 1
    assert combined["plan"]["plan_sha"] == combined["preview"]["plan_sha"]
    assert secret not in json.dumps(combined)
    assert "private" not in json.dumps(combined)


def test_wavespeed_auto_panel_uses_supported_durations_and_quotes_end_frame(root, tmp_path):
    from factory.models import find_card
    from factory.project import WAVESPEED_AUTO_MODELS
    from test_production_plan import accept, png, write

    project = _production_project(root)
    pairs = {role: {"provider": "wavespeed", "model": model} for role, model in WAVESPEED_AUTO_MODELS.items()}
    webapp.set_project_models(project, pairs, KNOWLEDGE)
    empty = webapp.production_plan_view(project, "ep01")
    assert empty["plan"]["shots_plan_exists"] is False
    assert empty["launch"]["autonomy"] == "full" and empty["launch"]["bypass_permission"] is True
    for role, pair in pairs.items():
        assert empty["launch"]["models"][role] == {**pair, "model_label": "Авто по жанру и сцене"}

    durations = webapp.project_overview(project, KNOWLEDGE)["segment_options"]
    assert 5 in durations and durations == sorted(set(durations))
    with pytest.raises(webapp.WebappError, match="WaveSpeed поддерживает длительности"):
        webapp.set_project_settings(project, {"segment_seconds": max(durations) + 1}, KNOWLEDGE)
    webapp.set_project_settings(project, {"segment_seconds": 5}, KNOWLEDGE)

    directory = project / "episodes" / "ep01"
    write(directory / "shots.json", {"episode": "ep01",
          "frames": [{"n": 1, "id": "door", "prompt": "Station entrance"},
                     {"n": 2, "id": "light", "prompt": "Platform in the morning"}],
          "segments": [{"n": 1, "id": "arrive", "start_frame_id": "door", "end_frame_id": "light", "prompt": "Move inside"}]})
    write(directory / "audio.json", {})
    for name in ("door", "light"):
        accept(project, f"ep01/storyboard/{name}", png(tmp_path / f"{name}.png"))

    combined = webapp.production_plan_view(project, "ep01")
    item_id = "ep01/segments/arrive"
    unit = next(unit for unit in combined["plan"]["units"] if unit["item_id"] == item_id)
    item = next(item for item in combined["preview"]["items"] if item["item_id"] == item_id)
    assert combined["plan"]["plan_sha"] == combined["preview"]["plan_sha"]
    assert unit["model_auto"] == WAVESPEED_AUTO_MODELS["video"] and unit["model_reason"]
    assert unit["model"] != unit["model_auto"]
    card = find_card(KNOWLEDGE, unit["model"])
    assert unit["model_label"] == card["display_name"]
    assert card["providers"]["wavespeed"]["supports_start_end"] is True
    assert item["estimate_usd"] > 0
    assert {entry["field"] for entry in item["inputs"]} >= {"start_frame", "end_frame"}
    assert webapp.project_overview(project, KNOWLEDGE)["episodes"][0]["production"]["statuses"][item_id] == "ready"

    estimate = webapp.episode_estimate(project, "ep01", KNOWLEDGE)
    row = next(row for row in estimate["rows"] if row["item_id"] == item_id)
    assert row["cost"] == item["estimate_usd"]
    for key in ("model", "model_label", "model_reason", "model_auto"):
        assert row[key] == item[key] == unit[key]

    webapp.set_project_models(project, {"video": {"model": "grok_video_v15", "provider": "wavespeed"}}, KNOWLEDGE)
    manual = webapp.production_plan_view(project, "ep01")
    item = next(item for item in manual["preview"]["items"] if item["item_id"] == item_id)
    assert item["model"] == "grok_video_v15" and not item["model_auto"]
    assert item["status"] == "blocked" and item["estimate_usd"] is None
    assert any("конечный кадр" in problem or "end frame" in problem for problem in item["problems"])


def test_public_report_preserves_source_links_and_redacts_local_paths(monkeypatch):
    from factory.production_web import _safe_data

    secret = "typesafe-fixture-secret-19"
    monkeypatch.setenv("TYPESAFE_API_KEY", secret)
    sources = ["https://www.nasa.gov/history/example-1", "http://example.org/a-/b?q=ok",
               "www.example.org/a/b?q=ok"]
    paths = ["C:/private/brief.md", r"X:\dir\voice.wav", r"\\server\share\picture.png",
             "file:///C:/private/map.md", "/home/private/settings.json"]
    result = _safe_data({"sources": sources, "paths": paths, "with_secret": f"https://example.org/a?k={secret}",
                         "with_path": "https://example.org/a?path=/home/private/settings.json"})

    assert result["sources"] == sources
    assert result["paths"] == ["[локальный путь]"] * len(paths)
    assert result["with_secret"] == "https://example.org/a?k=[настройка машины]"
    assert result["with_path"] == "https://example.org/a?path=[локальный путь]"


# --- отдача файлов: containment -------------------------------------------

def test_media_path_inside_project(root):
    f = root / "pilot" / "episodes" / "ep01" / "shots.json"
    assert webapp.media_path(root / "pilot", "episodes/ep01/shots.json") == f


def test_media_path_rejects_traversal(root):
    # панель отдаёт файлы по HTTP: ../ в запросе не должен вытаскивать чужое
    with pytest.raises(webapp.WebappError):
        webapp.media_path(root / "pilot", "../../../CLAUDE.md")


def test_media_path_rejects_absolute(root):
    with pytest.raises(webapp.WebappError):
        webapp.media_path(root / "pilot", "C:/Windows/win.ini")


def test_media_path_rejects_missing(root):
    with pytest.raises(webapp.WebappError):
        webapp.media_path(root / "pilot", "episodes/ep01/нет.png")


# --- действия --------------------------------------------------------------

def test_review_action_accepts(root):
    m = Manifest(root / "pilot" / "manifest.json")
    m.add("ep01/storyboard/001", kind="frame")
    m.set_status("ep01/storyboard/001", "generating")
    m.set_status("ep01/storyboard/001", "generated")
    m.save()
    webapp.review_action(root / "pilot", "ep01/storyboard/001", "accept", None)
    assert Manifest(root / "pilot" / "manifest.json").get(
        "ep01/storyboard/001")["status"] == "done"


def test_review_action_rejects_unknown_action(root):
    with pytest.raises(webapp.WebappError, match="действие"):
        webapp.review_action(root / "pilot", "ep01/storyboard/001", "удалить", None)


def test_review_action_requires_reason_for_reject(root):
    m = Manifest(root / "pilot" / "manifest.json")
    m.add("ep01/storyboard/001", kind="frame")
    m.set_status("ep01/storyboard/001", "generating")
    m.set_status("ep01/storyboard/001", "generated")
    m.save()
    with pytest.raises(webapp.WebappError, match="причин"):
        webapp.review_action(root / "pilot", "ep01/storyboard/001", "reject", "")


def test_artifacts_use_same_list_as_cli(root):
    # Панель перечисляла артефакты своим глобом bible/*.md и показывала
    # craft-notes.md как broken: это не frontmatter-артефакт. Список общий.
    (root / "pilot" / "bible").mkdir(parents=True, exist_ok=True)
    (root / "pilot" / "bible" / "craft-notes.md").write_text(
        "# Правила ремесла", encoding="utf-8")
    data = webapp.project_overview(root / "pilot")
    paths = [a["path"] for a in data["artifacts"]]
    assert "bible/craft-notes.md" not in paths
    assert "bible/idea.md" in paths


def test_manifest_file_path_is_read_relative_to_repo_root(root, monkeypatch):
    """Манифест хранит путь от КОРНЯ репозитория, не от каталога проекта.

    Генератор запускается из корня, поэтому в манифесте лежит
    `projects/pilot/...`. Считать его относительным к проекту значит получить
    `projects/pilot/projects/pilot/...` — панель показывала битые картинки.
    """
    ref = root / "pilot" / "bible" / "characters"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / "Мурзик-ref.png").write_bytes(b"png")
    m = Manifest(root / "pilot" / "manifest.json")
    m.add("bible/characters/Мурзик", kind="character_ref")
    m.set_status("bible/characters/Мурзик", "generating")
    m.set_status("bible/characters/Мурзик", "generated",
                 file="projects/pilot/bible/characters/Мурзик-ref.png")
    m.save()
    data = webapp.project_overview(root / "pilot")
    assert data["character_refs"][0]["file"] == \
        "bible/characters/Мурзик-ref.png"


def test_manifest_file_outside_project_is_not_served(root):
    outside = root.parent / "чужое.png"
    outside.write_bytes(b"png")
    m = Manifest(root / "pilot" / "manifest.json")
    m.add("bible/characters/Чужой", kind="character_ref")
    m.set_status("bible/characters/Чужой", "generating")
    m.set_status("bible/characters/Чужой", "generated", file=str(outside))
    m.save()
    data = webapp.project_overview(root / "pilot")
    assert data["character_refs"][0]["file"] is None


# --- запуск стадий из панели ----------------------------------------------

class FakeRunner:
    """Реестр задач без подпроцессов: важна команда, а не её выполнение."""

    def __init__(self, busy=False):
        self.busy = busy
        self.started = None

    def is_running(self):
        return self.busy

    def start(self, cmd, meta=None):
        if self.busy:
            from factory.tasks import TaskBusyError
            raise TaskBusyError("идёт стадия segments: дождись её или отмени")
        self.started = (cmd, meta)
        return {"id": "abc", "status": "running", **(meta or {})}


def test_run_stage_rejects_unknown_stage(root):
    """Имя стадии приходит из браузера и сверяется с закрытым списком."""
    with pytest.raises(webapp.WebappError):
        webapp.run_stage(FakeRunner(), root, "pilot", "ep01", "rm -rf /")


def test_run_stage_rejects_unsafe_project_name(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_stage(FakeRunner(), root, "../secrets", "ep01", "segments")


def test_run_stage_rejects_unsafe_episode(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_stage(FakeRunner(), root, "pilot", "../../etc", "segments")


def test_run_stage_rejects_missing_project(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_stage(FakeRunner(), root, "нет-такого", "ep01", "segments")


def test_run_stage_builds_generate_batch_command(root):
    runner = FakeRunner()
    webapp.run_stage(runner, root, "pilot", "ep01", "segments")

    cmd, meta = runner.started
    assert cmd[1].endswith("generate_batch.py")
    assert "--stage" in cmd and "segments" in cmd
    assert "--episode" in cmd and "ep01" in cmd
    # Смету панель показала до запуска, второй вопрос в терминале некому увидеть.
    assert "--yes" in cmd
    assert meta["stage"] == "segments"


def test_run_stage_render_uses_render_script(root):
    runner = FakeRunner()
    webapp.run_stage(runner, root, "pilot", "ep01", "render")

    cmd, meta = runner.started
    assert cmd[1].endswith("render.py")
    assert "--yes" not in cmd          # render ничего не тратит и не спрашивает
    assert meta["kind"] == "render"


def test_run_stage_while_busy_explains_what_is_running(root):
    with pytest.raises(webapp.WebappError) as e:
        webapp.run_stage(FakeRunner(busy=True), root, "pilot", "ep01", "audio")
    assert "segments" in str(e.value)


# --- смета -----------------------------------------------------------------

def test_refs_have_a_price_before_shots_and_are_shared_across_episodes(root):
    p = root / "pilot"
    (p / "episodes/ep01/shots.json").unlink()
    _retype(root, episodes=2)
    for ep in ("ep01", "ep02"):
        script = p / "episodes" / ep / "script.md"
        script.parent.mkdir(exist_ok=True)
        script.write_text("---\ncharacters: [Ann]\n---\nTest", encoding="utf-8")
    estimate = webapp.episode_estimate(p, "ep01", KNOWLEDGE)
    assert estimate["rows"][0]["stage"] == "characters"
    assert estimate["total"] > 0
    assert webapp.project_estimate(p, KNOWLEDGE)["total"] == estimate["total"]
    m = Manifest(p / "manifest.json")
    for name in ("Ann", "Bob"):
        key = f"bible/characters/{name}"
        m.add(key, "character_ref")
        m.set_status(key, "generating")
        m.set_status(key, "generated")
    m.save()
    overview = webapp.project_overview(p, KNOWLEDGE)
    assert [i["id"] for i in overview["episodes"][0]["items"]] == ["bible/characters/Ann"]
    assert webapp.review_all(p, "ep01", "accept")["items"] == ["bible/characters/Ann"]
    assert Manifest(m.path).get("bible/characters/Bob")["status"] == "generated"
    assert webapp.project_estimate(p, KNOWLEDGE)["total"] == 0


def test_stage_estimate_counts_pending_work(root):
    est = webapp.episode_estimate(root / "pilot", "ep01", KNOWLEDGE)

    stages = {row["stage"]: row for row in est["rows"]}
    assert stages["storyboard"]["count"] == 2
    assert stages["segments"]["count"] == 1
    assert est["total"] > 0
    assert est["budget"]["limit"] == 20.0


def test_stage_estimate_skips_accepted_work(root):
    manifest = Manifest(root / "pilot" / "manifest.json")
    manifest.add("ep01/storyboard/001", "frame")
    # Статусы конвейера идут цепочкой: снято -> принято. Прыгнуть сразу в done
    # манифест не даёт, и это не придирка — принять можно только снятое.
    manifest.set_status("ep01/storyboard/001", "generating")
    manifest.set_status("ep01/storyboard/001", "generated")
    manifest.set_status("ep01/storyboard/001", "done")
    manifest.save()          # смета читает файл, а не чужую память

    est = webapp.episode_estimate(root / "pilot", "ep01", KNOWLEDGE)
    stages = {row["stage"]: row for row in est["rows"]}
    assert stages["storyboard"]["count"] == 1


# --- балансы ---------------------------------------------------------------

def test_balances_report_none_where_provider_cannot_tell(monkeypatch):
    monkeypatch.setenv("WAVESPEED_API_KEY", "ws-test")
    monkeypatch.setenv("RUNWARE_API_KEY", "rw-test")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    from factory.providers.wavespeed import WaveSpeedProvider
    monkeypatch.setattr(WaveSpeedProvider, "balance", lambda self: 41.07)

    rows = {r["provider"]: r for r in webapp.balances()}
    assert rows["WaveSpeed"]["balance"] == 41.07
    assert rows["Runware"]["balance"] is None
    assert "не отдаёт" in rows["Runware"]["reason"]
    assert rows["OpenRouter"]["reason"] and rows["OpenRouter"]["balance"] is None


# --- смета знает жанр и режим ---------------------------------------------

def _retype(root, **fields):
    path = root / "pilot" / "project.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _drop_segments(root):
    """Режим кадров в ПЛАНЕ: отрезков нет вовсе.

    Смета читает план, а не флаг проекта, — тот же источник, что у приёмки и у
    монтажного листа. Флаг остаётся входом стадии раскадровки.
    """
    path = root / "pilot" / "episodes" / "ep01" / "shots.json"
    plan = json.loads(path.read_text(encoding="utf-8"))
    plan["segments"] = []
    path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")


def test_stills_mode_does_not_charge_for_segments(root):
    """В режиме кадров отрезки не снимаются — платить за них не за что."""
    _retype(root, genre="educational", visual_mode="stills")
    _drop_segments(root)

    est = webapp.episode_estimate(root / "pilot", "ep01", KNOWLEDGE)
    stages = {row["stage"] for row in est["rows"]}
    assert "storyboard" in stages
    assert "segments" not in stages


def test_video_mode_still_charges_for_segments(root):
    _retype(root, genre="educational", visual_mode="video")

    est = webapp.episode_estimate(root / "pilot", "ep01", KNOWLEDGE)
    assert "segments" in {row["stage"] for row in est["rows"]}


# --- панель знает жанр, язык и режим --------------------------------------

def test_overview_reports_genre_card(root):
    _retype(root, genre="educational")
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert data["genre"]["id"] == "educational"
    assert data["genre"]["label"] == "Познавательное"
    assert "characters" not in data["genre"]["stages"]
    assert data["genre"]["lipsync"] is False


def test_overview_reports_language_and_mode(root):
    _retype(root, genre="educational", language="ru")
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert data["language"] == "ru"
    assert data["visual_mode"] == "stills"
    assert {"code": "ru", "label": "Русский"} in data["languages"]
    assert set(data["visual_modes"]) == {"stills", "video"}


def test_overview_offers_single_mode_where_genre_allows_one(root):
    """Переключатель не должен предлагать то, чего жанр не допускает."""
    _retype(root, genre="animation")
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)
    assert data["visual_modes"] == ["video"]


def test_set_language_writes_brief(root):
    webapp.set_project_settings(root / "pilot", {"language": "ru"}, KNOWLEDGE)
    saved = json.loads((root / "pilot" / "project.json").read_text(encoding="utf-8"))
    assert saved["language"] == "ru"


def test_set_visual_mode_writes_brief(root):
    _retype(root, genre="educational")
    webapp.set_project_settings(root / "pilot", {"visual_mode": "video"}, KNOWLEDGE)
    saved = json.loads((root / "pilot" / "project.json").read_text(encoding="utf-8"))
    assert saved["visual_mode"] == "video"


def test_unknown_language_rejected(root):
    with pytest.raises(webapp.WebappError):
        webapp.set_project_settings(root / "pilot", {"language": "эльфийский"}, KNOWLEDGE)


def test_mode_not_allowed_by_genre_rejected(root):
    """Кино слайдшоу не снимают — панель не должна давать это выбрать."""
    _retype(root, genre="animation")
    with pytest.raises(webapp.WebappError):
        webapp.set_project_settings(root / "pilot", {"visual_mode": "stills"}, KNOWLEDGE)


def test_settings_keep_other_fields_intact(root):
    """Правка одного поля не должна терять бриф: там тема, бюджет и модели."""
    webapp.set_project_settings(root / "pilot", {"language": "ru"}, KNOWLEDGE)
    saved = json.loads((root / "pilot" / "project.json").read_text(encoding="utf-8"))
    assert saved["theme"] == PROJECT["theme"]
    assert saved["models"] == PROJECT["models"]
    assert saved["budget_usd"] == PROJECT["budget_usd"]


@pytest.mark.parametrize(("format_id", "aspect"), [("wide_16x9", "16:9"), ("shorts_9x16", "9:16")])
def test_v2_panel_saves_480p_for_the_wangp_frame_plan(root, format_id, aspect):
    duration = {"duration_sec": 5} if format_id == "shorts_9x16" else {"episodes": 1, "episode_duration_sec": 5}
    webapp.create_project(root, {"name": "frame-preset", "genre": "live_action", "theme": "Дождь",
                                 "format": format_id, **duration}, KNOWLEDGE)
    project = root / "frame-preset"
    brief_path = project / "project.json"
    brief = json.loads(brief_path.read_bytes())
    brief["models"]["image"] = {"provider": "wangp", "model": "fixture-image"}
    brief_path.write_text(json.dumps(brief), encoding="utf-8")
    shots = project / "episodes/ep01/shots.json"
    shots.write_text(json.dumps({"episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "Rain"}]}),
                     encoding="utf-8")

    with pytest.raises(webapp.WebappError, match="480p, 720p, 1080p.*ШИРИНАxВЫСОТА"):
        webapp.set_project_settings(project, {"resolution": "360p"}, KNOWLEDGE)
    saved = webapp.set_project_settings(project, {"resolution": "480p"}, KNOWLEDGE)
    assert saved["resolution"] == webapp.project_overview(project, KNOWLEDGE)["resolution"] == "480p"
    plan = webapp.production_plan_view(project, "ep01")["plan"]
    frame = next(unit for unit in plan["units"] if unit["kind"] == "frame")
    assert frame["provider"] == "wangp"
    assert frame["params"]["resolution"] == "480p" and frame["params"]["aspect_ratio"] == aspect


def test_legacy_panel_can_only_save_legacy_presets(root):
    project = root / "pilot"
    original = (project / "project.json").read_bytes()
    with pytest.raises(webapp.WebappError, match="720p, 1080p$"):
        webapp.set_project_settings(project, {"resolution": "480p"}, KNOWLEDGE)
    assert (project / "project.json").read_bytes() == original


# --- текстовые стадии в панели --------------------------------------------

class FakeEngine:
    name = "fake"
    label = "Тестовый движок"

    def __init__(self, answer="=== FILE: bible/idea.md ===\nновая идея\n=== END FILE ==="):
        self.answer = answer
        self.seen = None

    def available(self):
        return True

    def complete(self, system, user, *, model=None, effort=None):
        self.seen = (system, user, model)
        return self.answer


def test_text_stage_writes_declared_artifact(root, monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(webapp.text_engine, "pick_engine", lambda preferred=None: engine)

    result = webapp.run_text_stage(root / "pilot", "story", request="про маяк",
                                   repo_root=REPO_ROOT)

    assert result["written"] == ["bible/idea.md"]
    assert "новая идея" in (root / "pilot" / "bible" / "idea.md").read_text("utf-8")
    # Промпт собран из скилла: методика не переписана в панель.
    assert "Библия" in engine.seen[0] or "идея" in engine.seen[0].lower()
    assert "про маяк" in engine.seen[1]


def test_pitch_returns_answer_and_writes_nothing(root, monkeypatch):
    """Питч — разговор: три варианта показываются, файлы не трогаются."""
    engine = FakeEngine(answer="Вариант 1… Вариант 2… Вариант 3…")
    monkeypatch.setattr(webapp.text_engine, "pick_engine", lambda preferred=None: engine)

    result = webapp.run_text_stage(root / "pilot", "pitch", request="",
                                   repo_root=REPO_ROOT)

    assert result["written"] == []
    assert "Вариант 1" in result["answer"]


def test_text_stage_rejects_unknown_stage(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_text_stage(root / "pilot", "нет-такой", repo_root=REPO_ROOT)


def test_text_stage_reports_engine_failure(root, monkeypatch):
    class Broken(FakeEngine):
        def complete(self, system, user, *, model=None, effort=None):
            from factory.text.engine import TextEngineError
            raise TextEngineError("модель отказала")

    monkeypatch.setattr(webapp.text_engine, "pick_engine",
                        lambda preferred=None: Broken())
    with pytest.raises(webapp.WebappError) as e:
        webapp.run_text_stage(root / "pilot", "story", repo_root=REPO_ROOT)
    assert "модель отказала" in str(e.value)


def test_text_stages_listed_for_genre(root, monkeypatch):
    _retype(root, genre="educational")
    monkeypatch.setattr("factory.text.factcheck.availability", lambda: (True, ""))
    listed = {s["id"] for s in webapp.text_stages(root / "pilot", KNOWLEDGE)}

    assert "story" in listed
    assert "characters" not in listed, "у познавательного нет персонажей"
    assert "research" in listed
    assert "factcheck" in listed


def test_text_task_builds_command_for_cli(root):
    runner = FakeRunner()
    webapp.run_text_task(runner, root, "pilot", "story", request="про маяк",
                         repo_root=REPO_ROOT)

    cmd, meta = runner.started
    assert cmd[1].endswith("text_stage.py")
    assert "--stage" in cmd and "story" in cmd
    assert "--request" in cmd and "про маяк" in cmd
    assert meta["kind"] == "text"


def test_text_api_refreshes_fact_check_availability_after_saving_jev_key(root, monkeypatch):
    import serve
    from factory.text import catalog
    from factory.text.engine import ClaudeCodeEngine, CodexEngine

    _retype(root, genre="educational")
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(serve, "PROJECTS_ROOT", root)
    monkeypatch.setattr(ClaudeCodeEngine, "available", lambda self: False)
    codex_available = False
    monkeypatch.setattr(CodexEngine, "available", lambda self: codex_available)
    monkeypatch.setattr(CodexEngine, "unavailable_reason", lambda self: "Войдите через codex login.")
    monkeypatch.setattr(catalog, "text_models", lambda: [])
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-openrouter-key")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    handler = object.__new__(serve.Handler)
    handler.path = "/api/text?project=pilot"
    handler._json = lambda data, code=200: (code, data)
    code, result = handler.do_GET()

    assert code == 200
    assert [row["name"] for row in result["engines"]] == ["claude-code", "codex", "openrouter"]
    assert not result["fact_check"]["available"]
    assert "TYPESAFE_API_KEY" in result["fact_check"]["reason"]
    assert "codex login" in result["fact_check"]["reason"]
    assert next(row for row in result["stages"] if row["id"] == "factcheck")["blocked"] == result["fact_check"]["reason"]

    codex_available = True
    _, codex_only = handler.do_GET()
    assert not codex_only["fact_check"]["available"]
    assert "TYPESAFE_API_KEY" in codex_only["fact_check"]["reason"]

    webapp.set_key(root, "Jev", "fixture-typesafe-key")
    _, result = handler.do_GET()
    assert result["fact_check"] == {"available": True, "reason": ""}
    assert next(row for row in result["stages"] if row["id"] == "factcheck")["blocked"] == ""


@pytest.mark.parametrize(("saved", "manual", "expected"), [
    ({"engine": "openrouter", "model": "custom/opener", "effort": "xhigh"}, {}, (None, None, False)),
    ({"engine": "claude-code", "model": "opus", "effort": "xhigh"},
     {"engine": "openrouter", "model": "custom/opener", "effort": "high"}, (None, None, False)),
    ({"engine": "codex", "model": "fixture-codex", "effort": "high"},
     {"engine": "openrouter", "model": "custom/opener", "effort": "xhigh"}, ("fixture-codex", "high", False)),
    ({"engine": "codex", "model": "fixture-codex", "effort": "high"},
     {"engine": "codex", "codex_override": True}, (None, None, True)),
    ({"engine": "codex", "model": "fixture-codex", "effort": "high"},
     {"engine": "codex", "model": "other-codex", "effort": "medium", "codex_override": True},
     ("other-codex", "medium", True)),
])
def test_factcheck_task_routes_to_codex_without_overwriting_brief(root, monkeypatch, saved, manual, expected):
    project = root / "pilot"
    _retype(root, genre="educational", models={**PROJECT["models"], "text": saved})
    (project / "episodes/ep01/script.md").write_text("---\nkind: script\n---\n\nТекст.", encoding="utf-8")
    monkeypatch.setattr("factory.text.factcheck.availability", lambda: (True, ""))
    monkeypatch.setattr("factory.text.codex_models.codex_models", lambda: [])
    brief = (project / "project.json").read_bytes()
    runner = FakeRunner()

    webapp.run_text_task(runner, root, "pilot", "factcheck", episode="ep01", **manual)

    cmd, meta = runner.started
    assert cmd[cmd.index("--engine") + 1] == "codex"
    assert meta["stage"] == "factcheck"
    model, effort, override = expected
    assert (cmd[cmd.index("--model") + 1] if "--model" in cmd else None) == model
    assert (cmd[cmd.index("--effort") + 1] if "--effort" in cmd else None) == effort
    assert ("--codex-override" in cmd) is override
    assert (project / "project.json").read_bytes() == brief


def test_factcheck_task_fails_before_queueing_if_jev_is_unavailable(root, monkeypatch):
    _retype(root, genre="educational")
    (root / "pilot/episodes/ep01/script.md").write_text("---\nkind: script\n---\n\nТекст.", encoding="utf-8")
    monkeypatch.setattr("factory.text.factcheck.availability", lambda: (False, "Задайте TYPESAFE_API_KEY."))
    runner = FakeRunner()

    with pytest.raises(webapp.WebappError, match="TYPESAFE_API_KEY"):
        webapp.run_text_task(runner, root, "pilot", "factcheck", episode="ep01")

    assert runner.started is None


def test_text_api_runs_research_with_explicit_codex(root, monkeypatch):
    from email.message import Message
    from io import BytesIO

    import serve
    import text_stage

    project = root / "pilot"
    webapp.set_project_models(project, {"text": {"engine": "claude-code", "model": "opus", "effort": "xhigh"}})
    runner = FakeRunner()
    monkeypatch.setattr(serve, "PROJECTS_ROOT", root)
    monkeypatch.setattr(serve, "RUNNER", runner)

    payload = json.dumps({"project": "pilot", "stage": "research", "engine": "codex", "model": None}).encode("utf-8")
    handler = object.__new__(serve.Handler)
    handler.path = "/api/text"
    handler.headers = Message()
    handler.headers["Content-Type"] = "application/json"
    handler.headers["Content-Length"] = str(len(payload))
    handler.rfile = BytesIO(payload)
    handler._json = lambda data, code=200: (code, data)
    code, response = handler.do_POST()
    assert code == 200 and response["task"]["stage"] == "research"
    cmd, _ = runner.started
    assert cmd[-2:] == ["--engine", "codex"] and "--model" not in cmd

    class ResearchEngine(FakeEngine):
        label = "Codex"

        def complete(self, system, user, *, model=None, effort=None):
            assert "веб-поиск" in system
            assert model is None and effort is None
            return "=== FILE: research.md ===\nисточник: https://example.com/\n=== END FILE ==="

    def pick_engine(preferred):
        assert preferred == "codex"
        return ResearchEngine()

    monkeypatch.setattr(text_stage, "pick_engine", pick_engine)
    monkeypatch.setattr(text_stage, "load_env", lambda root: [])
    assert text_stage.main(cmd[2:]) == 0
    assert "https://example.com/" in (project / "research.md").read_text(encoding="utf-8")


def test_text_task_rejects_unknown_stage(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_text_task(FakeRunner(), root, "pilot", "rm -rf",
                             repo_root=REPO_ROOT)


def test_text_task_rejects_unsafe_names(root):
    with pytest.raises(webapp.WebappError):
        webapp.run_text_task(FakeRunner(), root, "../secrets", "story",
                             repo_root=REPO_ROOT)
    with pytest.raises(webapp.WebappError):
        webapp.run_text_task(FakeRunner(), root, "pilot", "script",
                             episode="../..", repo_root=REPO_ROOT)


# --- следующий шаг знает, чем его запускать --------------------------------

def test_next_step_says_which_runner_it_needs(root):
    """Панель не решает сама, платная стадия или текстовая: кнопка, решающая
    это самостоятельно, однажды отправит платную стадию мимо сметы."""
    view = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert view["next"]["kind"] in ("text", "paid")
    assert view["next"]["stage"]


def test_paid_and_text_stages_are_split_by_the_same_lists():
    from factory.preprod import PAID_STAGES

    for stage in PAID_STAGES:
        assert webapp._next_step((stage, "ep01"))["kind"] == "paid"
    for stage in webapp.TEXT_RUNNABLE:
        if stage in PAID_STAGES:
            continue
        assert webapp._next_step((stage, "ep01"))["kind"] == "text"


def test_unknown_stage_is_named_not_hidden():
    """Молча спрятать кнопку значит соврать, что делать нечего."""
    assert webapp._next_step(("невиданное", None))["kind"] == "unknown"


def test_no_next_step_is_none():
    assert webapp._next_step(None) is None


# --- находки ревью конвейера 2026-09-09 -----------------------------------

def test_next_step_gives_a_stage_the_panel_can_actually_run():
    """Резолвер называет `storyboard_generate`, а CLI знает `storyboard`.

    Кнопка «Запустить конвейер» отправляла имя резолвера прямо в запуск и
    получала «неизвестная стадия»: конвейер вставал ровно на первом платном
    шаге. Перевод имени — одно место (`preprod.cli_stage`), панель его только
    показывает.
    """
    step = webapp._next_step(("storyboard_generate", "ep01"))

    assert step["kind"] == "paid"
    assert step["run"] in webapp.RUNNABLE_STAGES
    assert step["run"] == "storyboard"


def test_next_step_run_name_matches_stage_for_ordinary_paid_stages():
    for name in ("segments", "audio", "foley", "lipsync", "render"):
        assert webapp._next_step((name, "ep01"))["run"] == name


def test_next_step_text_stage_is_runnable_by_the_panel():
    step = webapp._next_step(("audio_plan", "ep01"))
    assert step["kind"] == "text"
    assert step["run"] in webapp.TEXT_RUNNABLE


def test_switching_visual_mode_warns_about_the_written_plan(root):
    """Режим берётся из плана, поэтому один флаг ничего не переключает.

    Человек, поставивший «кадры» на проекте с уже написанной раскадровкой,
    иначе решил бы, что отрезки сниматься не будут, — а конвейер продолжил бы
    снимать их по старому плану и списал деньги.
    """
    _retype(root, genre="educational")

    result = webapp.set_project_settings(root / "pilot",
                                         {"visual_mode": "stills"}, KNOWLEDGE)

    assert result["visual_mode"] == "stills"
    assert any("ep01" in w for w in result["warnings"])
    assert any("storyboard" in w for w in result["warnings"])


def test_no_warning_when_the_plan_already_matches_the_mode(root):
    _retype(root, genre="educational")
    _drop_segments(root)

    result = webapp.set_project_settings(root / "pilot",
                                         {"visual_mode": "stills"}, KNOWLEDGE)

    assert result["warnings"] == []


# --- автономный и ручной режим (2026-09-09) --------------------------------

def test_overview_reports_autonomy_manual_by_default(root):
    """Молчание брифа — РУЧНОЙ режим: деньги без спроса не тратятся."""
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)
    assert data["autonomy"] == "checkpoints"


def test_autonomy_full_does_not_demand_a_budget_ceiling(root):
    """Потолок автономному режиму не обязателен (решение 2026-09-09).

    Тормоз там другой: смета всего остатка, показанная перед стартом, и одно
    подтверждение человека. Требование выдумать число мешало включить режим.
    """
    _retype(root, budget_usd=None)

    webapp.set_project_settings(root / "pilot", {"autonomy": "full"}, KNOWLEDGE)

    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["autonomy"] == "full"


def test_autonomy_switches_both_ways(root):
    webapp.set_project_settings(root / "pilot", {"autonomy": "full"}, KNOWLEDGE)
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["autonomy"] == "full"

    webapp.set_project_settings(root / "pilot", {"autonomy": "checkpoints"}, KNOWLEDGE)
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["autonomy"] == "checkpoints"


def test_unknown_autonomy_is_refused(root):
    with pytest.raises(webapp.WebappError):
        webapp.set_project_settings(root / "pilot", {"autonomy": "как-нибудь"},
                                    KNOWLEDGE)


def test_manual_settings_apply_only_in_versioned_projects_and_clear_bypass(root):
    project = root / "pilot"
    with pytest.raises(webapp.WebappError):
        webapp.set_project_settings(project, {"autonomy": "manual"}, KNOWLEDGE)

    # A migrated project can keep a v1 brief while its manifest is already v2.
    with Manifest(project / "manifest.json").edit() as live:
        live.data["schema_version"] = 2
    webapp.set_project_settings(project, {"autonomy": "full", "bypass_permission": True}, KNOWLEDGE)
    with pytest.raises(webapp.WebappError):
        webapp.set_project_settings(project, {"autonomy": "manual", "bypass_permission": True}, KNOWLEDGE)

    saved = webapp.set_project_settings(project, {"autonomy": "manual"}, KNOWLEDGE)
    assert saved["autonomy"] == "manual"
    assert saved["bypass_permission"] is False
    saved = webapp.set_project_settings(project, {"autonomy": "full"}, KNOWLEDGE)
    assert saved["bypass_permission"] is False


# --- длительность отрезка и серии ------------------------------------------

def _gridded_video_model(root):
    """Видеомодель с объявленной сеткой длительностей (seedance1_5: 4, 8, 12)."""
    _retype(root, models={"image": {"model": "z_image_turbo",
                                    "provider": "wavespeed"},
                          "video": {"model": "seedance1_5",
                                    "provider": "wavespeed"}},
            segment_seconds=8)


def test_overview_offers_the_durations_the_model_allows(root):
    """Свободный ввод обещал бы длительность, которую гейт модели отобьёт."""
    _gridded_video_model(root)

    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert data["segment_options"] == [4, 8, 12]
    assert data["segment_seconds"] in data["segment_options"]


def test_no_grid_means_no_options_not_a_made_up_list(root):
    """У seedance 2.0 сетка не объявлена: выдуманный список врал бы человеку."""
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["segment_options"] == []


def test_segment_seconds_is_written_and_validated(root):
    _gridded_video_model(root)

    webapp.set_project_settings(root / "pilot", {"segment_seconds": 4}, KNOWLEDGE)
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["segment_seconds"] == 4

    # 7 секунд эта модель не снимает — отказ здесь, а не на платной стадии.
    with pytest.raises(webapp.WebappError, match="7"):
        webapp.set_project_settings(root / "pilot", {"segment_seconds": 7}, KNOWLEDGE)
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["segment_seconds"] == 4


def test_segment_seconds_refuses_nonsense(root):
    for bad in (0, -5, "десять", 2.5, True):
        with pytest.raises(webapp.WebappError):
            webapp.set_project_settings(root / "pilot", {"segment_seconds": bad},
                                        KNOWLEDGE)


def test_overview_tells_how_long_the_episode_will_be(root):
    """Один отрезок по 5 с — эпизод на 5 с, при цели брифа в 60."""
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)
    ep = data["episodes"][0]

    assert ep["duration"]["planned_sec"] == 5
    assert ep["duration"]["target_sec"] == 60
    assert ep["duration"]["exact"] is True


def test_stills_duration_is_a_minimum_not_a_promise(root):
    """В режиме кадров длительность задаёт реплика, и её меряет монтаж."""
    _retype(root, genre="educational", visual_mode="stills")
    _drop_segments(root)

    ep = webapp.project_overview(root / "pilot", KNOWLEDGE)["episodes"][0]

    assert ep["duration"]["exact"] is False
    assert ep["duration"]["planned_sec"] > 0


# --- приёмка текстов -------------------------------------------------------

def test_written_but_unapproved_text_waits_for_the_human(root):
    """Тексты ждут человека так же, как кадры: место у них одно — приёмка."""
    idea = root / "pilot" / "bible" / "idea.md"
    idea.parent.mkdir(parents=True, exist_ok=True)
    idea.write_text("---\nkind: idea\nstatus: draft\n---\nмаяк и ворона\n",
                    encoding="utf-8")

    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert any(a["path"] == "bible/idea.md" for a in data["awaiting_text"])


def test_empty_scaffold_is_not_waiting_for_anything(root):
    """Пустой артефакт скаффолда никто не писал — приёмке он не подлежит."""
    idea = root / "pilot" / "bible" / "idea.md"
    idea.parent.mkdir(parents=True, exist_ok=True)
    idea.write_text("---\nkind: idea\nstatus: draft\n---\n\n", encoding="utf-8")

    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert data["awaiting_text"] == []


# --- удаление проекта ------------------------------------------------------

def test_delete_project_removes_the_directory(root):
    webapp.delete_project(root, "pilot", confirm="pilot")
    assert webapp.list_projects(root) == []


def test_delete_refuses_without_the_exact_name(root):
    """Удаление уносит оплаченные генерации: подтверждение — точное имя."""
    with pytest.raises(webapp.WebappError):
        webapp.delete_project(root, "pilot", confirm="pilo")
    assert webapp.list_projects(root) == ["pilot"]


def test_delete_refuses_a_name_that_is_not_a_project(root):
    with pytest.raises(webapp.WebappError):
        webapp.delete_project(root, "../..", confirm="../..")
    assert (root / "pilot").exists()


def test_unknown_setting_is_refused_not_swallowed(root):
    """Незнакомое поле — отказ, а не тишина.

    У сервера был свой список настраиваемых полей, и новая настройка молча
    терялась по дороге: панель говорила «Сохранено», в бриф не попадало ничего.
    """
    with pytest.raises(webapp.WebappError, match="настраивает"):
        webapp.set_project_settings(root / "pilot", {"theme": "другая"}, KNOWLEDGE)


def test_budget_ceiling_is_set_from_the_panel(root):
    """Потолок — условие автономного режима, значит его должно быть где задать."""
    webapp.set_project_settings(root / "pilot", {"budget_usd": 12.5}, KNOWLEDGE)
    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["budget"]["limit"] == 12.5

    for bad in (-1, 0, "много"):
        with pytest.raises(webapp.WebappError):
            webapp.set_project_settings(root / "pilot", {"budget_usd": bad},
                                        KNOWLEDGE)


def test_budget_can_be_removed_in_any_mode(root):
    """Потолок — не условие режима, а необязательное ограничение сверху."""
    webapp.set_project_settings(root / "pilot", {"autonomy": "full"}, KNOWLEDGE)

    webapp.set_project_settings(root / "pilot", {"budget_usd": None}, KNOWLEDGE)

    assert webapp.project_overview(root / "pilot", KNOWLEDGE)["budget"]["limit"] is None


# --- смета всего прогона (перед стартом автономного режима) ----------------

def test_project_estimate_sums_every_episode(root):
    """Автономный прогон идёт по всем сериям, значит и смета — по всем."""
    est = webapp.project_estimate(root / "pilot", KNOWLEDGE)

    assert [e["episode"] for e in est["episodes"]] == ["ep01"]
    assert est["total"] == pytest.approx(sum(e["total"] for e in est["episodes"]))
    assert est["total"] > 0


def test_project_estimate_survives_an_episode_without_a_plan(root):
    """Серия без раскадровки — не повод не показать смету по остальным.

    Её цену называет прогноз по брифу, а не строка «неизвестно».
    """
    _retype(root, episodes=2)

    est = webapp.project_estimate(root / "pilot", KNOWLEDGE)

    assert [e["episode"] for e in est["episodes"]] == ["ep01"]
    assert est["forecast"]["episodes_without_plan"] == ["ep02"]
    assert est["forecast"]["episodes"] == 1
    assert next(r for r in est["forecast"]["rows"] if r["stage"] == "segments")["count"] == 12


def test_foley_priced_by_segment_even_if_plan_omits_duration(root):
    p = root / "pilot"
    webapp.set_project_models(p, {"audio.foley": {
        "provider": "wavespeed", "model": "mmaudio_v2"}}, KNOWLEDGE)
    (p / "episodes/ep01/audio.json").write_text(json.dumps({
        "foley": [{"id": "f1", "segment": 1, "prompt": "wind"}]}), encoding="utf-8")
    rows = webapp.episode_estimate(p, "ep01", KNOWLEDGE)["rows"]
    assert next(r for r in rows if r["stage"] == "foley")["cost"] == pytest.approx(0.005)


def test_project_estimate_reports_the_ceiling_when_it_is_set(root):
    est = webapp.project_estimate(root / "pilot", KNOWLEDGE)
    assert est["budget"]["limit"] == 20.0

    webapp.set_project_settings(root / "pilot", {"budget_usd": None}, KNOWLEDGE)
    assert webapp.project_estimate(root / "pilot", KNOWLEDGE)["budget"] is None


def test_missing_shot_plan_is_not_reported_as_a_failure(root):
    """«Раскадровки ещё нет» — состояние конвейера, а не поломка.

    Строка с `[Errno 2] No such file or directory` перед стартом читается как
    сбой панели, хотя означает лишь, что план этой серии ещё предстоит написать.
    """
    _retype(root, episodes=2)

    problems = webapp.project_estimate(root / "pilot", KNOWLEDGE)["problems"]

    assert not any("Errno" in p for p in problems)


# --- прогноз стоимости до раскадровки (2026-09-09) -------------------------

def test_forecast_prices_an_episode_that_has_no_plan_yet(root):
    """Сколько будет стоить готовое видео, известно ДО раскадровки.

    Из брифа известна длительность серии и их число, из настроек — модели и
    длительность отрезка. Этого хватает на нижнюю границу: «от ~$X». Раньше
    панель отвечала «станет известно после раскадровки», хотя всё нужное у неё
    уже было.
    """
    _retype(root, episode_duration_sec=60)

    forecast = webapp.project_forecast(root / "pilot", KNOWLEDGE)

    assert forecast["total"] > 0
    stages = {row["stage"] for row in forecast["rows"]}
    assert {"storyboard", "segments"} <= stages
    # Число отрезков — из длительности серии и длительности отрезка, а не из
    # воздуха: 60 с по 5 с = 12.
    segments = next(r for r in forecast["rows"] if r["stage"] == "segments")
    assert segments["count"] == 12


def test_forecast_scales_with_episodes_and_duration(root):
    _retype(root, episode_duration_sec=60, episodes=1)
    one = webapp.project_forecast(root / "pilot", KNOWLEDGE)["total"]

    _retype(root, episode_duration_sec=120, episodes=2)
    four = webapp.project_forecast(root / "pilot", KNOWLEDGE)["total"]

    assert four == pytest.approx(one * 4)


def test_forecast_in_stills_mode_counts_frames_not_segments(root):
    """В режиме кадров отрезки не снимаются — и в прогнозе их быть не должно."""
    _retype(root, genre="educational", visual_mode="stills",
            episode_duration_sec=600)

    forecast = webapp.project_forecast(root / "pilot", KNOWLEDGE)

    stages = {row["stage"] for row in forecast["rows"]}
    assert "segments" not in stages
    assert "storyboard" in stages


def test_forecast_names_its_assumptions(root):
    """Прогноз — не замер: допущения, из которых он собран, названы вслух."""
    forecast = webapp.project_forecast(root / "pilot", KNOWLEDGE)
    assert forecast["assumptions"]


def test_project_estimate_carries_the_forecast_for_unplanned_episodes(root):
    """В диалоге автономного старта прогноз стоит на месте «неизвестно»."""
    _retype(root, episodes=2)

    est = webapp.project_estimate(root / "pilot", KNOWLEDGE)

    assert est["forecast"]["total"] > 0
    assert not any("станет известно" in p for p in est["problems"])


# --- длительность серии правится из панели ---------------------------------

def test_episode_duration_is_editable(root):
    webapp.set_project_settings(root / "pilot",
                                {"episode_duration_sec": 900}, KNOWLEDGE)

    ep = webapp.project_overview(root / "pilot", KNOWLEDGE)["episodes"][0]
    assert ep["duration"]["target_sec"] == 900


def test_episode_duration_refuses_nonsense(root):
    for bad in (0, -60, "полчаса", 99 * 3600):
        with pytest.raises(webapp.WebappError):
            webapp.set_project_settings(root / "pilot",
                                        {"episode_duration_sec": bad}, KNOWLEDGE)


def test_overview_carries_the_forecast_for_the_header(root):
    """«Готовое видео обойдётся от ~$X» — строка шапки, а не только диалога."""
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)
    assert data["forecast"]["total"] > 0


def test_forecast_names_the_role_it_could_not_price(root):
    """Ненастроенная роль — строка в problems, а не отказ во всём прогнозе.

    Та же дисциплина, что в смете: человек видит и цену известного, и список
    неизвестного.
    """
    data = webapp.project_forecast(root / "pilot", KNOWLEDGE)

    # Озвучка в пилоте не сконфигурирована: роль tts не объявлена в брифе.
    assert any("voice_lines" in p for p in data["problems"])
    assert data["total"] > 0


def test_estimate_shows_what_the_forecast_could_not_price(root):
    """Непосчитанная озвучка не должна тихо выпасть из суммы перед стартом."""
    _retype(root, episodes=2)

    problems = webapp.project_estimate(root / "pilot", KNOWLEDGE)["problems"]

    assert any(p.startswith("прогноз:") and "voice_lines" in p for p in problems)


# --- модель и усилие текстовых стадий (2026-09-10) -------------------------

def test_text_choice_defaults_are_honest_about_being_unset(root):
    """Панель обязана показать, чем пишутся тексты, а не молчать об этом.

    До сих пор для Claude Code модель не передавалась вовсе: работало то, что
    настроено в CLI на машине, и узнать это из панели было нельзя.
    """
    state = webapp.text_choice(root / "pilot")

    assert state["engine"] == "claude-code"
    assert state["model"] is None, "не выбрана — значит по умолчанию CLI"
    assert state["effort"] is None
    assert "opus" in state["models"], state["models"]
    assert state["efforts"] == list(webapp.TEXT_EFFORTS)


def test_text_model_and_effort_are_written_to_the_brief(root):
    webapp.set_project_models(root / "pilot", {
        "text": {"engine": "claude-code", "model": "opus", "effort": "high"}},
        KNOWLEDGE)

    state = webapp.text_choice(root / "pilot")
    assert (state["model"], state["effort"]) == ("opus", "high")


def test_unknown_effort_is_refused(root):
    with pytest.raises(webapp.WebappError, match="усилие"):
        webapp.set_project_models(root / "pilot", {
            "text": {"engine": "claude-code", "effort": "максимальнейшее"}},
            KNOWLEDGE)


def test_unknown_text_engine_is_refused(root):
    with pytest.raises(webapp.WebappError, match="движок"):
        webapp.set_project_models(root / "pilot", {
            "text": {"engine": "чат-бот"}}, KNOWLEDGE)


def test_overview_shows_the_text_choice(root):
    """Чем пишутся тексты — видно в шапке, а не только на вкладке моделей."""
    webapp.set_project_models(root / "pilot", {
        "text": {"engine": "claude-code", "model": "sonnet", "effort": "low"}},
        KNOWLEDGE)

    data = webapp.project_overview(root / "pilot", KNOWLEDGE)

    assert data["text"]["model"] == "sonnet"
    assert data["text"]["effort"] == "low"
    assert data["text_engine_explicit"] is True


def test_codex_saves_cli_defaults_and_marks_the_engine_explicit(root):
    project = root / "pilot"
    overview = webapp.project_overview(project, KNOWLEDGE)
    assert overview["text"] == {"engine": "claude-code", "model": None, "effort": None}
    assert overview["text_engine_explicit"] is False

    webapp.set_project_models(project, {"text": {"engine": "claude-code", "model": "opus", "effort": "high"}})
    result = webapp.set_project_models(project, {"text": {"engine": "codex"}})
    expected = {"engine": "codex", "model": None, "effort": None}
    assert result["models"]["text"] == expected

    overview = webapp.project_overview(project, KNOWLEDGE)
    assert overview["text"] == expected
    assert overview["text_engine_explicit"] is True
    assert "codex" in webapp.text_choice(project)["engines"]


# --- массовая приёмка (2026-09-10) -----------------------------------------

def _generated(root, *ids):
    from factory.manifest import Manifest
    manifest = Manifest(root / "pilot" / "manifest.json")
    for item_id in ids:
        manifest.add(item_id, kind="frame")
        manifest.set_status(item_id, "generating")
        manifest.set_status(item_id, "generated")
    manifest.save()


def test_accept_all_takes_everything_waiting(root):
    """Семьдесят кадров по одному — это не приёмка, а работа кликами."""
    _generated(root, "ep01/storyboard/001", "ep01/storyboard/002")

    result = webapp.review_all(root / "pilot", "ep01", "accept")

    assert result["count"] == 2
    data = webapp.project_overview(root / "pilot", KNOWLEDGE)
    assert data["episodes"][0]["awaiting"] == 0


def test_reject_all_demands_one_reason_for_all(root):
    """Отклонение без причины бесполезно и в массовом виде тоже."""
    _generated(root, "ep01/storyboard/001")

    with pytest.raises(webapp.WebappError, match="причин"):
        webapp.review_all(root / "pilot", "ep01", "reject")

    result = webapp.review_all(root / "pilot", "ep01", "reject",
                               reason="весь ряд не в стиле")
    assert result["count"] == 1

    from factory.manifest import Manifest
    item = Manifest(root / "pilot" / "manifest.json").get("ep01/storyboard/001")
    assert item["status"] == "rejected"
    assert item["reject_reason"] == "весь ряд не в стиле"


def test_review_all_touches_only_this_episode(root):
    """Чужая серия не должна уехать в приёмку заодно."""
    _retype(root, episodes=2)
    _generated(root, "ep01/storyboard/001", "ep02/storyboard/001")

    webapp.review_all(root / "pilot", "ep01", "accept")

    from factory.manifest import Manifest
    other = Manifest(root / "pilot" / "manifest.json").get("ep02/storyboard/001")
    assert other["status"] == "generated", "вторая серия не тронута"


def test_review_all_on_empty_queue_is_not_an_error(root):
    assert webapp.review_all(root / "pilot", "ep01", "accept")["count"] == 0


def test_accepting_what_is_already_accepted_is_not_an_error(root):
    """Панель показывает СНИМОК, а принять могли уже — и не человек.

    В автономном режиме кадры принимает сам режим, и клик по устаревшему списку
    отвечал «done -> done is not allowed»: пугающая ошибка на месте «уже
    принято» (живой прогон 2026-09-10).
    """
    _generated(root, "ep01/storyboard/001")
    webapp.review_action(root / "pilot", "ep01/storyboard/001", "accept", None)

    again = webapp.review_action(root / "pilot", "ep01/storyboard/001",
                                 "accept", None)

    assert again["status"] == "done"


def test_accept_all_skips_what_is_already_accepted(root):
    _generated(root, "ep01/storyboard/001", "ep01/storyboard/002")
    webapp.review_action(root / "pilot", "ep01/storyboard/001", "accept", None)

    result = webapp.review_all(root / "pilot", "ep01", "accept")

    assert result["count"] == 1, "второй раз принимать нечего"


def test_rejecting_an_accepted_unit_is_still_refused(root):
    """Отклонить принятое — не опечатка, а смена решения: путь через requeue."""
    _generated(root, "ep01/storyboard/001")
    webapp.review_action(root / "pilot", "ep01/storyboard/001", "accept", None)

    with pytest.raises(webapp.WebappError):
        webapp.review_action(root / "pilot", "ep01/storyboard/001", "reject",
                             "не нравится")


def test_remaining_units_counts_what_is_left_for_that_stage(root):
    """Кнопка обязана называть остаток: прерванная съёмка не начинается заново."""
    from factory import estimate

    assert estimate.remaining_units(root / "pilot", "ep01", "storyboard",
                                    KNOWLEDGE) == 2

    manifest = Manifest(root / "pilot" / "manifest.json")
    manifest.add("ep01/storyboard/001", "frame")
    manifest.set_status("ep01/storyboard/001", "generating")
    manifest.set_status("ep01/storyboard/001", "generated")
    manifest.set_status("ep01/storyboard/001", "done")
    manifest.save()

    assert estimate.remaining_units(root / "pilot", "ep01", "storyboard",
                                    KNOWLEDGE) == 1


def test_remaining_units_says_nothing_about_stages_without_units(root):
    """У монтажа единиц нет — выдуманный ноль соврал бы, что работы не осталось."""
    from factory import estimate

    assert estimate.remaining_units(root / "pilot", "ep01", "render",
                                    KNOWLEDGE) is None
