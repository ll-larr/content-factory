"""Штатный запуск версии 2 с изолированными исполнителями и готовыми файлами."""
import json
import shutil
from email.message import Message
from io import BytesIO
from pathlib import Path

import pytest
import text_stage

from factory import autopilot, production, run_pipeline, takes, webapp
from factory.manifest import Manifest
from factory.montage import build_edit_list, render_signature
from factory.preprod import next_stage
from factory.production_plan import build_plan
from factory.shots import load_shots
from factory.text import stages
from factory.tasks import TaskRunner
from factory_cli_entry import _mod as cli
from test_production_plan import accept, png, units, wav, write


REPO = Path(__file__).resolve().parents[1]
EP = "ep01"
FRAME = "ep01/storyboard/station"
VOICE = "ep01/audio/v1"


class CapturedTaskRunner:
    def __init__(self):
        self.started = None

    def is_running(self):
        return False

    def start(self, cmd, meta):
        self.started = cmd
        return {"id": "task-fixture", **meta}


@pytest.fixture
def project(tmp_path):
    projects = tmp_path / "projects"
    webapp.create_project(projects, {"name": "station", "genre": "live_action", "theme": "Дождь",
                                    "format": "wide_16x9", "episodes": 1, "episode_duration_sec": 5})
    root = projects / "station"
    path = root / "project.json"
    brief = json.loads(path.read_bytes())
    brief.update(autonomy="full", bypass_permission=True)
    brief["models"]["image"]["model"] = "fake-model-image"
    brief["models"]["video"]["model"] = "fake-model-video"
    brief["voice_profiles"] = {"narrator": {"engine": "local-tts", "profile_id": "narrator-voice", "revision": 1}}
    brief["voice_queue"] = [{"engine": "local-tts", "profile_id": f"actor-voice-{index}", "revision": 1}
                            for index in (1, 2)]
    write(path, brief)
    return root


@pytest.mark.parametrize("mode", ["checkpoints", "full", "bypass"])
def test_pipeline_uses_stored_run_and_stops_at_correct_checkpoint(project, tmp_path, make_clip, monkeypatch, mode):
    root = project
    footage = make_clip(tmp_path / "video.mp4", 5)
    image = png(tmp_path / "frame.png")
    speech = wav(tmp_path / "voice.wav", 1)
    calls = []
    jobs = {}

    class Local:
        unit = "$"
        supports_audio_offset = True

        def prepare(self, unit, attempt_id):
            calls.append((unit["item_id"], unit["kind"]))
            return {"params": {**unit["params"], "attempt_id": attempt_id}, "problems": []}

        def submit(self, model, params):
            jobs[params["attempt_id"]] = model
            return params["attempt_id"]

        def wait(self, job):
            assert job in jobs
            return {"status": "completed"}

        def download(self, job, dest):
            source = {".png": image, ".mp4": footage, ".wav": speech}[dest.suffix]
            shutil.copyfile(source, dest)
            return dest

    def adapter(provider, _directory):
        assert provider in production.LOCAL
        return Local()

    story = {
        "bible/idea.md": "---\nkind: idea\n---\n\nПоезд задерживается.\n",
        "bible/season-arc.md": "---\nkind: season-arc\n---\n\nДвое ждут поезда.\n",
        "bible/style-guide.md": "---\nkind: style-guide\n---\n\n<!-- canonical:style -->Rainy blue<!-- /canonical:style -->\n",
        "bible/craft-notes.md": "Короткие спокойные сцены.",
    }
    shots = {"episode": EP, "frames": [{"n": 1, "id": "station", "prompt": "{{style}} platform"}],
             "segments": [{"n": 1, "id": "delay", "start_frame_id": "station", "prompt": "Rain"}]}
    audio = {"voice_lines": [{"id": "v1", "speaker_id": "narrator", "segment_id": "delay", "text": "Станция."}]}
    cast = "[hero]" if mode != "checkpoints" else "[]"
    if mode != "checkpoints":
        shots["frames"].append({"n": 2, "id": "face", "prompt": "{{style}} face {{char:hero}}", "characters": ["hero"]})
        shots["segments"].append({"n": 2, "id": "window", "start_frame_id": "face", "prompt": "Train moves"})
    if mode == "bypass":
        audio["voice_lines"].extend([
            {"id": "actor-z", "speaker_id": "hero-z", "segment_id": "delay", "offset": 1.5, "text": "Первый голос."},
            {"id": "actor-a", "speaker_id": "hero-a", "segment_id": "window", "offset": 0.1, "text": "Второй голос."},
        ])
    outputs = {"story": story, "script": {f"episodes/{EP}/script.md":
               f"---\nkind: script\ncharacters: {cast}\n---\n\nДиктор: Станция.\n"},
               "characters": {"bible/characters/hero.md": "---\nkind: character\nname: Герой\n---\n\n"
                              "<!-- canonical:appearance -->Blue hat<!-- /canonical:appearance -->\n"},
               "storyboard": {f"episodes/{EP}/shots.json": json.dumps(shots)},
               "audio_plan": {f"episodes/{EP}/audio.json": json.dumps(audio)}}

    text_calls = []

    class TextDouble:
        name = "text-double"
        label = "Текстовая заглушка"

        def complete(self, system, user, **kwargs):
            stage = next(stage for stage in outputs if f"# Задание: {stages.STAGES[stage].label}\n" in user)
            assert "Формат ответа" in system and "Ожидаемые файлы" in user
            assert "voice_queue" not in user and "actor-voice-1" not in user
            if mode == "bypass":
                if stage == "characters":
                    assert "## Удержание внимания" not in system
                else:
                    assert "## Удержание внимания — Максимальное" in system
            text_calls.append(stage)
            return "\n".join(f"=== FILE: {name} ===\n{content}\n=== END FILE ==="
                             for name, content in outputs[stage].items())

    def write_stage(stage, run_id=None):
        stages.write_files(stage, root, outputs[stage], episode=None if stage == "story" else EP, run_id=run_id)

    def set_retention_mode(value):
        form = webapp.project_edit_form(root.parent, root.name)
        changed = webapp.edit_project(root.parent, root.name, {"retention_mode": value}, form["revision"])
        assert changed["retention_mode"] == value and "review" not in changed and "archive" not in changed

    def fake_invoke(project_dir, run_id, script, args):
        assert production.get_run(project_dir, run_id)["status"] == "active"
        if script == "factory.py":
            assert cli.cmd_approve(project_dir, args[-1], auto=True, run_id=run_id) == 0
        elif script == "text_stage.py":
            assert text_stage.main(args) == 0
        else:
            assert script == "render.py"
            snapshot = build_plan(project_dir, EP)
            manifest = Manifest(project_dir / "manifest.json")
            effective = takes.load_episode_project(project_dir, EP, manifest)
            sheet = build_edit_list(effective, project_dir, EP, load_shots(
                project_dir / "episodes" / EP / "shots.json", project_dir), manifest, production_plan=snapshot)
            takes.record_build(manifest, EP, effective, snapshot, sheet, footage,
                               plan_files=takes.capture_plan_files(project_dir, EP),
                               signature=render_signature(effective, project_dir, sheet))

    monkeypatch.setattr(run_pipeline, "_invoke", fake_invoke)
    monkeypatch.setattr(production, "get_provider", adapter)
    monkeypatch.setattr(text_stage, "pick_engine", lambda name: TextDouble())

    if mode == "checkpoints":
        # Готовые текстовые входы, но запрос запускает ровно кадр и оставляет
        # кандидат на приёмку. Кандидат не разрешает выполнить видео.
        for stage in ("story", "script", "storyboard", "audio_plan"):
            write_stage(stage)
        for rel in (*story.keys(), f"episodes/{EP}/script.md"):
            assert cli.cmd_approve(root, rel, auto=False) == 0
        run = production.start_run(root, [EP], mode="checkpoints")
        result = run_pipeline.drive(root, run["run_id"], item_id=FRAME)
        assert result["status"] == "finished", result
        assert calls == [(FRAME, "frame")]
        assert next_stage(root) != ("segments", EP)
        assert takes.list_candidates(Manifest(root / "manifest.json"), FRAME)
        with pytest.raises(webapp.WebappError, match="ревизии выбора"):
            webapp.review_all(root, EP, "accept")
    else:
        webapp.set_project_settings(root, {"bypass_permission": mode == "bypass"})
        if mode == "bypass":
            set_retention_mode("maximum")
        manual = None
        if mode == "full":
            for stage in ("story", "script", "characters", "storyboard", "audio_plan"):
                write_stage(stage)
            for rel in (*story.keys(), f"episodes/{EP}/script.md", "bible/characters/hero.md"):
                assert cli.cmd_approve(root, rel, auto=False) == 0
            manual = accept(root, FRAME, image)
            takes.request_reshoot(Manifest(root / "manifest.json"), FRAME, reason="сравнить кадры")

        runner = CapturedTaskRunner()
        start = autopilot.kick(runner, root.parent, root.name, confirmation={"episodes": [EP]})
        run = start["run"]
        assert start["task"]["run_id"] == run["run_id"] and run["status"] == "active"
        assert webapp.latest_production_run(root)["run_id"] == run["run_id"]
        assert cli.main(runner.started[2:]) == (3 if mode == "full" else 0)
        result = production.get_run(root, run["run_id"])
        if mode == "full":
            assert result["status"] == "stopped", result
            assert "приёмки" in result["reason"]
            assert "bible/voices/narrator" in {item_id for item_id, _ in calls}
            assert "bible/characters/hero" in {item_id for item_id, _ in calls}
            assert VOICE not in {item_id for item_id, _ in calls}
            assert units(build_plan(root, EP))[FRAME]["selected"]["take_id"] == manual["take_id"]
            assert takes.list_candidates(Manifest(root / "manifest.json"), FRAME)
        else:
            assert result["status"] == "finished", result
            assert next_stage(root) is None
            assert text_calls == ["story", "script", "characters", "storyboard", "audio_plan"]
            assert {event["run_id"] for event in result["text_events"]} == {run["run_id"]}
            assert {item_id for item_id, _ in calls} == {
                FRAME, "ep01/storyboard/face", "bible/characters/hero", "ep01/segments/delay", "ep01/segments/window",
                "bible/voices/narrator", VOICE, "bible/voices/hero-z", "bible/voices/hero-a",
                "ep01/audio/actor-z", "ep01/audio/actor-a"}
            assert takes.active_build(root, EP)["restorable"]
            prior_build = takes.active_build(root, EP)["build_id"]
            listener = CapturedTaskRunner()
            preview = webapp.start_audio_preview(listener, root, EP, "16x9")
            assert "--audio-only" in listener.started
            preview_file = root / preview["file"]
            preview_file.parent.mkdir(parents=True, exist_ok=True)
            preview_file.write_bytes(b"stub-audio")
            assert webapp.media_path(root, preview["file"]) == preview_file
            set_retention_mode("off")
            assert next_stage(root) is None
            assert takes.active_build(root, EP)["build_id"] == prior_build
            saved = json.loads((root / "project.json").read_bytes())["voice_profiles"]
            assert saved["hero-z"]["profile_id"] == "actor-voice-1" and saved["hero-a"]["profile_id"] == "actor-voice-2"

            manual = accept(root, FRAME, image)
            takes.request_reshoot(Manifest(root / "manifest.json"), FRAME, reason="новая версия")
            resume = production.start_run(root, [EP], mode="full")
            assert run_pipeline.drive(root, resume["run_id"])["status"] == "finished"
            assert units(build_plan(root, EP))[FRAME]["selected"]["take_id"] != manual["take_id"]

            audio["voice_lines"].append({"id": "actor-third", "speaker_id": "hero-third", "segment_id": "delay",
                                         "offset": 3, "text": "Ещё один голос."})
            stages.write_files("audio_plan", root, {f"episodes/{EP}/audio.json": json.dumps(audio)}, episode=EP)
            run = production.start_run(root, [EP], mode="full")
            blocked = run_pipeline.drive(root, run["run_id"])
            assert blocked["status"] == "stopped" and "голос" in blocked["reason"]
            assert json.loads((root / "project.json").read_bytes())["voice_profiles"] == saved
            assert "ep01/audio/actor-third" not in {item_id for item_id, _ in calls}
    assert webapp.latest_production_run(root)["run_id"] == run["run_id"]


def test_text_plan_does_not_receive_machine_settings_or_grant_author_choices(project):
    path = project / "project.json"
    secret = "MACHINE-SECRET-87253"
    local_path = "C:/machine-private/voice-weights"
    brief = json.loads(path.read_bytes())
    brief["machine"] = {"token": secret, "directory": local_path}
    write(path, brief)
    relative = f"episodes/{EP}/shots.json"
    original = {"episode": EP, "frames": [{"n": 1, "id": "face", "prompt": "Face"}],
                "segments": [{"n": 1, "id": "old", "start_frame_id": "face", "prompt": "Action",
                              "sound": {"mode": "original", "confirmed": True, "take_id": "existing-take-id"},
                              "lora_exception": {"stage": "video", "confirmed": True, "omit": ["old"]},
                              "weights": local_path}]}
    write(project / relative, original)
    prompt = stages.build_prompt("storyboard", project, REPO, episode=EP)
    assert secret not in prompt.user and local_path not in prompt.user and "existing-take-id" not in prompt.user
    assert "start_frame_id" in prompt.user
    edited = json.loads(json.dumps(original))
    edited["segments"][0]["sound"]["take_id"] = "made-up-take-id"
    edited["segments"].append({**edited["segments"][0], "id": "new", "n": 2})
    stages.write_files("storyboard", project, {relative: json.dumps(edited)}, episode=EP)
    saved = json.loads((project / relative).read_bytes())
    assert saved["segments"][0]["sound"]["take_id"] == "existing-take-id"
    assert "sound" not in saved["segments"][1] and "lora_exception" not in saved["segments"][1]


def test_v2_models_keep_provider_pairs_and_never_fetch_on_new_project(project, monkeypatch):
    calls = []

    def installed():
        calls.append("catalog")
        return [{"model": "vidu_q2_turbo", "roles": ["video"], "version": "local-r8",
                 "capabilities": {"supports_audio_input": True}}]

    monkeypatch.setattr(webapp, "_installed_wangp", installed)
    video = next(row for row in webapp.model_roles(project) if row["role"] == "video")
    assert {row["provider"] for row in video["candidates"] if row["model"] == "vidu_q2_turbo"} >= {"wangp", "runware"}
    chosen = webapp.set_project_models(project, {"video": {"provider": "wangp", "model": "vidu_q2_turbo"}})
    assert chosen["models"]["video"]["capabilities"]["supports_audio_input"] is True
    assert chosen["models"]["video"]["version"] == "local-r8"
    monkeypatch.setattr(webapp, "_installed_wangp", list)
    video = next(row for row in webapp.model_roles(project) if row["role"] == "video")
    assert video["current"]["version"] == "local-r8"
    assert calls == ["catalog", "catalog"]


def test_cli_model_select_requires_provider_and_dry_run_shows_permission(project, monkeypatch, capsys):
    monkeypatch.setattr(webapp, "_installed_wangp", lambda: [
        {"model": "video-local", "roles": ["video"], "version": "rev-2", "capabilities": {}}])
    assert cli.main(["models", "--project", str(project), "--set", "video=video-local"]) == 1
    assert cli.main(["models", "--project", str(project), "--set", "video=wangp/video-local"]) == 0
    capsys.readouterr()
    assert cli.main(["run", "--project", str(project), "--episode", EP, "--mode", "full", "--dry-run"]) == 0
    dry_run = json.loads(capsys.readouterr().out)
    assert dry_run["mode"] == "full" and dry_run["bypass_permission"]
    assert dry_run["grants"] == [] and dry_run["limit_usd"] is None
    assert dry_run["episodes"][0]["approval_sha"]
    assert webapp.latest_production_run(project) is None


@pytest.mark.parametrize(("flags", "bypass"), [((), True), (("--no-bypass-permission",), False)],
                         ids=["inherit", "explicit-opt-out"])
def test_cli_full_run_uses_bypass_from_dry_run(project, monkeypatch, capsys, flags, bypass):
    def finish(project_dir, run_id, **kwargs):
        return production.finish_run(project_dir, run_id)

    monkeypatch.setattr(run_pipeline, "drive", finish)
    args = ["run", "--project", str(project), "--episode", EP, "--mode", "full", *flags]
    assert cli.main([*args, "--dry-run"]) == 0
    dry_run = json.loads(capsys.readouterr().out)
    assert dry_run["bypass_permission"] is bypass
    for version in ("--plan-sha", "--approval-sha"):
        assert cli.main([*args, version, f"{EP}=old-version"]) == 1
        assert webapp.latest_production_run(project) is None

    assert cli.main(args) == 0
    assert webapp.latest_production_run(project)["bypass_permission"] is bypass


def test_cli_external_checkpoint_uses_grant_and_requires_limit(project, monkeypatch):
    def finish(project_dir, run_id, **kwargs):
        return production.finish_run(project_dir, run_id)

    monkeypatch.setattr(run_pipeline, "drive", finish)
    grant = {"provider": "wavespeed", "model": "z_image_turbo", "roles": ["image"]}
    args = ["run", "--project", str(project), "--episode", EP, "--stage", "storyboard",
            "--grant", json.dumps(grant)]
    assert cli.main(args) == 1
    assert webapp.latest_production_run(project) is None

    assert cli.main([*args, "--limit-usd", "0.25"]) == 0
    run = webapp.latest_production_run(project)
    assert run["limit_usd"] == 0.25 and run["grants"][0]["provider"] == grant["provider"]


def test_stale_reviewed_estimate_refuses_external_scope_before_start(project):
    directory = project / "episodes" / EP
    shot = {"episode": EP, "frames": [{"n": 1, "id": "station", "prompt": "Original prompt"}]}
    write(directory / "shots.json", shot)
    write(directory / "audio.json", {})
    preview = production.preview(project, EP)
    shot["frames"][0]["prompt"] = "Changed after estimation"
    write(directory / "shots.json", shot)
    runner = CapturedTaskRunner()
    with pytest.raises(production.ProductionConflict, match="смета|план"):
        webapp.start_production(runner, project, {"episode": EP, "stage": "storyboard", "limit_usd": 1,
                                 "grants": [{"provider": "wavespeed", "model": "z_image_turbo", "roles": ["image"]}],
                                 "expected_plans": {EP: preview["plan_sha"]},
                                 "expected_inputs": {EP: preview["approval_sha"]}})
    assert runner.started is None
    assert webapp.latest_production_run(project) is None


def test_panel_launches_real_driver_and_keeps_scope_when_services_are_unconfigured(project, monkeypatch):
    import serve

    monkeypatch.setattr(serve, "PROJECTS_ROOT", project.parent)
    runner = TaskRunner(heartbeat_seconds=0)
    monkeypatch.setattr(serve, "RUNNER", runner)

    def post(path, value, *, origin="http://127.0.0.1:8765", content_type="application/json"):
        handler = object.__new__(serve.Handler)
        body = json.dumps(value).encode("utf-8")
        handler.path, handler.rfile = path, BytesIO(body)
        handler.headers = Message()
        handler.headers["Host"] = "127.0.0.1:8765"
        handler.headers["Origin"] = origin
        handler.headers["Content-Type"] = content_type
        handler.headers["Content-Length"] = str(len(body))
        return_values = []
        handler._json = lambda data, code=200: return_values.append((code, data))
        handler.do_POST()
        return return_values[0]

    payload = {"project": project.name, "episode": EP, "stage": "storyboard"}
    assert post("/api/production/run", payload, origin="https://elsewhere.invalid")[0] == 403
    assert post("/api/production/run", payload, content_type="text/plain")[0] == 415
    assert webapp.latest_production_run(project) is None

    webapp.set_project_models(project, {"image": {"provider": "wangp", "model": None}})
    code, response = post("/api/production/run", payload)
    assert code == 200 and response["task"]["run_id"] == response["run"]["run_id"]
    runner._reader.join(timeout=20)
    assert runner.current()["status"] == "failed"
    durable = webapp.latest_production_run(project)
    assert durable["status"] == "stopped" and not durable["reservations"] and durable["grants"] == []
