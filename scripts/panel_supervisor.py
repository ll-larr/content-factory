"""Запуск сервера из Git и повторный запуск после установки обновления."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


RESTART_EXIT_CODE = 75
CHILD_FLAG = "--panel-server-process"
DEPENDENCY_CACHE = "content-factory-dependencies"


def is_redirect(info: os.stat_result) -> bool:
    # Windows symlinks and junctions have the name-surrogate bit. OneDrive
    # placeholders do not redirect to a second filesystem path.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def requirements_id(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def dependency_venv(root: Path, digest: str) -> Path:
    return root / ".git" / DEPENDENCY_CACHE / f"python-{sys.implementation.cache_tag}-{digest}"


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed_python(root: Path) -> str:
    """Найти окружение, подготовленное для текущего requirements.txt."""
    try:
        requirements = root / "requirements.txt"
        if is_redirect(requirements.lstat()):
            return sys.executable
        venv = dependency_venv(root, requirements_id(requirements.read_bytes()))
        python = venv_python(venv)
        for directory in (root / ".git", venv.parent, venv, python.parent):
            info = directory.lstat()
            if is_redirect(info) or not stat.S_ISDIR(info.st_mode):
                return sys.executable
        if all(stat.S_ISREG(info.st_mode) and not is_redirect(info)
               for info in ((venv / ".ready").lstat(), python.lstat())):
            return str(python)
    except OSError:
        pass
    return sys.executable


def supervise(root: Path, arguments: list[str]) -> int:
    """Сохранить исходный процесс и консоль лаунчера на Windows и POSIX."""
    with tempfile.TemporaryDirectory(prefix="content-factory-panel-") as directory:
        port_file = Path(directory) / "port"
        child_options = [CHILD_FLAG, "--panel-port-file", str(port_file)]
        restart_options = []
        while True:
            command = [installed_python(root), str(root / "scripts" / "serve.py"),
                       *child_options, *arguments, *restart_options]
            with subprocess.Popen(command) as server:
                try:
                    status = server.wait()
                except KeyboardInterrupt:
                    try:
                        server.wait()
                    except KeyboardInterrupt:
                        server.terminate()
                    return 0
            if status != RESTART_EXIT_CODE:
                return status
            restart_options = ["--no-browser", "--port", port_file.read_text(encoding="ascii")]
