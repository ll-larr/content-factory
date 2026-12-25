"""Обновление исходников из проверенной ветки master Content Factory."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from factory.providers.local_state import LockBusy, lock_file
from factory.updates import LocalVersionAhead, UpdateBlocked, valid_version
from panel_supervisor import (DEPENDENCY_CACHE, dependency_venv, is_redirect,
                              requirements_id, venv_python)


MASTER_URL = "https://github.com/ll-larr/content-factory.git"
MASTER_API = "https://api.github.com/repos/ll-larr/content-factory/branches/master"
_MASTER_REF = "refs/heads/master"
_NETWORK_TIMEOUT = 12
_FORBIDDEN_CONFIG = ("include.", "includeif.", "url.", "http.", "credential.",
                     "filter.", "extensions.", "submodule.", "lfs.")
_FORBIDDEN_CORE = {"worktree", "sparsecheckout", "sparsecheckoutcone", "ignorestat"}
_GIT_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_START",
                    "rebase-merge", "rebase-apply", "sequencer", "index.lock", "HEAD.lock")
_GIT_DIRECTORIES = ("objects", "objects/pack", "objects/info", "refs", "refs/heads",
                    "logs", "logs/refs", "logs/refs/heads")
_DATA_PREFIXES = ("projects", ".venv", ".git", "docs", ".pytest_cache", "spike",
                  ".superpowers", ".understand-anything", "graphify-out", ".playwright-mcp",
                  "montage/node_modules", "montage/out")
_DATA_FILES = {".env", ".claude/settings.local.json", "openrouter-models.json"}
_UNSAFE_FILENAME = re.compile(
    r'(?:[<>:"\\|?*\x00-\x1f]|^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$))',
    re.IGNORECASE,
)
_PYTHON_REQUIREMENTS = "requirements.txt"
_MONTAGE_REQUIREMENTS = ("montage/package.json", "montage/package-lock.json")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _master() -> tuple[str, str]:
    request = Request(MASTER_API, headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": "ContentFactory-Panel"})
    try:
        with build_opener(_NoRedirect).open(request, timeout=_NETWORK_TIMEOUT) as response:
            data = json.loads(response.read(256 * 1024))
        version = data["commit"]["sha"]
        title = data["commit"]["commit"]["message"].split("\n", 1)[0][:240].strip()
        if not valid_version(version):
            raise ValueError("Некорректный SHA")
    except HTTPError as error:
        if error.code == 429 or error.headers.get("X-RateLimit-Remaining") == "0":
            raise RuntimeError("GitHub временно ограничил проверки обновлений.") from None
        raise RuntimeError("GitHub не вернул версию Content Factory из ветки master.") from None
    except (URLError, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise RuntimeError("Не удалось проверить ветку master Content Factory на GitHub.") from None
    return version, title


def _entry(path: Path, *, directory: bool = False) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        raise UpdateBlocked("Обновление меняет назначение пути внутри рабочей копии.") from None
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if is_redirect(info) or not correct_type:
        raise UpdateBlocked("В пути обновления есть ссылка или файл неожиданного типа.")
    return info


def _path_components(path: str) -> list[str]:
    parts = path.split("/")
    if any(not part or part in {".", ".."} or part.endswith((".", " "))
           or _UNSAFE_FILENAME.search(part) for part in parts):
        raise UpdateBlocked("В обновлении есть небезопасные имена файлов.")
    return parts


def _is_local_data(path: str) -> bool:
    name = path.casefold()
    return (name in _DATA_FILES or name.startswith(".env.") and name != ".env.example"
            or any(name == prefix or name.startswith(prefix + "/") for prefix in _DATA_PREFIXES))


class GitUpdateBackend:
    mode = "git"

    def __init__(self, root: Path, *, restart: bool, ensure_idle=lambda: None):
        self.root = root.resolve()
        self.git_dir = self.root / ".git"
        self._restart = restart
        self._ensure_idle = ensure_idle
        executable = shutil.which("git")
        self._git = str(Path(executable).resolve()) if executable else None
        if self._git and Path(self._git).is_relative_to(self.root):
            self._git = None
        self._eol_config = self._line_endings()
        self._current = self._read_head()

    def _line_endings(self) -> list[str]:
        """Сохранить CRLF штатного клона при изоляции настроек Git."""
        config = []
        if self._git:
            for key, valid in (("core.autocrlf", {"true", "false", "input"}),
                               ("core.eol", {"lf", "crlf", "native"})):
                try:
                    result = subprocess.run([self._git, "config", "--get", key], cwd=self.root,
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=4,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except (OSError, subprocess.SubprocessError):
                    continue
                value = result.stdout.decode("ascii", errors="replace").strip().lower()
                if result.returncode == 0 and value in valid:
                    config += ["-c", f"{key}={value}"]
        return config

    def _run(self, *args: str, timeout=8, ok=(0,), network=False) -> subprocess.CompletedProcess:
        if not self._git:
            raise UpdateBlocked("Установите Git и запустите панель снова.")
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
                   GIT_NO_REPLACE_OBJECTS="1", GIT_LFS_SKIP_SMUDGE="1")
        command = [self._git, "--no-optional-locks", "--no-replace-objects",
                   "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
                   "-c", "core.protectNTFS=true", "-c", "core.protectHFS=true",
                   "-c", "maintenance.auto=false", "-c", "submodule.recurse=false",
                   "-c", "protocol.allow=never", *self._eol_config]
        if network:
            command += ["-c", "protocol.https.allow=always", "-c", "http.sslVerify=true",
                        "-c", "http.followRedirects=false", "-c", "credential.helper=",
                        "-c", "fetch.fsckObjects=true"]
        try:
            result = subprocess.run([*command, *args], cwd=self.root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise RuntimeError("Git не ответил вовремя. Повторите попытку.") from None
        except OSError:
            raise RuntimeError("Не удалось запустить Git.") from None
        if result.returncode not in ok:
            if network:
                raise RuntimeError("Git не смог загрузить проверенную ветку master с GitHub.")
            raise UpdateBlocked("Git не смог безопасно обновить рабочую копию. Проверьте git status.")
        return result

    def _read_head(self) -> str | None:
        try:
            head = self._run("rev-parse", "--verify", "HEAD", timeout=4).stdout.decode("ascii").strip()
            return head if valid_version(head) else None
        except (OSError, RuntimeError, UnicodeError):
            return None

    def current_version(self) -> str | None:
        return self._current

    def check(self) -> tuple[str, str]:
        return _master()

    def state_directory(self) -> Path | None:
        try:
            return self.git_dir if _entry(self.git_dir, directory=True) else None
        except (OSError, UpdateBlocked):
            return None

    def _clean_checkout(self) -> None:
        if not self._restart:
            raise UpdateBlocked("Запустите панель штатным лаунчером для перезапуска после обновления.")
        if not self.state_directory():
            raise UpdateBlocked("Автоматическое обновление требует отдельного клона Git.")
        for name in _GIT_DIRECTORIES:
            _entry(self.git_dir / name, directory=True)
        for name in ("config", "HEAD", "index", "packed-refs", "refs/heads/master",
                     "logs/HEAD", "logs/refs/heads/master"):
            _entry(self.git_dir / name)
        for item in (self.git_dir / "objects").iterdir():
            if is_redirect(item.lstat()):
                raise UpdateBlocked("Хранилище объектов Git находится по небезопасному пути.")
        if any(os.path.lexists(self.git_dir / name) for name in ("shallow", "objects/info/alternates",
                                                               "commondir", "info/grafts")):
            raise UpdateBlocked("Для обновления нужен обычный полный клон Content Factory.")
        if any(os.path.lexists(self.git_dir / name) for name in _GIT_IN_PROGRESS):
            raise UpdateBlocked("Завершите операцию Git перед установкой обновления.")
        config = self._run("config", "--local", "--name-only", "--null", "--list").stdout
        keys = config.decode("utf-8", errors="replace").casefold().split("\0")
        if any(key.startswith(_FORBIDDEN_CONFIG) or key.removeprefix("core.") in _FORBIDDEN_CORE
               or key.startswith("remote.https:") or key.endswith((".promisor", ".partialclonefilter"))
               for key in keys):
            raise UpdateBlocked("Настройки Git в этой копии не подходят для автоматического обновления.")
        top = self._run("rev-parse", "--show-toplevel").stdout.decode("utf-8").rstrip("\r\n")
        if Path(top).resolve() != self.root:
            raise UpdateBlocked("Панель должна быть запущена из корня клона Content Factory.")
        branch = self._run("symbolic-ref", "--quiet", "HEAD", ok=(0, 1)).stdout.strip()
        if branch != _MASTER_REF.encode("ascii"):
            raise UpdateBlocked("Для установки переключите рабочую копию на ветку master.")
        if self._read_head() != self._current or self._current is None:
            raise UpdateBlocked("Версия на диске изменилась. Перезапустите панель.")
        files = self._run("ls-files", "-v", "-z").stdout.split(b"\0")
        if any(not entry.startswith(b"H ") for entry in files if entry):
            raise UpdateBlocked("В индексе Git есть скрытые или частично выгруженные файлы.")
        if self._run("status", "--porcelain=v1", "-z", "--untracked-files=all").stdout:
            raise UpdateBlocked("В рабочей копии есть локальные изменения. Сохраните их перед обновлением.")

    def _fetch_master(self) -> None:
        self._run("fetch", "--no-tags", "--no-prune", "--no-prune-tags", "--no-recurse-submodules",
                  "--no-auto-maintenance", "--no-write-fetch-head", "--refmap=", "--",
                  MASTER_URL, _MASTER_REF, timeout=90, network=True)

    def _ensure_candidate(self, version: str) -> set[str]:
        local = self._run("cat-file", "-t", version, ok=(0, 1, 128))
        if local.returncode:
            self._fetch_master()
            local = self._run("cat-file", "-t", version, ok=(0, 1, 128))
        if local.returncode or local.stdout.strip() != b"commit":
            raise RuntimeError("На GitHub появилась другая версия. Проверьте обновления ещё раз.")
        if self._run("merge-base", "--is-ancestor", self._current, version, ok=(0, 1)).returncode:
            raise UpdateBlocked("Локальная ветка master расходится с GitHub. Обновление требует ручной проверки.")
        return self._safe_changes(version)

    def _tree(self, version: str) -> dict[str, str]:
        tree = {}
        for row in self._run("ls-tree", "-r", "-z", version).stdout.split(b"\0"):
            if row:
                metadata, name = row.split(b"\t", 1)
                tree[name.decode("utf-8")] = metadata.split(b" ", 1)[0].decode("ascii")
        return tree

    def _safe_changes(self, version: str) -> set[str]:
        current = self._tree(self._current)
        target = self._tree(version)
        changed = {item.decode("utf-8") for item in self._run(
            "diff", "--name-only", "--no-renames", "-z", self._current, version, "--").stdout.split(b"\0") if item}
        seen = {}
        for name in target:
            parts = _path_components(name)
            for index in range(1, len(parts) + 1):
                prefix = "/".join(parts[:index])
                if seen.setdefault(prefix.casefold(), prefix) != prefix:
                    raise UpdateBlocked("В обновлении есть конфликтующие регистры имён файлов.")
        for name in changed:
            if (_is_local_data(name) or target.get(name, "100644") not in {"100644", "100755"}
                    or current.get(name, "100644") not in {"100644", "100755"}):
                raise UpdateBlocked("Обновление затрагивает локальные данные или специальные файлы.")
            parts = _path_components(name)
            for index in range(1, len(parts)):
                _entry(self.root.joinpath(*parts[:index]), directory=True)
            exists = _entry(self.root.joinpath(*parts))
            if exists and name not in current:
                raise UpdateBlocked("Файл из обновления совпадает с существующим локальным файлом.")
        return changed

    def writable_reason(self, latest: str | None = None) -> str | None:
        if (valid_version(latest) and self._current and latest != self._current
                and self._run("merge-base", "--is-ancestor", latest, self._current,
                              ok=(0, 1, 128)).returncode == 0):
            raise LocalVersionAhead("Запущенная версия уже содержит последний коммит GitHub.")
        self._clean_checkout()
        if latest is not None and latest != self._current:
            self._ensure_candidate(latest)
        return None

    def _version_still_current(self, version: str) -> None:
        latest, _ = self.check()
        if latest != version:
            raise RuntimeError("Ветка master обновилась. Проверьте доступную версию ещё раз.")

    def _dependency_cache(self) -> Path:
        cache = self.git_dir / DEPENDENCY_CACHE
        _entry(cache, directory=True)
        cache.mkdir(mode=0o700, exist_ok=True)
        return cache

    @staticmethod
    def _install_dependencies(command: list[str], cwd: Path, label: str, timeout: int) -> None:
        try:
            subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                           check=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (subprocess.SubprocessError, OSError):
            raise RuntimeError(f"Не удалось подготовить {label} для обновления.") from None

    def _prepare_python(self, version: str) -> None:
        requirements = self._run("show", f"{version}:{_PYTHON_REQUIREMENTS}").stdout
        cache = self._dependency_cache()
        venv = dependency_venv(self.root, requirements_id(requirements))
        if _entry(venv, directory=True):
            if _entry(venv / ".ready") and venv_python(venv).is_file():
                return
            venv.rename(cache / f"python-incomplete-{uuid.uuid4().hex}")
        self._install_dependencies([sys.executable, "-m", "venv", "--copies", str(venv)], cache,
                                   "окружение Python", 120)
        requirements_file = venv / "requirements.txt"
        requirements_file.write_bytes(requirements)
        self._install_dependencies(
            [str(venv_python(venv)), "-m", "pip", "--disable-pip-version-check", "--no-input",
             "install", "-r", str(requirements_file)], venv, "зависимости Python", 600)
        (venv / ".ready").touch(exist_ok=False)

    @contextmanager
    def _prepare_node(self, version: str, changed: set[str]):
        if changed.isdisjoint(_MONTAGE_REQUIREMENTS):
            yield None
            return
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm or Path(npm).resolve().is_relative_to(self.root):
            raise RuntimeError("Для обновления зависимостей монтажа установите Node.js с npm.")
        cache = self._dependency_cache()
        with tempfile.TemporaryDirectory(prefix="montage-", dir=cache) as temporary:
            staging = Path(temporary)
            for path in _MONTAGE_REQUIREMENTS:
                (staging / Path(path).name).write_bytes(self._run("show", f"{version}:{path}").stdout)
            self._install_dependencies([npm, "ci", "--no-audit", "--no-fund"], staging,
                                       "зависимости монтажа", 600)
            modules = staging / "node_modules"
            if not _entry(modules, directory=True):
                raise RuntimeError("npm не подготовил зависимости монтажа.")
            yield modules

    @contextmanager
    def _activate_node(self, modules: Path | None):
        if modules is None:
            yield
            return
        _entry(self.root / "montage", directory=True)
        installed = self.root / "montage" / "node_modules"
        old = None
        if _entry(installed, directory=True):
            old = modules.parent.parent / f"montage-previous-{uuid.uuid4().hex}"
            installed.rename(old)
        try:
            modules.rename(installed)
            try:
                yield
            except BaseException:
                installed.rename(modules)
                raise
        except BaseException:
            if old is not None:
                old.rename(installed)
            raise

    def install(self, version: str):
        if not valid_version(version) or version == self._current:
            raise UpdateBlocked("Укажите новую версию из ветки master.")
        if not self.state_directory():
            raise UpdateBlocked("Автоматическое обновление требует отдельного клона Git.")
        lock = self.git_dir / ".content-factory-install.lock"
        _entry(lock)
        try:
            with lock_file(lock, timeout=0):
                self._version_still_current(version)
                self._clean_checkout()
                changed = self._ensure_candidate(version)
                if _PYTHON_REQUIREMENTS in changed:
                    self._prepare_python(version)
                with self._prepare_node(version, changed) as modules:
                    self._ensure_idle()
                    self._version_still_current(version)
                    self._clean_checkout()
                    self._safe_changes(version)
                    with self._activate_node(modules):
                        self._run("merge", "--ff-only", "--no-overwrite-ignore", "--no-autostash",
                                  "--no-edit", "--no-stat", version, timeout=90)
                        if self._read_head() != version:
                            raise RuntimeError("Git не подтвердил установленную версию. Проверьте git status.")
        except LockBusy:
            raise UpdateBlocked("Другая панель уже обновляет эту рабочую копию.") from None
        return lambda: None
