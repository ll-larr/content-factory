"""Проверки установки и перезапуска панели на временных локальных клонах."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection, HTTPException
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import serve
from factory import git_updates, updates


ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
NEXT = "b" * 40


def git(root, *args):
    command = ["git", "-c", "user.name=ll-larr",
               "-c", "user.email=290322380+ll-larr@users.noreply.github.com", *args]
    return subprocess.check_output(command, cwd=root, stderr=subprocess.PIPE,
                                   timeout=15, encoding="utf-8").strip()


def commit(directory, title):
    git(directory, "add", "-A")
    git(directory, "commit", "-m", title)
    return git(directory, "rev-parse", "HEAD")


def seed(directory):
    directory.mkdir()
    git(directory, "init", "-b", "master")
    (directory / ".gitignore").write_text(
        "projects/\n.env\nprivate/\n__pycache__/\n.venv/\nmontage/node_modules/\n", encoding="utf-8")
    (directory / "source.txt").write_text("initial\n", encoding="utf-8")


def local_upstream(monkeypatch, upstream):
    def master():
        return git(upstream, "rev-parse", "master"), git(upstream, "log", "-1", "--format=%s", "master")

    run = git_updates.GitUpdateBackend._run

    def local_run(backend, *args, **options):
        if options.get("network"):
            assert args[-2:] == (
                "https://github.com/ll-larr/content-factory.git", "refs/heads/master")
            args = ("-c", "protocol.file.allow=always", *args[:-2], str(upstream), args[-1])
        return run(backend, *args, **options)

    monkeypatch.setattr(git_updates, "_master", master)
    monkeypatch.setattr(git_updates.GitUpdateBackend, "_run", local_run)


@pytest.fixture
def repositories(tmp_path, monkeypatch):
    global_config = tmp_path / "gitconfig"
    global_config.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    upstream, checkout = tmp_path / "upstream", tmp_path / "checkout"
    seed(upstream)
    initial = commit(upstream, "Initial")
    git(tmp_path, "clone", str(upstream), str(checkout))
    local_upstream(monkeypatch, upstream)
    return upstream, checkout, initial


def test_git_checks_master_and_fast_forwards_preserving_local_data(repositories):
    upstream, checkout, initial = repositories
    git(checkout, "remote", "set-url", "origin", "https://example.invalid/wrong-repo.git")
    (checkout / "projects").mkdir()
    project = checkout / "projects" / "article.md"
    project.write_text("local project", encoding="utf-8")
    (checkout / ".env").write_text("MY_LOCAL_SETTING=1\n", encoding="utf-8")
    (upstream / "source.txt").write_text("new release\n", encoding="utf-8")
    latest = commit(upstream, "New release")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    assert backend.current_version() == initial
    assert backend.check() == (latest, "New release")
    assert backend.writable_reason(latest) is None
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert backend.install(latest)() is None
    assert git(checkout, "rev-parse", "HEAD") == latest
    assert backend.current_version() == initial  # Версия запущенного процесса.
    assert git(checkout, "status", "--porcelain") == ""
    assert git(checkout, "remote", "get-url", "origin") == "https://example.invalid/wrong-repo.git"
    assert project.read_text(encoding="utf-8") == "local project"
    assert (checkout / ".env").read_text(encoding="utf-8") == "MY_LOCAL_SETTING=1\n"
    assert b"\r\n" in (checkout / "source.txt").read_bytes()


def test_git_rejects_change_of_remote_sha_and_dirty_checkout(repositories):
    upstream, checkout, initial = repositories
    (upstream / "source.txt").write_text("first update", encoding="utf-8")
    older = commit(upstream, "First")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    assert backend.check()[0] == older
    (upstream / "source.txt").write_text("next update", encoding="utf-8")
    newest = commit(upstream, "Next")
    with pytest.raises(RuntimeError, match="master обновилась"):
        backend.install(older)
    (checkout / "source.txt").write_text("uncommitted local change", encoding="utf-8")
    with pytest.raises(updates.UpdateBlocked, match="локальные изменения"):
        backend.install(newest)
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert (checkout / "source.txt").read_text(encoding="utf-8") == "uncommitted local change"


def test_git_rejects_ignored_collision_protected_data_and_divergence(repositories):
    upstream, checkout, initial = repositories
    (checkout / "private").mkdir()
    (checkout / "private" / "contact.txt").write_text("keep me", encoding="utf-8")
    (upstream / "private").mkdir()
    (upstream / "private" / "contact.txt").write_text("new source", encoding="utf-8")
    git(upstream, "add", "-f", "private/contact.txt")
    latest = commit(upstream, "Conflicting file")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    with pytest.raises(updates.UpdateBlocked, match="локальным файлом"):
        backend.install(latest)
    (upstream / ".env").write_text("managed=1", encoding="utf-8")
    git(upstream, "add", "-f", ".env")
    latest = commit(upstream, "Protected data")
    with pytest.raises(updates.UpdateBlocked):
        backend.install(latest)
    assert not (checkout / ".env").exists()
    assert (checkout / "private" / "contact.txt").read_text(encoding="utf-8") == "keep me"
    assert git(checkout, "rev-parse", "HEAD") == initial

    (checkout / "only-local.txt").write_text("local commit", encoding="utf-8")
    local = commit(checkout, "Local")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    with pytest.raises(updates.UpdateBlocked, match="расходится"):
        backend.install(latest)
    assert git(checkout, "rev-parse", "HEAD") == local


def test_controller_does_not_offer_older_commit(repositories):
    _, checkout, _ = repositories
    (checkout / "local.txt").write_text("local commit", encoding="utf-8")
    local = commit(checkout, "Ahead")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    controller = updates.UpdateController(backend)
    result = wait_for(lambda: when(controller.status(), status="blocked"))
    assert result["current"] == local
    assert result["latest"] is None
    assert result["title"] == ""


def test_dependency_failure_leaves_head_and_environment_intact(repositories, monkeypatch):
    upstream, checkout, old = repositories
    (upstream / "requirements.txt").write_text("new-package\n", encoding="utf-8")
    new = commit(upstream, "Change Python dependencies")
    (checkout / ".venv").mkdir()
    (checkout / ".venv" / "local.txt").write_text("local environment", encoding="utf-8")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)

    def fail(command, cwd, label, timeout):
        assert Path(command[-1]).parent == cwd
        assert cwd == checkout / ".git" / "content-factory-dependencies"
        assert label == "окружение Python"
        raise RuntimeError("Не удалось подготовить окружение Python.")

    monkeypatch.setattr(backend, "_install_dependencies", fail)
    with pytest.raises(RuntimeError, match="окружение Python"):
        backend.install(new)
    assert git(checkout, "rev-parse", "HEAD") == old
    assert not (checkout / "requirements.txt").exists()
    assert (checkout / ".venv" / "local.txt").read_text(encoding="utf-8") == "local environment"


def test_node_dependencies_restore_if_fast_forward_fails(repositories, monkeypatch, tmp_path):
    upstream, checkout, old = repositories
    (upstream / "montage").mkdir()
    for name in ("package.json", "package-lock.json"):
        (upstream / "montage" / name).write_text("{}", encoding="utf-8")
    new = commit(upstream, "Change Node dependencies")
    installed = checkout / "montage" / "node_modules"
    installed.mkdir(parents=True)
    (installed / "local.txt").write_text("existing node packages", encoding="utf-8")
    backend = git_updates.GitUpdateBackend(checkout, restart=True)
    monkeypatch.setattr(git_updates.shutil, "which", lambda name: str(tmp_path / name))

    def stage(command, cwd, label, timeout):
        assert command[1] == "ci"
        assert (cwd / "package-lock.json").is_file()
        modules = cwd / "node_modules"
        modules.mkdir()
        (modules / "new.txt").write_text("staged node packages", encoding="utf-8")

    run = backend._run

    def fail_merge(*args, **kwargs):
        if args[0] == "merge":
            raise updates.UpdateBlocked("Git временно занят")
        return run(*args, **kwargs)

    monkeypatch.setattr(backend, "_install_dependencies", stage)
    monkeypatch.setattr(backend, "_run", fail_merge)
    with pytest.raises(updates.UpdateBlocked, match="временно занят"):
        backend.install(new)
    assert (installed / "local.txt").exists()
    assert not (installed / "new.txt").exists()
    assert git(checkout, "rev-parse", "HEAD") == old

    monkeypatch.setattr(backend, "_run", run)
    backend.install(new)
    assert (installed / "new.txt").exists()
    assert list((checkout / ".git").glob("content-factory-dependencies/montage-previous-*/local.txt"))
    assert git(checkout, "rev-parse", "HEAD") == new


class ControlledBackend:
    mode = "git"

    def __init__(self, directory):
        self.directory = directory
        self.checked = 0
        self.installed = []
        self.release = threading.Event()

    def state_directory(self):
        return self.directory

    def current_version(self):
        return SHA

    def check(self):
        self.checked += 1
        return NEXT, "Test commit"

    def writable_reason(self, latest=None):
        return None

    def install(self, version):
        self.installed.append(version)
        assert self.release.wait(5)
        return lambda: version


def wait_for(probe, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(0.03)
    pytest.fail("Состояние обновлений не изменилось в отведённое время")


def when(data, **fields):
    return data if all(data.get(key) == value for key, value in fields.items()) else None


def http(port, path, *, method="GET", body=None, headers=None):
    connection = HTTPConnection(serve.HOST, port, timeout=3)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


def post(port, action, body=None, **overrides):
    headers = {"Origin": f"http://{serve.HOST}:{port}", "Content-Type": "application/json"}
    headers.update(overrides)
    if body is None:
        body = {"version": NEXT}
    code, _, raw = http(port, f"/api/updates/{action}", method="POST",
                        body=json.dumps(body), headers=headers)
    return code, json.loads(raw)


def status(port):
    try:
        code, _, raw = http(port, "/api/updates")
        return json.loads(raw) if code == 200 else {}
    except (OSError, HTTPException):
        return {}


def test_update_http_validates_origin_and_serializes_requests(tmp_path):
    backend = ControlledBackend(tmp_path)
    with ThreadingHTTPServer((serve.HOST, 0), serve.Handler) as server:
        server.updates = updates.UpdateController(backend, request_shutdown=server.shutdown)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        port = server.server_port
        try:
            available = wait_for(lambda: when(status(port), status="available"))
            assert available["mode"] == "git" and available["current"] == SHA
            assert available["latest"] == NEXT and available["title"] == "Test commit"
            for _ in range(3):
                http(port, "/api/updates?refresh=1")
            assert backend.checked == 1
            for body in ([{"version": NEXT}], {"version": "bad"}, {"version": NEXT, "extra": 1}):
                assert post(port, "install", body)[0] == 400
            assert post(port, "install", Origin="http://example.invalid")[0] == 400
            assert post(port, "install", Host="example.invalid")[0] == 400
            assert post(port, "install", {"version": "1" * 40})[0] == 409
            with server.updates.operation():
                assert post(port, "install")[0] == 409
            assert backend.installed == []
            assert post(port, "defer")[1]["deferred"] is True
            assert updates.UpdateController(backend).status()["deferred"] is False
            reloaded = updates.UpdateController(backend)
            assert wait_for(lambda: when(reloaded.status(), status="available"))["deferred"] is True
            code, accepted = post(port, "install")
            assert code == 200 and accepted["status"] == "installing"
            assert post(port, "install")[0] == 409
            code, _, _ = http(port, "/api/new", method="POST", body="{}",
                              headers={"Content-Type": "application/json"})
            assert code == 409
            assert http(port, "/api/projects")[0] == 409
            assert http(port, "/api/task")[0] == 200
            backend.release.set()
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert serve.finish_update(server) == NEXT
        finally:
            backend.release.set()
            server.shutdown()
            thread.join(timeout=5)


def test_supervisor_restarts_source_on_same_port(tmp_path):
    upstream, checkout, hooks = (tmp_path / name for name in ("upstream", "checkout", "hooks"))
    seed(upstream)
    (upstream / "scripts").mkdir()
    (upstream / "web").mkdir()
    shutil.copytree(ROOT / "scripts" / "factory", upstream / "scripts" / "factory",
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("serve.py", "panel_supervisor.py"):
        shutil.copyfile(ROOT / "scripts" / name, upstream / "scripts" / name)
    (upstream / "web" / "index.html").write_text("First panel", encoding="utf-8")
    old = commit(upstream, "First")
    git(tmp_path, "clone", str(upstream), str(checkout))
    (upstream / "web" / "index.html").write_text("Updated panel", encoding="utf-8")
    new = commit(upstream, "Second")

    # Каждый серверный процесс получает ту же проверенную локальную ветку.
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        f"""
import sys
sys.path.insert(0, {str(checkout / 'scripts')!r})
from factory import git_updates

def master():
    return {new!r}, "Second"

run = git_updates.GitUpdateBackend._run
def local_run(backend, *args, **options):
    if options.get("network"):
        assert args[-2] == "https://github.com/ll-larr/content-factory.git"
        args = ("-c", "protocol.file.allow=always", *args[:-2], {str(upstream)!r}, args[-1])
    return run(backend, *args, **options)

git_updates._master = master
git_updates.GitUpdateBackend._run = local_run
""", encoding="utf-8")
    environment = {**os.environ, "PYTHONPATH": str(hooks)}
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {
        "start_new_session": True,
    }
    log = tmp_path / "server.log"
    with log.open("wb") as stream:
        supervisor = subprocess.Popen([sys.executable, "scripts/serve.py", "--port", "0", "--no-browser"],
                                      cwd=checkout, env=environment, stdout=stream,
                                      stderr=subprocess.STDOUT, **flags)
    try:
        started = wait_for(lambda: re.search(r"http://127\.0\.0\.1:(\d+)/", log.read_bytes().decode(
            "utf-8", errors="replace")), timeout=30)
        port = int(started[1])
        before = wait_for(lambda: when(status(port), status="available"), timeout=20)
        assert before["current"] == old and before["latest"] == new
        assert post(port, "install", {"version": new})[1]["status"] == "installing"

        def after_restart():
            result = status(port)
            if result.get("instance") != before["instance"] and result.get("current") == new:
                return result
            return None

        after = wait_for(after_restart, timeout=30)
        assert after["mode"] == "git"
        assert http(port, "/")[2] == b"Updated panel"
        assert supervisor.poll() is None
        assert git(checkout, "status", "--porcelain") == ""
    finally:
        if supervisor.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill.exe", "/PID", str(supervisor.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               check=False, timeout=5)
            else:
                os.killpg(supervisor.pid, signal.SIGTERM)
        supervisor.wait(timeout=10)
