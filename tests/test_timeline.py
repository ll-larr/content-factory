import json
import subprocess
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

import pytest

import serve
import timeline_worker
from factory import timeline
from factory.providers.local_state import read_record
from factory.tasks import TaskRunner


def _ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-y", *args])


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "projects" / "pilot"
    root.mkdir(parents=True)
    config = {"name": "Тест монтажа", "schema_version": 2, "type": "series", "theme": "Тест",
              "language": "ru", "episodes": 2, "episode_duration_sec": 10,
              "format": "wide_16x9", "autonomy": "manual",
              "resolution": "320x180", "models": {"image": None, "video": None}}
    (root / "project.json").write_text(json.dumps(config), encoding="utf-8")
    (root / "manifest.json").write_text('{"items":{}}', encoding="utf-8")
    return root


@pytest.fixture
def still(tmp_path):
    def create(color, extension="png"):
        path = tmp_path / f"{color}.{extension}"
        _ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=64x36", "-frames:v", "1", "-threads", "1", str(path))
        return path.read_bytes()

    return create


@contextmanager
def panel(project, monkeypatch):
    runner = TaskRunner(heartbeat_seconds=0)
    monkeypatch.setattr(serve, "PROJECTS_ROOT", project.parent)
    monkeypatch.setattr(serve, "RUNNER", runner)
    with ThreadingHTTPServer((serve.HOST, 0), serve.Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        client = HTTPConnection(serve.HOST, server.server_port, timeout=10)

        def request(path, *, body=None, headers=None, method=None):
            headers = dict(headers or {})
            if isinstance(body, dict):
                body = json.dumps(body).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
            client.request(method or ("GET" if body is None else "POST"), path, body=body, headers=headers)
            response = client.getresponse()
            payload = response.read()
            if response.headers.get_content_type() == "application/json":
                payload = json.loads(payload)
            return response.status, response.headers, payload

        try:
            yield request, runner
        finally:
            runner.cancel()
            client.close()
            server.shutdown()
            thread.join()


def _route(action="", **extra):
    return "/api/timeline" + action + "?" + urlencode({"project": "pilot", "episode": "ep01", **extra})


def _send(request, action, revision, **extra):
    status, _, answer = request("/api/timeline", body={"project": "pilot", "episode": "ep01", "action": action,
                                                      "revision": revision, **extra})
    assert status == 200, answer
    return answer


def _upload(request, data, revision, name):
    result = request(_route("/upload", revision=revision, name=name), body=data,
                     headers={"Content-Type": "application/octet-stream"})
    assert result[0] == 200, result[2]
    return result[2]


def _finish(runner, task):
    assert task["kind"] == "timeline"
    deadline = time.monotonic() + 15
    while runner.is_running() and time.monotonic() < deadline:
        time.sleep(0.02)
    return runner.current()


@pytest.mark.parametrize(("project_format", "aspect", "size"), [
    ("wide_16x9", "16:9", (832, 468)), ("shorts_9x16", "9:16", (468, 832)),
])
def test_timeline_480p_keeps_even_dimensions_and_exact_aspect(project, project_format, aspect, size):
    brief = project / "project.json"
    data = {**json.loads(brief.read_bytes()), "format": project_format, "resolution": "480p"}
    brief.write_text(json.dumps(data), encoding="utf-8")
    assert timeline.Timeline(project, "ep01").view()["format"] == {
        "aspect": aspect, "width": size[0], "height": size[1], "fps": timeline.FPS,
    }


@pytest.mark.parametrize(("project_format", "width", "height"), [("wide_16x9", 320, 180), ("shorts_9x16", 180, 320)])
def test_timeline_builds_ordered_stills_without_script(project, tmp_path, monkeypatch, still,
                                                        project_format, width, height):
    brief = project / "project.json"
    brief.write_text(json.dumps({**json.loads(brief.read_bytes()), "format": project_format}), encoding="utf-8")
    manifest = project / "manifest.json"
    before = manifest.read_bytes()
    with panel(project, monkeypatch) as (request, runner):
        empty = request(_route())[2]
        assert empty["revision"] == 0 and empty["clips"] == []
        assert not (project / ".timeline").exists()
        first = _upload(request, still("red", "jpg"), 0, "Первый.jpg")
        next_view = _upload(request, still("blue", "webp"), 1, "Второй.webp")
        first_id, second_id = (row["id"] for row in next_view["clips"])
        assert first["clips"][0]["id"] == first_id
        next_view = _send(request, "edit", 2, clip_id=first_id, duration_sec=0.1)
        next_view = _send(request, "edit", 3, clip_id=second_id, duration_sec=0.4)
        next_view = _send(request, "move", 4, clip_id=second_id, before_id=first_id)
        assert [row["id"] for row in next_view["clips"]] == [second_id, first_id]

        task = _send(request, "build", 5)["task"]
        final_task = _finish(runner, task)
        assert final_task["status"] == "done", final_task["lines"]
        assert "TIMELINE_PROGRESS 0 Обрабатываем кадр 1 из 2" in final_task["lines"]
        assert "TIMELINE_PROGRESS 95 Записываем MP4" in final_task["lines"]
        view = request(_route())[2]
        build = view["build"]
        assert build["fresh"] is True and build["duration_sec"] == 0.5

        path = _route("/media", kind="build", id=build["id"])
        status, headers, video = request(path)
        assert status == 200 and headers["Accept-Ranges"] == "bytes" and headers.get_content_type() == "video/mp4"
        status, headers, excerpt = request(path, headers={"Range": "bytes=4-11"})
        assert status == 206 and excerpt == video[4:12]
        assert headers["Content-Range"] == f"bytes 4-11/{len(video)}"
        assert request(path, headers={"Range": "bytes=-8"})[2] == video[-8:]
        assert request(path, headers={"Range": f"bytes={len(video)}-"})[0] == 416
        assert request(f"/media/pilot/.timeline/ep01/{build['id']}.mp4")[0] == 404

        movie = tmp_path / "assembled.mp4"
        movie.write_bytes(video)
        probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(movie)]))
        stream, = probe["streams"]
        assert (stream["codec_name"], stream["width"], stream["height"], stream["nb_frames"]) == ("h264", width, height, "15")
        assert float(stream["duration"]) == pytest.approx(0.5)
        color_filter = f"crop=2:2:{width // 2}:{height // 2},format=rgb24"
        for at, color in [("0.0", (0, 0, 254)), ("0.4", (253, 0, 0))]:
            pixel = _ffmpeg("-ss", at, "-i", str(movie), "-vf", color_filter, "-frames:v", "1", "-f", "rawvideo", "-")[:3]
            assert tuple(pixel) == pytest.approx(color, abs=5)

        changed = _send(request, "edit", 5, clip_id=second_id, duration_sec=0.3)
        assert changed["build"]["id"] == build["id"] and changed["build"]["fresh"] is False
        invalid, _, _ = request(_route("/media", kind="frame", id="../project.json"))
        assert invalid == 404
        assert request(_route(episode="ep02"))[2]["clips"] == []
        assert request(_route("/media", episode="ep02", kind="build", id=build["id"]))[0] == 404
    assert manifest.read_bytes() == before
    assert not (project / "episodes").exists()


def test_timeline_conflicts_and_invalid_images(project, still, monkeypatch):
    with panel(project, monkeypatch) as (request, _):
        first = _send(request, "add", 0, prompt="Холодное утро\nОкно справа")
        assert first["clips"][0]["image_id"] is None
        assert first["clips"][0]["prompt"] == "Холодное утро\nОкно справа"
        headers = {"Content-Type": "application/octet-stream"}
        assert request(_route("/upload", name="bad.png", revision=1), body=b"<svg/>", headers=headers)[0] == 400
        assert request(_route("/upload", name="x.png", revision=1), body=still("red"),
                       headers={**headers, "Origin": "https://example.test"})[0] == 403
        assert request(_route("/upload", name="a.png", revision=0), body=still("red"), headers=headers)[0] == 409
        for action, extra in [("build", {}), ("edit", {"clip_id": first["clips"][0]["id"], "duration_sec": 1.03})]:
            result = request("/api/timeline", body={"project": "pilot", "episode": "ep01", "action": action,
                                                     "revision": 1, **extra})
            assert result[0] == 400
        assert request(_route())[2] == first
        clip = first["clips"][0]
        status, _, replaced = request(_route("/upload", name="место.png", revision=1, clip_id=clip["id"]),
                                       body=still("green"), headers=headers)
        assert status == 200 and replaced["ready_count"] == 1
        filled, = replaced["clips"]
        assert filled == {**clip, "image_id": filled["image_id"]}
        assert _send(request, "remove", 2, clip_id=clip["id"])["clips"] == []


def test_timeline_copies_project_frames_by_version(project, still):
    source = project / "episodes" / "ep01" / "storyboard" / "001.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(still("red"))
    manifest = project / "manifest.json"
    manifest.write_text(json.dumps({"items": {"ep01/storyboard/001": {"status": "generated",
                         "file": source.relative_to(project).as_posix()}}}), encoding="utf-8")
    editor = timeline.Timeline(project, "ep01")
    frame, = editor.sources()
    assert frame["id"] == "ep01/storyboard/001"
    reply = editor.use_source({"source_id": frame["id"], "source_sha": frame["sha256"], "revision": 0})
    copy, _ = editor.media("frame", reply["clips"][0]["image_id"])
    source.write_bytes(still("blue"))
    assert not copy.samefile(source) and editor.view()["ready_count"] == 1
    with pytest.raises(timeline.TimelineConflict):
        editor.use_source({"source_id": frame["id"], "source_sha": frame["sha256"], "revision": 1})


def test_timeline_cancels_without_publishing(project, tmp_path, monkeypatch, still):
    fake = tmp_path / "slow_worker.py"
    fake.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(timeline, "_WORKER", fake)
    with panel(project, monkeypatch) as (request, runner):
        _upload(request, still("red"), 0, "a.png")
        task = _send(request, "build", 1)["task"]
        assert request("/api/cancel", body={"task_id": "unrelated"})[2]["cancelled"] is False
        assert request("/api/cancel", body={"task_id": task["id"]})[2]["cancelled"] is True
        assert _finish(runner, task)["status"] == "cancelled"
        assert request(_route())[2]["build"] is None


def test_cancel_checks_id_for_ordinary_task_and_protects_production_run(project, monkeypatch):
    import sys

    command = [sys.executable, "-c", "import time; time.sleep(20)"]
    with panel(project, monkeypatch) as (request, runner):
        ordinary = runner.start(command, {"kind": "text", "project": "pilot"})
        assert request("/api/cancel", body={"task_id": "previous-task"})[2]["cancelled"] is False
        assert request("/api/cancel", body={"task_id": ordinary["id"]})[2]["cancelled"] is True
        deadline = time.monotonic() + 5
        while runner.is_running() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runner.current()["status"] == "cancelled"
        production = runner.start(command, {"kind": "production", "run_id": "active-run", "project": "pilot"})
        assert request("/api/cancel", body={"task_id": production["id"]})[2]["cancelled"] is False
        assert runner.is_running()


def test_timeline_wangp_validates_model_and_keeps_old_revision(project, tmp_path, still, monkeypatch):
    contents = still("green")
    calls = []

    class Worker:
        def worker_status(self):
            return {"status": "idle"}

        def list_models(self):
            return [{"model": "installed", "roles": ["image"], "available": True},
                    {"model": "missing", "roles": ["image"], "available": False}]

        def prepare(self, unit, attempt):
            calls.append(("prepare", unit, attempt))
            return {"params": {"unit": unit}, "problems": [], "media_constraints": {"extension": ".png"}}

        def submit(self, model, params):
            assert model == "installed" and params["unit"]["role"] == "image"
            return "local-job"

        def poll(self, job):
            return {"status": "completed"}

        def download(self, job, dest):
            dest.write_bytes(contents)
            return dest

    monkeypatch.setattr(timeline_worker, "WanGPProvider", Worker)
    editor = timeline.Timeline(project, "ep01")
    created = editor.edit_clips({"action": "add", "prompt": "Изобрази лес", "revision": 0})
    clip_id = created["clips"][0]["id"]

    class Runner:
        def start(self, command, metadata, *, finalize):
            work = Path(command[-1])
            self.job = read_record(work / "job.json")
            timeline_worker.generate(self.job, work)
            if self.conflict:
                editor.edit_clips({"action": "edit", "revision": 2, "clip_id": clip_id, "prompt": "Правка"})
            self.result = finalize(True)
            return {"id": "task"}

    runner = Runner()
    options = {"action": "generate", "revision": 1, "clip_id": clip_id, "model": "installed"}
    runner.conflict = False
    timeline.start_task(runner, editor, options)
    ready = editor.view()
    assert runner.result is None and ready["ready_count"] == 1 and ready["clips"][0]["model"] == "installed"
    assert calls[0][1]["params"] == {"prompt": "Изобрази лес", "aspect_ratio": "16:9", "resolution": "320x180"}
    runner.conflict = True
    timeline.start_task(runner, editor, {**options, "revision": 2})
    assert "изменилась" in runner.result
    assert editor.view()["clips"][0]["prompt"] == "Правка" and editor.view()["ready_count"] == 0
    pending = {**options, "revision": 3, "model": "missing"}
    unit = timeline._generation_unit(editor, editor.read(), editor.project(), pending)
    with pytest.raises(timeline.TimelineError, match="недоступна"):
        timeline_worker.generate({"unit": unit, "attempt": "test"}, tmp_path)
    assert len(calls) == 2
