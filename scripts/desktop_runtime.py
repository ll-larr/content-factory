"""Проверка зависимостей и запуск локальной панели настольного приложения."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import hashlib
from http.client import HTTPException, IncompleteRead
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from factory import environment  # noqa: E402
from factory.desktop_updates import data_directory  # noqa: E402
from factory.providers.local_state import LockBusy, lock_file  # noqa: E402

HOST = "127.0.0.1"
FFMPEG_ARCHIVE = "ffmpeg-9.1-essentials_build.zip"
# Published by Gyan and independently listed on the publisher's GitHub mirror.
FFMPEG_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
FFMPEG_SIZE = 119467219
FFMPEG_RANGE_SIZE = 2 * 1024 * 1024
FFMPEG_IO_TIMEOUT = 30
FFMPEG_DOWNLOAD_TIMEOUT = 360
FFMPEG_RANGE_RETRIES = 2
FFMPEG_URLS = (
    f"https://www.gyan.dev/ffmpeg/builds/packages/{FFMPEG_ARCHIVE}",
    f"https://github.com/GyanD/codexffmpeg/releases/download/9.1/{FFMPEG_ARCHIVE}",
)
FFMPEG_FILES = ("bin/ffmpeg.exe", "bin/ffprobe.exe", "LICENSE")
MONTAGE_INPUTS = ("package.json", "package-lock.json")
NPM_CLI = Path("runtime/node/node_modules/npm/bin/npm-cli.js")

CHECK_NODE = """
if (process.platform !== 'win32' || process.arch !== 'x64' ||
    Number(process.versions.node.split('.')[0]) < 20) process.exit(1);
"""
CHECK_MONTAGE = """
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const cli = require('@remotion/cli');
if (typeof cli.cli !== 'function') process.exit(1);
for (const name of ['@remotion/renderer', '@remotion/bundler',
        '@remotion/media-parser', 'remotion', 'react', 'react-dom/server']) {
    require(name);
}
require('esbuild').transformSync('const value = 1;');
for (const weight of [400, 600, 700]) {
    require.resolve(`@fontsource/onest/cyrillic-${weight}.css`);
}
const {dir} = require('@remotion/compositor-win32-x64-msvc');
const options = {cwd: dir, timeout: 10000, windowsHide: true};
for (const tool of ['ffmpeg.exe', 'ffprobe.exe']) {
    execFileSync(path.join(dir, tool), ['-version'], options);
}
// Open and close the same native worker that the renderer uses for frames.
const start = JSON.stringify({nonce: '1', payload: {type: 'StartLongRunningProcess', params: {
    concurrency: 1, maximum_frame_cache_size_in_bytes: 1048576, verbose: false,
}}});
execFileSync(path.join(dir, 'remotion.exe'), [start], {...options, input: 'EOF\\n'});
"""
CHECK_BROWSER = """
const {openBrowser} = require('@remotion/renderer');
const browserExecutable = process.argv[1] || null;
openBrowser('chrome', {
    browserExecutable, logLevel: 'error',
    chromeMode: browserExecutable ? 'chrome-for-testing' : 'headless-shell',
}).then(async browser => {
    await browser.close({silent: true});
    process.exit(0);
}).catch(() => process.exit(1));
"""


class SetupError(RuntimeError):
    """Сообщение установщика, безопасное для протокола лаунчера."""


def _owned(root: Path, path: Path) -> Path:
    if not path.is_relative_to(root) or path.resolve() != path or path.is_symlink() or path.is_junction():
        raise SetupError("Путь выходит за пределы профиля приложения.")
    return path


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _stored_hashes(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _run(command, cwd: Path, env: dict, timeout: int) -> str:
    result = subprocess.run(command, cwd=cwd, env=env, timeout=timeout,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result.check_returncode()
    return result.stdout


def _works(command, cwd: Path, env: dict, timeout: int = 15) -> bool:
    try:
        _run(command, cwd, env, timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _tool_env(root: Path, cache: Path) -> dict:
    for name in ("profile", "tmp"):
        _owned(root, cache / name).mkdir(exist_ok=True)
    return environment.desktop_tool_env(root, cache)


def _ffmpeg_version(tool: str, path, root: Path, env: dict) -> bool:
    try:
        return _run([str(path), "-version"], root, env, 10).startswith(f"{tool} version ")
    except (OSError, subprocess.SubprocessError):
        return False


def _ffmpeg_time_left(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("FFmpeg download time budget exhausted")
    return remaining


def _retryable_download_error(error: OSError | HTTPException) -> bool:
    if isinstance(error, HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    reason = error.reason if isinstance(error, URLError) else error
    return isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead, ssl.SSLEOFError))


def _ffmpeg_response_end(remote, received: int, requested_end: int, ranges: bool) -> int:
    if remote.status == 200 and received == 0:
        return FFMPEG_SIZE
    if ranges and remote.status == 206:
        content_range = re.fullmatch(r"bytes (\d{1,10})-(\d{1,10})/(\d{1,10})",
                                     remote.headers.get("Content-Range", ""))
        if content_range is not None:
            first, last, total = map(int, content_range.groups())
            if first == received and first <= last <= requested_end and total == FFMPEG_SIZE:
                return last + 1
        raise HTTPException("Inconsistent Content-Range")
    raise HTTPException("Unexpected response to FFmpeg download")


def _download_ffmpeg(url: str, pending: Path, *, ranges: bool, deadline: float, status) -> None:
    received = reported = 0
    retries = FFMPEG_RANGE_RETRIES if ranges else 0
    with pending.open("wb") as target:
        while received < FFMPEG_SIZE:
            requested_end = min(received + FFMPEG_RANGE_SIZE, FFMPEG_SIZE) - 1
            for retry in range(retries + 1):
                timeout = min(FFMPEG_IO_TIMEOUT, _ffmpeg_time_left(deadline))
                headers = {"User-Agent": "ContentFactory desktop"}
                if ranges:
                    # A full 200 response may have progressed past the first requested block.
                    if received > requested_end:
                        requested_end = min(received + FFMPEG_RANGE_SIZE, FFMPEG_SIZE) - 1
                    headers["Range"] = f"bytes={received}-{requested_end}"
                try:
                    with urlopen(Request(url, headers=headers), timeout=timeout) as remote:
                        expected = _ffmpeg_response_end(remote, received, requested_end, ranges)
                        while True:
                            _ffmpeg_time_left(deadline)
                            chunk = remote.read1(1024 * 1024)
                            if not chunk:
                                break
                            if received + len(chunk) > expected:
                                raise HTTPException("Too many bytes in FFmpeg download")
                            target.write(chunk)
                            received += len(chunk)
                            progress = 10 * (received * 10 // FFMPEG_SIZE)
                            if progress > reported:
                                status(f"Скачиваем FFmpeg ({progress} %).")
                                reported = progress
                        _ffmpeg_time_left(deadline)
                        if received != expected:
                            raise IncompleteRead(b"", expected - received)
                except (OSError, HTTPException) as exc:
                    if retry == retries or received == FFMPEG_SIZE or not _retryable_download_error(exc):
                        raise
                else:
                    break


def _fetch_ffmpeg(root: Path, cache: Path, status) -> Path:
    archive = _owned(root, cache / FFMPEG_ARCHIVE)
    if archive.is_file() and _digest(archive) == FFMPEG_SHA256:
        return archive
    deadline = monotonic() + FFMPEG_DOWNLOAD_TIMEOUT
    for attempt, url in enumerate(FFMPEG_URLS):
        if monotonic() >= deadline:
            break
        if attempt:
            status("Повторяем загрузку FFmpeg с зеркала.")
        with tempfile.NamedTemporaryFile(prefix="ffmpeg-", suffix=".zip", dir=cache, delete=False) as temp:
            pending = _owned(root, Path(temp.name))
        try:
            # The publisher's GitHub mirror also supports sliced downloads.
            _download_ffmpeg(url, pending, ranges=bool(attempt), deadline=deadline, status=status)
            if _digest(pending) != FFMPEG_SHA256:
                continue
            pending.replace(_owned(root, archive))
            return archive
        except (OSError, HTTPException):
            pass
        finally:
            pending.unlink(missing_ok=True)
    raise SetupError("Не удалось скачать и проверить архив FFmpeg. Проверьте подключение к интернету.")


def _extract_ffmpeg(archive: Path, output: Path) -> None:
    prefix = FFMPEG_ARCHIVE.removesuffix(".zip")
    with ZipFile(archive) as source:
        for name in FFMPEG_FILES:
            destination = output / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source.open(f"{prefix}/{name}") as entry, destination.open("xb") as handle:
                shutil.copyfileobj(entry, handle)


def _verified_ffmpeg(root: Path, env: dict) -> Path | None:
    local = _owned(root, root / "runtime/ffmpeg")
    local_files = [_owned(root, local / name) for name in FFMPEG_FILES]
    installed = _stored_hashes(_owned(root, local / "checksums.json"))
    if all(path.is_file() and installed.get(name) == _digest(path)
           for path, name in zip(local_files, FFMPEG_FILES)) and all(
               _ffmpeg_version(tool, local / "bin" / f"{tool}.exe", root, env) for tool in ("ffmpeg", "ffprobe")):
        return local / "bin"
    return None


def _ensure_ffmpeg(root: Path, cache: Path, env: dict, status) -> Path | None:
    if existing := _verified_ffmpeg(root, env):
        return existing

    local = _owned(root, root / "runtime/ffmpeg")
    media_tools = ("ffmpeg", "ffprobe")
    # A broken local copy must not shadow a working version found on PATH.
    existing_path = os.pathsep.join(item for item in os.environ.get("PATH", "").split(os.pathsep)
                                    if Path(item) != local / "bin")
    if all((found := shutil.which(tool, path=existing_path)) and _ffmpeg_version(tool, found, root, env)
           for tool in media_tools) and not local.exists():
        return None

    status("Устанавливаем FFmpeg и FFprobe.")
    archive = _fetch_ffmpeg(cache, cache, status)
    with tempfile.TemporaryDirectory(prefix="ffmpeg-", dir=cache) as temporary:
        staging = _owned(cache, Path(temporary))
        _extract_ffmpeg(archive, staging)
        if not all(_ffmpeg_version(tool, staging / "bin" / f"{tool}.exe", staging, env) for tool in media_tools):
            raise SetupError("Не удалось запустить установленный FFmpeg или FFprobe.")
        checksums = {name: _digest(staging / name) for name in FFMPEG_FILES}
        for name in FFMPEG_FILES:
            path = local / name
            _owned(root, path.parent).mkdir(parents=True, exist_ok=True)
            _owned(cache, staging / name).replace(_owned(root, path))
        info = staging / "checksums.json"
        info.write_text(json.dumps(checksums), encoding="utf-8")
        info.replace(_owned(root, local / "checksums.json"))
    return local / "bin"


def _montage_works(node: Path, montage: Path, env: dict) -> bool:
    cli = montage / environment.REMOTION_CLI
    return (cli.is_file() and _works([str(node), "-e", CHECK_MONTAGE], montage, env, 35)
            and _works([str(node), str(cli), "--help"], montage, env, 25))


def _ensure_montage(root: Path, cache: Path, env: dict, status, *, npm_cache: Path | None = None) -> None:
    montage = _owned(root, root / "montage")
    node = root / environment.DESKTOP_NODE
    npm = root / NPM_CLI
    inputs = {name: _owned(root, montage / name) for name in MONTAGE_INPUTS}
    hashes = {name: _digest(path) for name, path in inputs.items()}
    modules = _owned(root, montage / "node_modules")
    stamp = _owned(root, cache / "montage-inputs.json")
    if _stored_hashes(stamp) == hashes and _montage_works(node, montage, env):
        return

    status("Устанавливаем зависимости монтажа.")
    if npm_cache is None:
        npm_cache = _owned(root, cache / "npm")
    with tempfile.TemporaryDirectory(prefix="montage-", dir=cache) as temporary:
        staging = _owned(root, Path(temporary))
        for name, path in inputs.items():
            shutil.copyfile(path, staging / name)
        npm_configs = [staging / "user.npmrc", staging / "global.npmrc"]
        for config in npm_configs:
            config.touch(exist_ok=False)
        command = [str(node), str(npm), "ci", "--omit=dev", "--include=optional", "--ignore-scripts",
                   "--no-fund", "--no-audit", "--no-update-notifier", "--prefer-offline", "--loglevel=error",
                   "--maxsockets=5", "--fetch-retries=1", "--fetch-timeout=120000",
                   "--fetch-retry-mintimeout=1000", "--fetch-retry-maxtimeout=5000",
                   "--registry=https://registry.npmjs.org/",
                   f"--cache={npm_cache}", f"--userconfig={npm_configs[0]}", f"--globalconfig={npm_configs[1]}"]
        for attempt in range(2):
            try:
                _run(command, staging, env, 330)
                if not _montage_works(node, staging, env):
                    raise SetupError("Remotion или его компоненты монтажа не запускаются.")
            except (subprocess.SubprocessError, SetupError):
                if attempt:
                    raise
                status("Повторяем установку зависимостей монтажа.")
            else:
                break
        if hashes != {name: _digest(path) for name, path in inputs.items()}:
            raise SetupError("Файлы зависимостей изменились во время установки. Запустите приложение снова.")

        previous = staging / "previous"
        if modules.exists():
            _owned(root, modules).replace(_owned(root, previous))
        try:
            _owned(root, staging / "node_modules").replace(_owned(root, modules))
        except OSError:
            if previous.exists():
                _owned(root, previous).replace(_owned(root, modules))
            raise
        info = staging / "montage-inputs.json"
        info.write_text(json.dumps(hashes), encoding="utf-8")
        info.replace(stamp)


def _browser_candidates():
    for binary in (Path("Google/Chrome/Application/chrome.exe"), Path("Microsoft/Edge/Application/msedge.exe")):
        for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if base := os.environ.get(variable):
                path = Path(base) / binary
                if path.is_absolute() and path.is_file():
                    yield path


def _ensure_browser(root: Path, env: dict, status) -> Path | None:
    montage = root / "montage"
    node = root / environment.DESKTOP_NODE
    for browser in dict.fromkeys(_browser_candidates()):
        if _works([str(node), "-e", CHECK_BROWSER, str(browser)], montage, env, 35):
            return browser

    status("Проверяем браузер для монтажа.")
    _owned(root, montage / "node_modules/.remotion")
    cli = montage / environment.REMOTION_CLI
    _run([str(node), str(cli), "browser", "ensure"], montage, env, 480)
    if not _works([str(node), "-e", CHECK_BROWSER], montage, env, 35):
        raise SetupError("Браузер для монтажа не запускается.")
    return None


def _prepare(root: Path, status) -> None:
    python = _owned(root, root / "runtime/python/python.exe")
    node = _owned(root, root / environment.DESKTOP_NODE)
    npm = _owned(root, root / NPM_CLI)
    if sys.platform != "win32" or Path(sys.executable).resolve() != python:
        raise SetupError("Запустите настольное приложение через его лаунчер Windows.")
    if not node.is_file() or not npm.is_file() or not (root / "web/index.html").is_file():
        raise SetupError("В пакете приложения отсутствуют обязательные файлы.")
    try:
        import publicsuffixlist  # noqa: F401
        import yaml  # noqa: F401
    except ImportError as exc:
        raise SetupError("В пакете приложения не найдены зависимости Python.") from exc

    cache = _owned(root, root / "runtime/cache")
    cache.mkdir(exist_ok=True)
    profile_app = data_directory(root)
    shared_cache = _owned(profile_app, profile_app / "runtime/cache")
    shared_cache.mkdir(exist_ok=True)
    env = _tool_env(root, cache)
    if not _works([str(node), "-e", CHECK_NODE], root, env):
        raise SetupError("Не удалось запустить встроенный Node.js для Windows x64.")
    env_path = [str(root / environment.DESKTOP_NODE.parent)]
    with lock_file(_owned(shared_cache, shared_cache / "setup.lock"), timeout=15):
        media_bin = None
        if profile_app != root:
            archive = _owned(shared_cache, shared_cache / FFMPEG_ARCHIVE)
            if archive.is_file() and _digest(archive) == FFMPEG_SHA256:
                media_bin = _verified_ffmpeg(profile_app, env)
        if media_bin is None:
            media_bin = _ensure_ffmpeg(root, shared_cache, env, status)
        if media_bin:
            env_path.insert(0, str(media_bin))
        try:
            _ensure_montage(root, cache, env, status, npm_cache=_owned(shared_cache, shared_cache / "npm"))
        except (OSError, subprocess.SubprocessError) as exc:
            raise SetupError("Не удалось установить зависимости монтажа.") from exc
        try:
            browser = _ensure_browser(root, env, status)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SetupError("Не удалось подготовить браузер для монтажа.") from exc
    os.environ["PATH"] = os.pathsep.join([*env_path, os.environ.get("PATH", "")])
    os.environ.update(TEMP=env["TEMP"], TMP=env["TMP"])
    os.environ[environment.DESKTOP_FLAG] = "1"
    os.environ.pop(environment.DESKTOP_BROWSER, None)
    if browser:
        os.environ[environment.DESKTOP_BROWSER] = str(browser)


def _detach_input():
    # Windows children must not inherit the pipe that the shutdown thread reads.
    standard = sys.stdin.fileno()
    protocol = os.dup(standard)
    try:
        os.set_inheritable(protocol, False)
        with open(os.devnull, "rb", buffering=0) as unused_input:
            os.dup2(unused_input.fileno(), standard)
        return os.fdopen(protocol, encoding="utf-8", errors="replace")
    except OSError:
        os.close(protocol)
        raise


def _stop_on_input(server: ThreadingHTTPServer, commands) -> None:
    for command in commands:
        if command.strip() == "CF_STOP":
            break
    server.shutdown()


def _serve(root: Path, ready, commands=None, port: int = 0) -> str | None:
    import serve
    from factory.env import load_env

    data = data_directory(root)
    projects = _owned(data, data / "projects")
    projects.mkdir(exist_ok=True)
    profile = _owned(data, data / ".env")
    if not profile.exists():
        profile.touch(exist_ok=True)
    load_env(data)
    if data != root:
        for setting in ("CONTENT_FACTORY_WANGP_ROOT", "CONTENT_FACTORY_LORA_DIR"):
            value = os.environ.get(setting)
            if value and not Path(value).is_absolute():
                os.environ[setting] = str(data / value)
    serve.PROJECTS_ROOT = projects
    serve.ENV_ROOT = data

    while True:
        try:
            server = ThreadingHTTPServer((HOST, port), serve.Handler)
        except OSError:
            if not port:
                raise
            port = 0  # The preferred port is only for retaining the WebView origin on restart.
            continue
        with server:
            if server.server_port == 8765:
                continue  # Порт обычной панели не участвует в протоколе лаунчера.
            serve.configure_updates(server, root=root)
            ready(f"http://{HOST}:{server.server_port}/")
            source = sys.stdin if commands is None else commands
            threading.Thread(target=_stop_on_input, args=(server, source), daemon=True).start()
            server.serve_forever(poll_interval=0.15)
        return serve.finish_update(server)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--desktop-port", type=int, default=0)
    protocol = sys.stdout

    def emit(prefix, message):
        print(f"{prefix} {message}", file=protocol, flush=True)

    try:
        args, unknown = parser.parse_known_args(argv)
        if unknown or args.desktop_port == 8765 or not 0 <= args.desktop_port <= 65535:
            raise SetupError("Неизвестный параметр запуска приложения.")
        root = SCRIPTS.parent
        with redirect_stdout(sys.stderr):
            emit("CF_STATUS", "Проверяем компоненты приложения.")
            commands = _detach_input() if not args.check and sys.platform == "win32" else None
            _prepare(root, lambda message: emit("CF_STATUS", message))
            if args.check:
                emit("CF_STATUS", "Компоненты приложения готовы.")
            else:
                os.chdir(root)
                update = _serve(root, lambda url: emit("CF_READY", url), commands, args.desktop_port)
                if update is not None:
                    emit("CF_UPDATE", update)
    except SetupError as exc:
        emit("CF_ERROR", str(exc))
        return 1
    except LockBusy:
        emit("CF_ERROR", "Другая копия приложения настраивает компоненты. Повторите запуск позже.")
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception:
        emit("CF_ERROR", "Не удалось запустить настольное приложение.")
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
