import json
import sys
import textwrap
import time
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

import pytest

import analyze_references
import serve
import text_stage
from factory.tasks import TaskRunner
from factory.text import catalog, codex_models, engine


MODELS = [
    {"id": "vision-a", "label": "Vision A", "efforts": ["high", "max"],
     "default_effort": "high", "supports_images": True},
    {"id": "vision-b", "label": "Vision B", "efforts": ["low"],
     "default_effort": "low", "supports_images": True},
    {"id": "text-only", "label": "Text Only", "efforts": ["low"],
     "default_effort": "low", "supports_images": False},
]
BRIEF_CHOICE = {"engine": "codex", "model": "vision-a", "effort": "max"}
INSTRUCTIONS = "На первом плане оставь силуэт. К финалу переключись на тёплый верхний свет."
PROMPT = '- Примени свет к сцене «Утро».\r\nСохрани ракурс сцены "Вечер".'
PHOTO_NAME = "личный кадр.jpg"
VIDEO_NAME = "личный отрезок.mp4"


@pytest.fixture
def panel(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "pilot"
    project.mkdir(parents=True)
    brief = {
        "name": "Пилот", "type": "shorts", "duration_sec": 60, "episodes": 2,
        "theme": "ДАННЫЕ ПРОЕКТА НЕ ДЛЯ МОДЕЛИ",
        "models": {"image": None, "video": None, "text": BRIEF_CHOICE},
    }
    (project / "project.json").write_text(json.dumps(brief, ensure_ascii=False), encoding="utf-8")
    (project / "bible").mkdir()
    (project / "bible" / "idea.md").write_text("СЦЕНАРИЙ НЕ ДЛЯ МОДЕЛИ", encoding="utf-8")
    runner = TaskRunner(heartbeat_seconds=0)
    monkeypatch.setattr(serve, "PROJECTS_ROOT", root)
    monkeypatch.setattr(serve, "RUNNER", runner)
    monkeypatch.setattr(catalog, "text_models", lambda: [])
    monkeypatch.setattr(codex_models, "codex_models", lambda: MODELS)
    monkeypatch.setattr(engine, "pick_engine", lambda explicit: object())

    def request(method, path, body=b"", *, content_type="application/json", headers=()):
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        handler = object.__new__(serve.Handler)
        handler.command = method
        handler.path = path
        handler.headers = Message()
        handler.headers["Host"] = "127.0.0.1:8765"
        handler.headers["Content-Type"] = content_type
        if not any(key.casefold() == "content-length" for key, _ in headers):
            handler.headers["Content-Length"] = str(len(body))
        for key, value in headers:
            handler.headers[key] = value
        handler.rfile = BytesIO(body)
        response = []
        handler._send = lambda code, data, mime: response.append(
            (code, json.loads(data) if mime.startswith("application/json") else data))
        if method == "POST":
            handler.do_POST()
        else:
            handler.do_GET()
        return response[0]

    yield request, project, runner
    runner.cancel()
    wait_until(lambda: not runner.is_running())


def wait_until(check):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    pytest.fail("Локальная задача не завершила ожидаемый шаг")


def upload(request, path, name, record=None):
    query = {"project": "pilot", "name": name}
    if record:
        query.update(id=record["id"], revision=record["revision"])
    return request("POST", "/api/references/upload?" + urlencode(query), path.read_bytes(),
                   content_type="application/octet-stream")


def action(request, record, name, **changes):
    return request("POST", "/api/references", {
        "project": "pilot", "id": record["id"], "revision": record["revision"],
        "action": name, **changes,
    })


@pytest.fixture
def photo(panel, tmp_path, make_jpeg):
    request, _, _ = panel
    code, data = upload(request, make_jpeg(tmp_path / "still.jpg"), PHOTO_NAME)
    assert code == 200, data
    return data["reference"]


def test_upload_media_and_reference_crud(panel, photo, tmp_path, make_clip):
    request, project, _ = panel
    video = make_clip(tmp_path / "sequence.mp4", 2)
    code, body = upload(request, video, VIDEO_NAME, photo)
    assert code == 200
    mixed = body["reference"]
    assert mixed["revision"] == photo["revision"] + 1
    assert [media["kind"] for media in mixed["files"]] == ["image", "video"]
    assert request("GET", "/api/references?project=pilot") == (200, {"references": [mixed]})
    assert upload(request, video, VIDEO_NAME, photo)[0] == 409

    frame = mixed["files"][0]["frames"][0]["path"]
    assert request("GET", f"/media/pilot/{frame}") == (200, (project / frame).read_bytes())
    other = (project / frame).with_name("0" * 32 + "-01.jpg")
    other.write_bytes((project / frame).read_bytes())
    for path in (other.relative_to(project).as_posix(), ".references/index.json",
                 ".REFERENCES/index.json", ".references./index.json",
                 ".references%5Cindex.json", "bible/../.references/index.json",
                 "./.references/index.json"):
        assert request("GET", f"/media/pilot/{path}")[0] == 400
    assert request("GET", "/media/pilot/bible/idea.md")[0] == 200

    assert action(request, mixed, "remove_file", index=True)[0] == 400
    code, result = action(request, mixed, "remove_file", index=0)
    assert code == 200
    record = result["reference"]
    assert record["files"] == mixed["files"][1:]
    assert request("GET", f"/media/pilot/{frame}")[0] == 400
    assert action(request, mixed, "delete")[0] == 409
    assert action(request, record, "update", enabled=None)[0] == 400
    assert action(request, record, "update", instructions=None)[0] == 400
    code, result = action(request, record, "update", enabled=True,
                          instructions=INSTRUCTIONS, episode="ep02")
    assert code == 200
    assert result["reference"]["enabled"] and result["reference"]["episode"] == "ep02"
    assert action(request, result["reference"], "delete") == (200, {"deleted": True})
    assert request("GET", "/api/references?project=pilot") == (200, {"references": []})


def test_upload_enforces_origin_media_type_and_body_length(panel):
    request, _, _ = panel
    path = "/api/references/upload?project=pilot&name=unknown.jpg"
    assert request("POST", path, b"bad bytes")[0] == 415
    for headers, status in (
        ((("Origin", "https://foreign.example"),), 403),
        ((("Content-Length", str(serve.references.MAX_FILE_BYTES + 1)),), 413),
        ((("Content-Length", "99"),), 400),
        ((("Content-Length", "01"), ("Content-Length", "01")), 400),
        ((("Content-Length", "+9"),), 400),
    ):
        assert request("POST", path, b"bad bytes", content_type="application/octet-stream",
                       headers=headers)[0] == status
    assert request("POST", path, b"bad bytes", content_type="application/octet-stream",
                   headers=(("Origin", "http://127.0.0.1:8765"),))[0] == 400
    assert request("POST", "/api/references", b"xx",
                   headers=(("Content-Length", str(serve.POST_MAX_BYTES + 1)),))[0] == 413
    assert request("GET", "/api/references?project=pilot&project=pilot")[0] == 400


def test_rejects_bad_analysis_inputs_before_launch(panel, photo, monkeypatch):
    request, _, runner = panel
    monkeypatch.setattr(runner, "start", lambda *args, **kwargs: pytest.fail("Негодный запрос запустил задачу"))
    monkeypatch.setattr(catalog, "model_supports_images", lambda model: False)
    for invalid in (
        {"revision": True}, {"revision": str(photo["revision"])}, {"episode": "ep03"}, {"episode": True},
        {"prompt": 0}, {"prompt": "П" * 2001}, {"prompt": "\0"}, {"model": False}, {"effort": {}},
        {"engine": None}, {"engine": "openrouter", "model": "без-зрения"},
        {"model": "text-only"}, {"model": "vision-b", "effort": "max"},
        {"model": None, "effort": "случайный текст", "codex_override": True},
        {"model": "custom-legacy", "effort": "ошибка"},
        {"engine": "claude-code", "codex_override": True}, {"codex_override": "true"},
    ):
        assert action(request, photo, "analyze", **{"engine": "codex", **invalid})[0] == 400
    assert action(request, photo, "analyze", revision=photo["revision"] + 1, engine="codex")[0] == 409
    assert action(request, photo, "analyze", id="f" * 32, engine="codex")[0] == 409


def stub_worker(runner, monkeypatch, tmp_path, mode="ok"):
    """Запустить настоящий CLI и финализатор, заменив только выбор движка."""
    trace = tmp_path / "vision-calls.jsonl"
    release = tmp_path / "release-model"
    commands = []
    bridge = textwrap.dedent(r"""
        import json
        import subprocess
        import sys
        import time
        from pathlib import Path
        scripts, trace, release, mode = sys.argv[1:5]
        sys.path.insert(0, scripts)
        import analyze_references
        from factory.text import references
        from factory.text.engine import TextEngineError

        class FakeVision:
            def __init__(self, name):
                self.name = name

            def complete_with_images(self, system, user, images, *, model=None, effort=None):
                images = [path.as_posix() for path in images]
                with Path(trace).open("a", encoding="utf-8") as output:
                    output.write(json.dumps([self.name, system, user, images, model, effort]) + "\n")
                if mode == "failure":
                    raise TextEngineError("Движок завершился с ошибкой.")
                if mode == "blank":
                    return "  "
                if mode == "long":
                    return "Р" * 6001
                if mode in {"wait", "cancel"}:
                    child = None
                    if mode == "cancel":
                        child = subprocess.Popen([sys.executable, "-c",
                            "import sys, time; from pathlib import Path\n"
                            "pulse = Path(sys.argv[1])\n"
                            "for tick in range(600):\n"
                            "    pulse.write_text(str(tick)); time.sleep(0.02)\n",
                            trace + ".pulse"])
                    try:
                        while not Path(release).is_file():
                            time.sleep(0.02)
                    finally:
                        if child is not None:
                            child.terminate()
                            child.wait()
                return %s

        references.text_engine.pick_engine = FakeVision
        analyze_references.load_env = lambda root: []
        from factory.text import codex_models
        codex_models.codex_models = lambda: []
        sys.exit(analyze_references.main(sys.argv[5:]))
    """ % repr(INSTRUCTIONS))
    start = runner.start

    def start_stubbed(cmd, meta, **options):
        commands.append(cmd)
        return start([sys.executable, "-c", bridge, str(Path(cmd[1]).parent),
                      str(trace), str(release), mode, *cmd[2:]], meta, **options)

    monkeypatch.setattr(runner, "start", start_stubbed)
    return trace, release, commands


def work_directory(cmd):
    return Path(cmd[cmd.index("--result-file") + 1]).parent


@pytest.mark.parametrize(("prompt", "override", "expected"), [
    (PROMPT, True, (None, None)),
    ("", False, ("vision-a", "max")),
])
def test_mixed_media_analysis_passes_through_cli(panel, photo, tmp_path, make_clip, monkeypatch,
                                                 prompt, override, expected):
    request, project, runner = panel
    code, result = upload(request, make_clip(tmp_path / "sequence.mp4", 2), VIDEO_NAME, photo)
    assert code == 200
    record = result["reference"]
    trace, _, commands = stub_worker(runner, monkeypatch, tmp_path)
    code, result = action(request, record, "analyze", prompt=prompt, episode="ep02", engine="codex",
                          model=None, effort=None, codex_override=override)
    assert code == 200
    task = result["task"]
    assert (task["kind"], task["stage"], task["reference_id"]) == ("references", "references", record["id"])
    assert task["autonomous"] is False
    wait_until(lambda: not runner.is_running())
    task = runner.current()
    assert task["status"] == "done", task["lines"]
    assert not work_directory(commands[0]).exists()
    assert not any(prompt and prompt in argument for argument in commands[0])

    [(used_engine, system, user, images, model, effort)] = [
        json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert (used_engine, model, effort) == ("codex", *expected)
    assert "Референс 1. Статичное изображение." in user
    assert "Конец референса 1.\n\nРеференс 2. Кадры одного видео" in user
    expected_images = []
    for media in record["files"]:
        for frame in media["frames"]:
            expected_images.append((project / frame["path"]).resolve().as_posix())
            text = f"Приложенный кадр {len(expected_images)}"
            if frame["at_sec"] is not None:
                text += f", {frame['at_sec']} с от начала этого видео"
            assert f"{text}." in user
    assert images == expected_images
    assert all(value not in user + system for value in (PHOTO_NAME, VIDEO_NAME, ".references",
                                                         "Пилот", "НЕ ДЛЯ МОДЕЛИ", "ep02"))
    if prompt:
        assert prompt in user
    else:
        assert "9:16" in user
    assert not any(value in "\n".join(task["lines"]) for value in (INSTRUCTIONS, "Утро", "Вечер", PHOTO_NAME))
    _, current = request("GET", "/api/references?project=pilot")
    [stored] = current["references"]
    assert (stored["revision"], stored["enabled"], stored["episode"]) == (record["revision"] + 1, True, "ep02")
    assert (stored["instructions"], stored["prompt"], stored["model"], stored["effort"]) == (
        INSTRUCTIONS, prompt, *expected)


@pytest.mark.parametrize("mode", ["failure", "blank", "long", "cancel"])
def test_failed_or_cancelled_analysis_preserves_last_good_instructions(panel, photo, tmp_path, monkeypatch, mode):
    request, _, runner = panel
    _, body = action(request, photo, "update", instructions="Старая версия", enabled=True)
    record = body["reference"]
    trace, _, commands = stub_worker(runner, monkeypatch, tmp_path, mode)
    code, result = action(request, record, "analyze", engine="codex")
    assert code == 200
    if mode == "cancel":
        pulse = trace.with_suffix(trace.suffix + ".pulse")
        wait_until(pulse.is_file)
        assert action(request, record, "analyze", engine="codex")[0] == 409
        assert not work_directory(commands[1]).exists()
        assert request("POST", "/api/cancel", {"task_id": "expired"})[1]["cancelled"] is False
        assert runner.is_running()
        assert request("POST", "/api/cancel", {"task_id": result["task"]["id"]})[1]["cancelled"] is True
    wait_until(lambda: not runner.is_running())
    assert runner.current()["status"] == ("cancelled" if mode == "cancel" else "failed")
    if mode == "cancel":
        last_tick = pulse.read_bytes()
        time.sleep(0.12)
        assert pulse.read_bytes() == last_tick
    assert not work_directory(commands[0]).exists()
    _, current = request("GET", "/api/references?project=pilot")
    assert current["references"] == [record]


def test_concurrent_edit_wins_over_stale_analysis(panel, photo, tmp_path, monkeypatch):
    request, _, runner = panel
    trace, release, _ = stub_worker(runner, monkeypatch, tmp_path, "wait")
    assert action(request, photo, "analyze", engine="codex")[0] == 200
    wait_until(trace.is_file)
    _, body = action(request, photo, "update", instructions="Актуальная версия", enabled=True)
    release.touch()
    wait_until(lambda: not runner.is_running())
    assert runner.current()["status"] == "failed"
    assert "Референс изменился" in "\n".join(runner.current()["lines"])
    _, current = request("GET", "/api/references?project=pilot")
    assert current["references"] == [body["reference"]]


def test_direct_analysis_cli_validates_effort_and_uses_brief_defaults(panel, photo, monkeypatch):
    request, project, _ = panel
    calls = []

    class FakeVision:
        def complete_with_images(self, system, user, images, *, model=None, effort=None):
            calls.append((user, model, effort))
            return INSTRUCTIONS

    monkeypatch.setattr(engine, "pick_engine", lambda explicit: FakeVision())
    monkeypatch.setattr(analyze_references, "load_env", lambda root: [])
    args = ["--project", str(project), "--id", photo["id"], "--revision", str(photo["revision"]),
            "--engine", "codex", f"--prompt={PROMPT}"]
    assert analyze_references.main([*args, "--effort", "low"]) == 2
    assert calls == []
    assert analyze_references.main(args) == 0
    [(user, model, effort)] = calls
    assert PROMPT in user and (model, effort) == ("vision-a", "max")
    _, current = request("GET", "/api/references?project=pilot")
    assert current["references"][0]["instructions"] == INSTRUCTIONS


@pytest.mark.parametrize(("changes", "expected"), [
    ({"codex_override": True, "model": None, "effort": None}, (None, None)),
    ({"codex_override": True, "model": "vision-b", "effort": "low"}, ("vision-b", "low")),
    ({"model": "vision-b"}, ("vision-b", None)),
    ({"effort": "high"}, ("vision-a", "high")),
])
def test_text_api_forwards_model_effort_and_explicit_nulls(panel, monkeypatch, changes, expected):
    request, _, runner = panel
    commands = []
    seen = []

    class FakeText:
        label = "Тестовый Codex"

        def complete(self, system, user, *, model=None, effort=None):
            seen.append((model, effort))
            return "=== FILE: bible/idea.md ===\nрезультат\n=== END FILE ==="

    def start(cmd, meta):
        commands.append(cmd)
        return meta

    monkeypatch.setattr(runner, "start", start)
    monkeypatch.setattr(text_stage, "pick_engine", lambda preferred: FakeText())
    monkeypatch.setattr(text_stage, "load_env", lambda root: [])
    code, _ = request("POST", "/api/text", {"project": "pilot", "stage": "story",
                                          "engine": "codex", **changes})
    assert code == 200
    assert ("--codex-override" in commands[0]) is changes.get("codex_override", False)
    assert text_stage.main(commands[0][2:]) == 0
    assert seen == [expected]


def test_codex_catalog_validation_and_custom_model(panel, monkeypatch):
    request, _, runner = panel
    monkeypatch.setattr(runner, "start", lambda *args: pytest.fail("Задача запущена с ошибкой настройки"))
    monkeypatch.setattr(engine, "engine_states", lambda: [])
    assert request("GET", "/api/text?project=pilot")[1]["codex_models"] == MODELS
    choice = {"engine": "codex", "model": "vision-b", "effort": "max"}
    assert request("POST", "/api/models", {"project": "pilot", "models": {"text": choice}})[0] == 400
    base = {"project": "pilot", "stage": "story", **choice}
    assert request("POST", "/api/text", base)[0] == 400
    assert request("POST", "/api/text", {**base, "codex_override": 1})[0] == 400
    assert request("POST", "/api/text", {**base, "engine": None, "codex_override": True})[0] == 400

    for rows, model in ((MODELS, "custom-legacy"), ([], "vision-b")):
        monkeypatch.setattr(codex_models, "codex_models", lambda: rows)
        choice["model"] = model
        code, result = request("POST", "/api/models", {"project": "pilot", "models": {"text": choice}})
        assert code == 200 and result["models"]["text"] == choice

    for model in (None, "custom-legacy"):
        choice.update(model=model, effort="случайный текст")
        for path, data in (("/api/models", {"models": {"text": choice}}),
                           ("/api/text", {"stage": "story", **choice})):
            assert request("POST", path, {"project": "pilot", **data})[0] == 400
    for effort in (None, "none", "minimal", "max"):
        choice.update(model=None, effort=effort)
        code, result = request("POST", "/api/models", {"project": "pilot", "models": {"text": choice}})
        assert code == 200 and result["models"]["text"] == choice
