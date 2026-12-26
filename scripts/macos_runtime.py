"""Запуск панели из пакета macOS с данными вне подписанного приложения."""

from __future__ import annotations

import argparse
import errno
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from factory import environment  # noqa: E402
from factory.env import load_env  # noqa: E402
from factory.macos_updates import MacOSUpdateBackend  # noqa: E402
from factory.providers.local_state import LockBusy, StateError, lock_file, private_directory, write_atomic  # noqa: E402
import serve  # noqa: E402


class LaunchError(RuntimeError):
    """Сообщение, которое лаунчер может показать пользователю."""


class PanelHandler(serve.Handler):
    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self.headers.get_all("Host") != [f"{serve.HOST}:{self.server.server_port}"]:
            self.send_error(403)
            return False
        return True


def _profile_directory(requested: Path, smoke: bool) -> Path:
    if not requested.is_absolute() or not requested.name or ".." in requested.parts:
        raise LaunchError("Нужен абсолютный путь к папке данных Content Factory.")
    profile = requested.parent.resolve() / requested.name
    if profile.is_relative_to(ROOT):
        raise LaunchError("Папка данных должна находиться за пределами приложения.")
    if smoke:
        profile.mkdir(mode=0o700)
    return private_directory(profile)


def _regular_file(path: Path, *, create: bool = False) -> None:
    if create:
        try:
            path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not create:
            return
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise LaunchError(f"Замените ссылку «{path.name}» обычным файлом в папке данных.")


def _tool_path(home: Path) -> str:
    custom = os.environ.get("CONTENT_FACTORY_MACOS_PATH", "").split(os.pathsep)
    inherited = os.environ.get("PATH", "").split(os.pathsep)
    standard = [str(home / name) for name in (
        ".local/bin", ".codex/bin", ".npm-global/bin", ".volta/bin", "Library/pnpm",
    )]
    paths = [*custom, str(ROOT / environment.MACOS_NODE.parent), *inherited, *standard,
             "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin",
             "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return os.pathsep.join(dict.fromkeys(path for path in paths if Path(path).is_absolute()))


def _configure(profile: Path) -> None:
    serve.PROJECTS_ROOT = private_directory(profile / "projects")
    serve.ENV_ROOT = profile
    _regular_file(profile / ".env", create=True)
    os.environ[environment.MACOS_PROFILE] = str(profile)
    load_env(profile)

    # The bundle supplies read-only Python and Node runtimes. Child processes
    # should neither import a host environment nor write bytecode into the app.
    for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONPYCACHEPREFIX"):
        os.environ.pop(key, None)
    os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                      PATH=_tool_path(Path.home()), XDG_STATE_HOME=str(profile / "state"))
    if not os.environ.get("SSL_CERT_FILE"):
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()
    for key in ("CONTENT_FACTORY_WANGP_ROOT", "CONTENT_FACTORY_WANGP_PYTHON", "CONTENT_FACTORY_LORA_DIR"):
        path = os.environ.get(key)
        if path and not Path(path).is_absolute():
            os.environ[key] = str(profile / path)


def _listen(port_file: Path) -> ThreadingHTTPServer:
    _regular_file(port_file)
    try:
        with port_file.open(encoding="ascii", errors="replace") as saved:
            port = int(saved.read(8))
    except (ValueError, FileNotFoundError):
        port = 0
    if not 1024 <= port <= 65535 or port == 8765:
        port = 0

    while True:
        try:
            server = ThreadingHTTPServer((serve.HOST, port), PanelHandler)
        except OSError as error:
            if not port or error.errno not in {errno.EADDRINUSE, errno.EACCES}:
                raise
        else:
            if server.server_port != 8765:
                try:
                    write_atomic(port_file, f"{server.server_port}\n".encode("ascii"))
                except OSError:
                    server.server_close()
                    raise
                return server
            server.server_close()
        port = 0


def _stop_on_input(server: ThreadingHTTPServer) -> None:
    for line in sys.stdin:
        if line.strip() != "CF_STOP":
            continue
        if not server.updates.begin_shutdown():
            print("CF_BUSY", flush=True)
            continue
        break
    server.shutdown()


def _run_panel(server: ThreadingHTTPServer) -> None:
    print(f"CF_READY http://{serve.HOST}:{server.server_port}/", flush=True)
    Thread(target=_stop_on_input, args=(server,), daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.15)
    finally:
        serve.RUNNER.cancel()


def _smoke_test(server: ThreadingHTTPServer, profile: Path) -> None:
    montage = ROOT / "montage"
    subprocess.run([str(ROOT / environment.MACOS_NODE), str(montage / environment.REMOTION_CLI), "--help"],
                   cwd=montage, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=40)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, payload=None):
        connection = HTTPConnection(serve.HOST, server.server_port, timeout=10)
        try:
            connection.request("GET" if payload is None else "POST", path,
                               body=json.dumps(payload) if payload is not None else None,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise LaunchError(f"Проверка macOS не пройдена. {path} вернул {response.status}.")
            return json.loads(data) if response.headers.get_content_type() == "application/json" else data
        finally:
            connection.close()

    try:
        if (b"Content Factory" not in request("/") or not request("/app.js")
                or request("/api/projects")["projects"] or request("/api/updates")["status"] != "unsupported"):
            raise LaunchError("Проверка macOS не пройдена. Панель или список проектов недоступны.")
        name = "macos-smoke"
        request("/api/new", {"name": name, "theme": "Проверка сборки", "genre": "animation",
                             "format": "wide_16x9", "audience": "6–9", "language": "ru",
                             "episodes": 1, "episode_duration_sec": 60})
        request("/api/keys", {"provider": "WaveSpeed", "value": "macos-smoke-placeholder"})
        if (name not in request("/api/projects")["projects"]
                or not (profile / "projects" / name / "project.json").is_file()
                or "WAVESPEED_API_KEY=macos-smoke-placeholder" not in (profile / ".env").read_text(encoding="utf-8")):
            raise LaunchError("Проверка macOS не пройдена. Проект или настройки не записаны в профиль.")
    finally:
        server.shutdown()
        thread.join()
    print("Проверка macOS пройдена. Панель, профиль и Remotion готовы.", flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-dir", type=Path, required=True)
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args(argv)
    os.umask(0o077)
    handoff = None
    try:
        profile = _profile_directory(args.profile_dir, args.smoke_test)
        lock = profile / "panel.lock"
        _regular_file(lock, create=True)
        with lock_file(lock, timeout=0):
            os.chdir(ROOT)
            _configure(profile)
            with _listen(profile / "listen-port") as server:
                if args.smoke_test:
                    _smoke_test(server, profile)
                else:
                    serve.configure_updates(server, root=ROOT, backend=MacOSUpdateBackend(ROOT, profile))
                    _run_panel(server)
            if not args.smoke_test:
                handoff = serve.finish_update(server)
    except LockBusy:
        print("CF_ERROR Content Factory уже запущен. Откройте панель через значок приложения в Dock.", flush=True)
        return 1
    except (LaunchError, StateError) as error:
        print(f"CF_ERROR {error}", flush=True)
        return 1
    except (OSError, ImportError, subprocess.SubprocessError, ValueError) as error:
        print(f"CF_ERROR Не удалось запустить локальную панель. {error}", flush=True)
        return 1
    if handoff is not None:
        print(f"CF_UPDATE {handoff}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
