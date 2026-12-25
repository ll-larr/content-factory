"""Локальная установка и протокол запуска Windows-пакета."""
import hashlib
from http.client import IncompleteRead
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading
from urllib.request import ProxyHandler, build_opener
from zipfile import ZipFile

import pytest

import desktop_runtime as desktop
import render
import serve


class Download(BytesIO):
    def __init__(self, data, status=200, content_range=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Range": content_range} if content_range else {}


def make_ffmpeg_zip(path):
    folder = desktop.FFMPEG_ARCHIVE.removesuffix(".zip")
    with ZipFile(path, "w") as archive:
        for name in (*desktop.FFMPEG_FILES, "bin/ffplay.exe", "doc/manual.txt"):
            archive.writestr(f"{folder}/{name}", name.encode())


def test_ffmpeg_fetch_rejects_wrong_bytes_and_reuses_pinned_archive(tmp_path, monkeypatch):
    expected = b"archive fixture"
    monkeypatch.setattr(desktop, "FFMPEG_SHA256", hashlib.sha256(expected).hexdigest())
    monkeypatch.setattr(desktop, "FFMPEG_SIZE", len(expected))
    requests = []

    def open_url(request, timeout):
        requests.append(request.full_url)
        return Download(expected if len(requests) == 2 else b"?" * len(expected))

    monkeypatch.setattr(desktop, "urlopen", open_url)
    path = desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None)
    assert path.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [path]
    assert desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None) == path
    assert requests == list(desktop.FFMPEG_URLS)


def test_ffmpeg_fetch_retries_mirror_after_incomplete_read(tmp_path, monkeypatch):
    expected = b"archive fixture"
    monkeypatch.setattr(desktop, "FFMPEG_SHA256", hashlib.sha256(expected).hexdigest())
    monkeypatch.setattr(desktop, "FFMPEG_SIZE", len(expected))
    statuses = []

    class Interrupted(Download):
        def read1(self, size):
            raise IncompleteRead(b"partial fixture")

    def open_url(request, timeout):
        assert timeout == 30
        return Interrupted(b"") if request.full_url == desktop.FFMPEG_URLS[0] else Download(expected)

    monkeypatch.setattr(desktop, "urlopen", open_url)
    path = desktop._fetch_ffmpeg(tmp_path, tmp_path, statuses.append)
    assert path.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [path]
    assert statuses == ["Повторяем загрузку FFmpeg с зеркала.", "Скачиваем FFmpeg (100 %)."]


@pytest.mark.parametrize("valid_range", [True, False])
def test_ffmpeg_download_checks_and_assembles_ranged_mirror_responses(tmp_path, monkeypatch, valid_range):
    expected = b"archive fixture"
    monkeypatch.setattr(desktop, "FFMPEG_SHA256", hashlib.sha256(expected).hexdigest())
    monkeypatch.setattr(desktop, "FFMPEG_SIZE", len(expected))
    monkeypatch.setattr(desktop, "FFMPEG_RANGE_SIZE", 4)
    requests = []

    def open_url(request, timeout):
        if request.full_url == desktop.FFMPEG_URLS[0]:
            raise TimeoutError("test timeout")
        requested = request.get_header("Range")
        requests.append(requested)
        first, last = map(int, requested.removeprefix("bytes=").split("-"))
        content_range = f"bytes {first}-{last}/{len(expected)}" if valid_range else f"bytes 1-{last}/{len(expected)}"
        return Download(expected[first:last + 1], 206, content_range)

    monkeypatch.setattr(desktop, "urlopen", open_url)
    if not valid_range:
        with pytest.raises(desktop.SetupError, match="скачать и проверить"):
            desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None)
        assert requests == ["bytes=0-3"]
        assert not list(tmp_path.iterdir())
        return
    path = desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None)
    assert path.read_bytes() == expected
    assert requests == ["bytes=0-3", "bytes=4-7", "bytes=8-11", "bytes=12-14"]


def test_ffmpeg_resumes_a_mirror_block_from_the_last_written_byte(tmp_path, monkeypatch):
    expected = b"0123456789abcdefgh"
    monkeypatch.setattr(desktop, "FFMPEG_SHA256", hashlib.sha256(expected).hexdigest())
    monkeypatch.setattr(desktop, "FFMPEG_SIZE", len(expected))
    monkeypatch.setattr(desktop, "FFMPEG_RANGE_SIZE", 4)
    requests, statuses = [], []

    class Interrupted(Download):
        def read1(self, size):
            if byte := super().read1(1):
                return byte
            raise IncompleteRead(b"")

    def open_url(request, timeout):
        if request.full_url == desktop.FFMPEG_URLS[0]:
            raise TimeoutError("test timeout")
        requested = request.get_header("Range")
        requests.append(requested)
        first, last = map(int, requested.removeprefix("bytes=").split("-"))
        content_range = f"bytes {first}-{last}/{len(expected)}"
        if first == 4:
            return Interrupted(expected[4:6], 206, content_range)
        if first == 6 and requests.count(requested) == 1:
            raise ConnectionResetError("test connection reset")
        return Download(expected[first:last + 1], 206, content_range)

    monkeypatch.setattr(desktop, "urlopen", open_url)
    path = desktop._fetch_ffmpeg(tmp_path, tmp_path, statuses.append)
    assert path.read_bytes() == expected
    assert requests == ["bytes=0-3", "bytes=4-7", "bytes=6-7", "bytes=6-7",
                        "bytes=8-11", "bytes=12-15", "bytes=16-17"]
    assert statuses[-1] == "Скачиваем FFmpeg (100 %)."
    assert len(statuses) == len(set(statuses))


def test_ffmpeg_mirror_limits_retries_and_removes_incomplete_file(tmp_path, monkeypatch):
    requests = []

    def open_url(request, timeout):
        requests.append((request.full_url, request.get_header("Range")))
        raise ConnectionResetError("test connection reset")

    monkeypatch.setattr(desktop, "urlopen", open_url)
    with pytest.raises(desktop.SetupError, match="скачать и проверить"):
        desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None)

    assert requests == [(desktop.FFMPEG_URLS[0], None), (desktop.FFMPEG_URLS[1], "bytes=0-2097151"),
                        (desktop.FFMPEG_URLS[1], "bytes=0-2097151"), (desktop.FFMPEG_URLS[1], "bytes=0-2097151")]
    assert not list(tmp_path.iterdir())


def test_ffmpeg_time_budget_applies_across_mirrors_and_retries(tmp_path, monkeypatch):
    clock = [0]
    requests = []
    monkeypatch.setattr(desktop, "monotonic", lambda: clock[0])
    monkeypatch.setattr(desktop, "FFMPEG_DOWNLOAD_TIMEOUT", 5)

    class SlowResponse(Download):
        def read1(self, size):
            clock[0] = 6
            return b"partial fixture"

    def open_url(request, timeout):
        requests.append((request.full_url, timeout))
        if request.full_url == desktop.FFMPEG_URLS[0]:
            clock[0] = 2
            raise TimeoutError("test timeout")
        return SlowResponse(b"")

    monkeypatch.setattr(desktop, "urlopen", open_url)
    with pytest.raises(desktop.SetupError, match="скачать и проверить"):
        desktop._fetch_ffmpeg(tmp_path, tmp_path, lambda _: None)

    assert requests == [(desktop.FFMPEG_URLS[0], 5), (desktop.FFMPEG_URLS[1], 3)]
    assert not list(tmp_path.iterdir())


def test_ffmpeg_install_extracts_two_programs_and_license_and_repairs(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    archive = cache / desktop.FFMPEG_ARCHIVE
    make_ffmpeg_zip(archive)
    monkeypatch.setattr(desktop, "FFMPEG_SHA256", desktop._digest(archive))
    monkeypatch.setattr(desktop.shutil, "which", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(desktop, "_ffmpeg_version", lambda tool, path, *args: path.read_bytes() == f"bin/{tool}.exe".encode())
    statuses = []

    binary_dir = desktop._ensure_ffmpeg(tmp_path, cache, {}, statuses.append)
    assert binary_dir == tmp_path / "runtime/ffmpeg/bin"
    assert set(path.name for path in binary_dir.iterdir()) == {"ffmpeg.exe", "ffprobe.exe"}
    assert (binary_dir.parent / "LICENSE").read_bytes() == b"LICENSE"
    desktop._ensure_ffmpeg(tmp_path, cache, {}, statuses.append)
    assert len(statuses) == 1

    (binary_dir / "ffprobe.exe").write_bytes(b"corrupt fixture")
    (binary_dir.parent / "checksums.json").write_text("[]", encoding="utf-8")
    desktop._ensure_ffmpeg(tmp_path, cache, {}, statuses.append)
    assert len(statuses) == 2 and (binary_dir / "ffprobe.exe").read_bytes() == b"bin/ffprobe.exe"


def test_npm_install_uses_only_locked_inputs_and_replaces_damaged_cli(tmp_path, monkeypatch):
    montage = tmp_path / "montage"
    montage.mkdir()
    cache = tmp_path / "runtime/cache"
    cache.mkdir(parents=True)
    for name in desktop.MONTAGE_INPUTS:
        (montage / name).write_text("{}", encoding="utf-8")
    (montage / ".npmrc").write_text("private fixture", encoding="utf-8")
    monkeypatch.setenv("NPM_CONFIG_USERCONFIG", "private fixture")
    monkeypatch.setenv("NODE_OPTIONS", "private fixture")
    monkeypatch.setenv("OPENROUTER_API_KEY", "private fixture")
    env = desktop._tool_env(tmp_path, cache)
    assert all(key not in env for key in ("NPM_CONFIG_USERCONFIG", "NODE_OPTIONS", "OPENROUTER_API_KEY"))
    assert Path(env["USERPROFILE"]).is_relative_to(cache)
    assert Path(env["TEMP"]).is_relative_to(cache)
    assert str(tmp_path / "runtime/node") in env["PATH"].split(os.pathsep)
    calls = []

    def npm_ci(command, cwd, child_env, timeout):
        calls.append(command)
        assert cwd.parent == cache and not (cwd / ".npmrc").exists()
        assert child_env == env
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, timeout)
        for name in desktop.MONTAGE_INPUTS:
            assert (cwd / name).read_bytes() == (montage / name).read_bytes()
        cli = cwd / desktop.environment.REMOTION_CLI
        cli.parent.mkdir(parents=True)
        cli.write_bytes(b"cli fixture")

    def valid_cli(node, cwd, child_env):
        cli = cwd / desktop.environment.REMOTION_CLI
        return cli.is_file() and cli.read_bytes() == b"cli fixture"

    monkeypatch.setattr(desktop, "_run", npm_ci)
    monkeypatch.setattr(desktop, "_montage_works", valid_cli)
    statuses = []
    desktop._ensure_montage(tmp_path, cache, env, statuses.append)
    desktop._ensure_montage(tmp_path, cache, env, lambda _: None)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert statuses[-1] == "Повторяем установку зависимостей монтажа."
    assert calls[0][:3] == [str(tmp_path / desktop.environment.DESKTOP_NODE), str(tmp_path / desktop.NPM_CLI), "ci"]
    assert {"--omit=dev", "--include=optional", "--ignore-scripts", "--no-audit", "--no-fund"} <= set(calls[0])
    assert all(any(flag.startswith(f"--{name}=") for flag in calls[0])
               for name in ("cache", "userconfig", "globalconfig"))

    cli = montage / desktop.environment.REMOTION_CLI
    cli.write_bytes(b"damaged fixture")
    desktop._ensure_montage(tmp_path, cache, env, lambda _: None)
    assert len(calls) == 3 and cli.read_bytes() == b"cli fixture"


def test_desktop_render_uses_absolute_node_and_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "ROOT", tmp_path)
    monkeypatch.setenv(desktop.environment.DESKTOP_FLAG, "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "private fixture")
    browser = tmp_path / "Browser with spaces.exe"
    monkeypatch.setenv(desktop.environment.DESKTOP_BROWSER, str(browser))
    montage = tmp_path / "montage"
    calls = []

    def run(command, cwd, env, stdin):
        assert "OPENROUTER_API_KEY" not in env
        assert Path(env["USERPROFILE"]) == tmp_path / "runtime/cache/profile"
        assert stdin == subprocess.DEVNULL
        calls.append((command, cwd))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(render.subprocess, "run", run)
    assert render.run_node(["remotion", "render", "Episode16x9", "episode.mp4"], montage) == 0
    assert calls == [([str(tmp_path / desktop.environment.DESKTOP_NODE),
                       str(montage / desktop.environment.REMOTION_CLI), "render", "Episode16x9", "episode.mp4",
                       f"--browser-executable={browser}", "--chrome-mode=chrome-for-testing"], str(montage))]


def test_headless_browser_is_probed_and_installed_locally_when_needed(tmp_path, monkeypatch):
    browser = tmp_path / "Edge.exe"
    probe_calls, install_calls = [], []
    monkeypatch.setattr(desktop, "_browser_candidates", lambda: iter([browser]))

    def probe(command, cwd, env, timeout):
        probe_calls.append((command, cwd))
        return str(browser) not in command

    monkeypatch.setattr(desktop, "_works", probe)
    monkeypatch.setattr(desktop, "_run", lambda command, cwd, env, timeout: install_calls.append((command, cwd)))
    result = desktop._ensure_browser(tmp_path, {}, lambda _: None)
    montage = tmp_path / "montage"
    node = str(tmp_path / desktop.environment.DESKTOP_NODE)
    assert result is None
    assert install_calls == [([node, str(montage / desktop.environment.REMOTION_CLI), "browser", "ensure"], montage)]
    assert probe_calls == [([node, "-e", desktop.CHECK_BROWSER, str(browser)], montage),
                           ([node, "-e", desktop.CHECK_BROWSER], montage)]


def test_server_uses_loopback_profile_and_stops_on_command(tmp_path, monkeypatch):
    commands, ready = Queue(), Queue()

    class Input:
        def __iter__(self):
            return iter(commands.get, None)

    monkeypatch.setattr(sys, "stdin", Input())
    monkeypatch.setattr(serve, "PROJECTS_ROOT", tmp_path / "initial")
    monkeypatch.setattr(serve, "ENV_ROOT", tmp_path / "initial")
    worker = threading.Thread(target=desktop._serve, args=(tmp_path, ready.put), daemon=True)
    worker.start()
    try:
        url = ready.get(timeout=5)
        assert url.startswith("http://127.0.0.1:") and ":8765/" not in url
        opener = build_opener(ProxyHandler({}))
        with opener.open(url + "api/projects", timeout=5) as response:
            assert json.load(response) == {"projects": [], "names": {}}
        assert (tmp_path / "projects").is_dir() and (tmp_path / ".env").is_file()
    finally:
        commands.put("CF_STOP\n")
        worker.join(timeout=5)
    assert not worker.is_alive()


@pytest.mark.skipif(os.name != "nt", reason="Windows standard handle inheritance")
def test_windows_child_does_not_inherit_shutdown_pipe():
    script = f"""
import subprocess
import sys
sys.path.insert(0, {str(Path(desktop.__file__).parent)!r})
from desktop_runtime import _detach_input
with _detach_input() as commands:
    subprocess.run([sys.executable, '-c', 'import sys; assert sys.stdin.read() == ""'], check=True, timeout=5)
    assert commands.readline() == 'CF_STOP\\n'
"""
    subprocess.run([sys.executable, "-c", script], input="CF_STOP\n", text=True, check=True, timeout=12)


def test_check_reports_only_protocol_and_hides_exception_details(monkeypatch, capsys):
    def fail(root, status):
        print("internal fixture")
        raise OSError("D:/private/path and secret fixture")

    monkeypatch.setattr(desktop, "_prepare", fail)
    assert desktop.main(["--check"]) == 1
    stdout = capsys.readouterr().out.splitlines()
    assert [line.split(" ", 1)[0] for line in stdout] == ["CF_STATUS", "CF_ERROR"]
    assert all("private" not in line and "secret" not in line for line in stdout)
