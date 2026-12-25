"""Состояние конвейера и конфликтующие запросы двух вкладок."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from threading import Event, Thread

import pytest

import serve
from factory import production, production_plan, run_pipeline, webapp
from factory.artifact import Artifact, save_artifact
from factory.manifest import Manifest
from factory.tasks import TaskRunner
from test_takes_builds import episode  # noqa: F401 (fixture)


@pytest.fixture
def project(tmp_path):
    webapp.create_project(tmp_path, {"name": "station", "genre": "live_action", "theme": "Дождь",
                                    "format": "wide_16x9", "episodes": 2, "episode_duration_sec": 12})
    return tmp_path / "station"


@pytest.fixture
def panel(project, monkeypatch):
    runner = TaskRunner(heartbeat_seconds=0)
    monkeypatch.setattr(serve, "PROJECTS_ROOT", project.parent)
    monkeypatch.setattr(serve, "RUNNER", runner)
    with ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        def request(url, body=None, *, content_type="application/json"):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                data = None if body is None else body if isinstance(body, bytes) else json.dumps(
                    {"project": project.name, **body}).encode()
                conn.request("GET" if data is None else "POST", url, body=data,
                             headers={"Content-Type": content_type})
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()
        try:
            yield request, runner
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _article(path, kind, body, *, status="approved", **metadata):
    artifact = Artifact(path, {"kind": kind, "status": status, **metadata}, body)
    if status == "approved":
        artifact.meta["content_sha"] = artifact.sha
    save_artifact(artifact)


def test_overview_next_and_cast_are_independent_for_each_episode(project, monkeypatch):
    for kind in ("idea", "style-guide", "season-arc"):
        _article(project / "bible" / f"{kind}.md", kind, "Вечер на вокзале")
    (project / "bible/craft-notes.md").write_text("Короткие сцены.", encoding="utf-8")
    _article(project / "episodes/ep01/script.md", "script", "Герой смотрит на часы.",
             status="draft", characters=["dispatcher"])
    calls = []
    build = production_plan.build_plan

    def count(root, ep, **kwargs):
        calls.append(ep)
        return build(root, ep, **kwargs)

    monkeypatch.setattr(production_plan, "build_plan", count)
    overview = webapp.project_overview(project)
    first, second = overview["episodes"]
    assert first["next"] is None and first["cast"] == ["dispatcher"]
    assert second["next"]["stage"] == "script" and second["next"]["episode"] == "ep02"
    assert second["cast"] == []
    assert overview["next"] == second["next"]
    assert not overview["genre"]["requires_research"]
    assert not first["production"]["render_current"] and not second["production"]["render_current"]
    assert calls == ["ep01", "ep02"]


def test_completed_build_becomes_historical_after_revising_the_brief(episode):
    project = episode["root"]
    assert episode["render"](episode["video_a"])[0] == 0
    assert webapp.project_overview(project)["episodes"][0]["production"]["render_current"] is True
    form = webapp.project_edit_form(project.parent, project.name)
    fields = {"theme": "Новая история"}
    preview = webapp.edit_project(project.parent, project.name, fields, form["revision"])
    webapp.edit_project(project.parent, project.name, fields, form["revision"],
                        confirm_archive=preview["review"]["confirm_archive"])
    state = webapp.project_overview(project)["episodes"][0]
    assert state["final"] == ["episodes/ep01/final/ep01.mp4"]
    assert state["production"]["render_current"] is False
    assert state["production"]["assembly"]["status"] != "ready"


def test_audio_plan_must_be_readable_to_complete_the_step(project):
    directory = project / "episodes/ep01"
    (directory / "shots.json").write_text(json.dumps({
        "episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "Платформа"}],
    }), encoding="utf-8")
    (directory / "audio.json").write_bytes(b"bad")
    plan = webapp.project_overview(project)["episodes"][0]["production"]
    assert plan["audio_plan_exists"] and not plan["audio_plan_valid"]
    (directory / "audio.json").write_bytes(b"{}")
    plan = webapp.project_overview(project)["episodes"][0]["production"]
    assert plan["audio_plan_exists"] and plan["audio_plan_valid"]


def test_full_run_writes_actual_stage_before_each_operation(project, monkeypatch):
    webapp.set_project_settings(project, {"autonomy": "full"})
    run = production.start_run(project, ["ep01", "ep02"], mode="full")
    plan = iter([("story", None), ("script", "ep02"), ("storyboard_generate", "ep02"), None])
    monkeypatch.setattr(run_pipeline, "next_stage", lambda *_args, **_kwargs: next(plan))
    monkeypatch.setattr(run_pipeline, "stage_problems", lambda *_: ([], []))
    monkeypatch.setattr(run_pipeline, "build_plan", lambda *_: {
        "plan_sha": "test-version", "units": [], "assembly": {"status": "ready"},
    })
    stages = []

    def observe(*_args):
        current = production.get_run(project, run["run_id"])
        stages.append((current["current_stage"], current["current_episode"]))

    monkeypatch.setattr(run_pipeline, "_invoke", observe)
    monkeypatch.setattr(run_pipeline, "_media", observe)
    result = run_pipeline.drive(project, run["run_id"])
    assert stages == [("story", None), ("script", "ep02"), ("storyboard_generate", "ep02")]
    assert result["status"] == "finished"
    assert result["current_stage"] is None and result["current_episode"] is None


def test_checkpoint_records_derived_stage_for_item_then_clears_on_cancel(project, panel):
    request, _ = panel
    (project / "episodes/ep01/shots.json").write_text(json.dumps({
        "episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "Платформа"}],
    }), encoding="utf-8")
    item = "ep01/storyboard/intro"
    run = production.start_run(project, "ep01", item_id=item)
    run_id = run["run_id"]
    production.claim_checkpoint(project, run_id, "ep01", None, item)
    code, status = request(f"/api/production/run?project={project.name}&run_id={run_id}")
    assert code == 200 and status["run"]["item_id"] == item
    assert (status["run"]["current_stage"], status["run"]["current_episode"]) == ("storyboard_generate", "ep01")
    assert request("/api/production/cancel", {"run_id": run_id})[0] == 200
    state = webapp.project_overview(project)["production_run"]
    assert state["status"] == "cancelled" and state["current_stage"] is None and state["current_episode"] is None


@pytest.mark.parametrize("nested", [False, True])
def test_autopilot_route_starts_selected_episode(project, panel, monkeypatch, nested):
    webapp.set_project_settings(project, {"autonomy": "full", "bypass_permission": True})
    request, runner = panel
    monkeypatch.setattr(runner, "start", lambda _cmd, meta: meta)
    code, result = request("/api/autopilot", {})
    assert code == 400 and "серии" in result["error"]
    assert webapp.latest_production_run(project) is None

    scope = {"episodes": ["ep02"]}
    code, result = request("/api/autopilot", {"confirmation": scope} if nested else scope)
    assert code == 200, result
    assert result["run"]["episodes"] == ["ep02"]
    assert result["run"]["bypass_permission"] is True
    assert result["task"]["run_id"] == result["run"]["run_id"]


def test_stored_cancelling_run_blocks_mutations_until_the_run_is_closed(project, panel, monkeypatch):
    from factory import production_web

    request, _ = panel
    run = production.start_run(project, "ep01")
    with Manifest(project / "manifest.json").edit() as live:
        live.data["runs"][run["run_id"]]["status"] = "cancelling"
    code, status = request(f"/api/project-status?project={project.name}")
    assert code == 200 and status["busy"] and "незавершённый" in status["reason"]
    blocked = ["/api/approve", "/api/review", "/api/review-all", "/api/production/decide", "/api/production/edit",
               "/api/production/reshoot", "/api/production/restore", "/api/production/import", "/api/production/migrate",
               "/api/settings", "/api/mixer", "/api/models", "/api/run", "/api/text", "/api/autopilot",
               "/api/production/run", "/api/project-edit", "/api/timeline", "/api/references"]
    for endpoint in blocked:
        code, result = request(endpoint, {})
        assert code == 409 and "незавершённый прогон" in result["error"], endpoint
    assert request(f"/api/timeline/upload?project={project.name}&episode=ep01&name=a.png&revision=1",
                   b"fixture", content_type="application/octet-stream")[0] == 409
    assert request(f"/api/references/upload?project={project.name}&name=a.png",
                   b"fixture", content_type="application/octet-stream")[0] == 409
    assert request(f"/api/project/{project.name}")[0] == 200
    monkeypatch.setattr(production_web, "post", lambda _root, action, _payload: {"action": action})
    for action in ["reconcile", "repeat-copy", "cancel-attempt"]:
        assert request(f"/api/production/{action}", {}) == (200, {"action": action})
    code, closed = request("/api/production/cancel", {"run_id": run["run_id"]})
    assert code == 200 and closed["cancelled"]
    assert request(f"/api/project-status?project={project.name}") == (200, {"busy": False, "reason": None})
    assert request("/api/settings", {"budget_usd": 5})[0] == 200


def test_deletion_route_ignores_orphan_sfx_and_rechecks_new_generation(project, panel, tmp_path, monkeypatch):
    from factory.providers import wangp
    from factory.providers.local_state import write_record

    request, runner = panel
    attempt = "a" * 32
    with Manifest(project / "manifest.json").edit() as live:
        live.data["runs"] = {"stopped-run": {"status": "stopped"}}
        live.data["units"] = {"ep01/audio/sfx-022-1": {"attempts": {attempt: {
            "attempt_id": attempt, "run_id": "stopped-run", "provider": "wangp",
            "status": "running", "dispatch": "sending", "external_id": None,
        }}}}
    state = tmp_path / "wangp"
    (state / "jobs").mkdir(parents=True)
    monkeypatch.setattr(wangp, "state_directory", lambda _name: state)
    record = state / "jobs" / f"{attempt}.json"
    write_record(record, {"status": "completed"})
    journal = record.read_bytes()
    endpoint = f"/api/delete?project={project.name}"

    _, edit_status = request(f"/api/project-status?project={project.name}")
    assert edit_status["busy"] and "незавершённые попытки" in edit_status["reason"]
    code, details = request(endpoint)
    assert code == 200 and details["busy"] is False and details["reason"] is None
    form = {"confirm": details["name"], "revision": details["revision"]}

    runner._task = {"project": project.name, "kind": "text", "status": "running", "lines": deque()}
    code, blocked = request(endpoint)
    assert code == 200 and blocked["busy"] and "идёт генерация" in blocked["reason"]
    assert request("/api/delete", form)[0] == 409
    assert project.is_dir()

    runner._task["project"] = "different-project"
    assert request(endpoint)[1]["busy"] is False
    assert request("/api/delete", form) == (200, {"deleted": project.name, "name": project.name})
    assert not project.exists() and record.read_bytes() == journal


def test_two_tabs_cannot_start_work_during_manual_approval(panel, monkeypatch):
    request, _ = panel
    entered, release = Event(), Event()

    def approve(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        return {"state": "approved"}

    monkeypatch.setattr(webapp, "approve_artifact", approve)
    started = []
    monkeypatch.setattr(webapp, "run_text_task", lambda *_args, **_kwargs: started.append(True))
    with ThreadPoolExecutor() as threads:
        approval = threads.submit(request, "/api/approve", {"path": "bible/idea.md"})
        try:
            assert entered.wait(5)
            assert request("/api/text", {"stage": "story"})[0] == 409
            assert request("/api/projects")[0] == 200
            assert request("/api/cancel", {})[0] == 200
        finally:
            release.set()
        assert approval.result()[0] == 200 and not started
    assert request("/api/text", {"stage": "story"})[0] == 200 and started


def test_start_registration_rejects_other_requests_and_the_autopilot_handoff(panel, monkeypatch):
    request, runner = panel
    entered, release = Event(), Event()
    starts = []

    def start(_cmd, metadata):
        starts.append(metadata)
        entered.set()
        assert release.wait(5)
        with runner._lock:
            runner._task = {"id": "text-fixture", "status": "running", "lines": deque(), **metadata}
        return runner.current()

    monkeypatch.setattr(runner, "start", start)
    with ThreadPoolExecutor() as threads:
        launching = threads.submit(request, "/api/text", {"stage": "story"})
        try:
            assert entered.wait(5)
            assert request("/api/text", {"stage": "story"})[0] == 409
            assert request("/api/settings", {"budget_usd": 10})[0] == 409
        finally:
            release.set()
        assert launching.result()[0] == 200 and len(starts) == 1
    assert request("/api/approve", {"path": "bible/idea.md"})[0] == 409
    _, status = request(f"/api/project-status?project={runner.current()['project']}")
    assert status["busy"] and "задача" in status["reason"]
    with runner._lock:
        runner._task["status"] = "done"
        runner._continuing = True
    assert request("/api/review-all", {"episode": "ep01"})[0] == 409
    assert request("/api/task")[1]["task"]["status"] == "running"
