"""Локальный Codex CLI и повторно используемый статус входа для панели."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
from pathlib import Path

LOGIN_HINT = "Codex требует входа через ChatGPT. Выполни `codex login`."
STATUS_TIMEOUT_SECONDS = 5
STATUS_CACHE_SECONDS = 10

_SYSTEM_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "TEMP", "TMP", "TMPDIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}
_DOTENV_AUTH = {
    "CODEX_HOME", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
    "CODEX_OPENAI_BASE_URL", "CODEX_CHATGPT_BASE_URL",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE",
    "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_FEDERATION_RULE_ID",
    "CHATGPT_BASE_URL",
}
_DOTENV_ASSIGNMENT = re.compile(
    r"(?m)^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=")

# Для обоих вызовов используется встроенный OpenAI-провайдер Codex с адресом
# ChatGPT. Даже смена сохранённого входа между status и exec не отправит запрос
# на платный API OpenAI.
_CHATGPT_CONFIG = (
    'model_provider="openai"',
    'chatgpt_base_url="https://chatgpt.com/backend-api/"',
    'openai_base_url="https://chatgpt.com/backend-api/codex"',
)
_EXEC_CONFIG = (
    'approval_policy="never"',
    'project_doc_max_bytes=0',
    'project_root_markers=[]',
    'mcp_servers={}',
    'features.shell_tool=false',
    'features.shell_snapshot=false',
    'features.unified_exec=false',
    'features.view_image=false',
    'features.apps=false',
    'features.plugins=false',
    'features.hooks=false',
    'features.browser_use=false',
    'features.computer_use=false',
    'features.memories=false',
    'features.multi_agent=false',
    'features.multi_agent_v2=false',
    'features.skill_mcp_dependency_install=false',
)


class CodexSetupError(RuntimeError):
    """CLI или сохранённый вход недоступен для этого режима."""


def _find_executable() -> str | None:
    found = shutil.which("codex")
    if not found:
        return shutil.which("codex.exe") if os.name == "nt" else None
    launcher = Path(found).resolve()
    if launcher.suffix.lower() in {".cmd", ".bat"} and os.name == "nt":
        npm_modules = (launcher.parent.parent if launcher.parent.name == ".bin"
                       else launcher.parent / "node_modules")
        package = npm_modules / "@openai" / "codex"
    elif launcher.name == "codex.js" and launcher.parent.name == "bin":
        package = launcher.parent.parent
        npm_modules = package.parent.parent
    else:
        return str(launcher)

    # Запускаем бинарник из npm-пакета напрямую. Тогда таймаут останавливает
    # сам Codex, а произвольные параметры не проходят через cmd.exe.
    system = {"Windows": ("win32", "pc-windows-msvc", "codex.exe"),
              "Linux": ("linux", "unknown-linux-musl", "codex"),
              "Darwin": ("darwin", "apple-darwin", "codex")}.get(platform.system())
    if system:
        os_package, target, binary = system
        arm = platform.machine().lower() in {"arm64", "aarch64"}
        arch, rust_arch = ("arm64", "aarch64") if arm else ("x64", "x86_64")
        dependency = f"codex-{os_package}-{arch}"
        for root in (package / "node_modules" / "@openai" / dependency,
                     npm_modules / "@openai" / dependency, package):
            vendor = root / "vendor" / f"{rust_arch}-{target}"
            for directory in ("bin", "codex"):
                executable = vendor / directory / binary
                if executable.is_file():
                    return str(executable)
    return shutil.which("codex.exe") if os.name == "nt" else str(launcher)


def _auth_storage_config(home: Path) -> list[str]:
    # CLI читает этот .env до разбора флагов и может восстановить ключ из него.
    try:
        dotenv = (home / ".env").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        dotenv = ""
    names = {name.upper() for name in _DOTENV_ASSIGNMENT.findall(dotenv)}
    blocked = sorted(name for name in names if name in _DOTENV_AUTH
                     or name.startswith(("OPENAI_WORKLOAD_", "OPENAI_IDENTITY_", "OPENAI_SPIFFE_")))
    if blocked:
        raise CodexSetupError(
            "В `CODEX_HOME/.env` заданы параметры входа или провайдера Codex "
            f"({', '.join(blocked)}). Убери их оттуда, чтобы использовать вход через ChatGPT.")

    # exec --ignore-user-config пропускает выбор хранилища. Передаём одну
    # настройку и в status, и в exec. Сами учётные данные читает только CLI.
    try:
        with (home / "config.toml").open("rb") as file:
            config = tomllib.load(file)
    except FileNotFoundError:
        config = {}
    storage = config.get("cli_auth_credentials_store", "file")
    if storage not in ("file", "keyring", "auto", "ephemeral"):
        raise CodexSetupError("Проверь cli_auth_credentials_store в настройках Codex.")
    options = [f'cli_auth_credentials_store="{storage}"']
    features = config.get("features", {})
    secret_storage = features.get("secret_auth_storage") if isinstance(features, dict) else None
    if isinstance(secret_storage, bool):
        options.append(f"features.secret_auth_storage={str(secret_storage).lower()}")
    return options


def _codex_home() -> Path:
    custom_home = os.environ.get("CODEX_HOME")
    return Path(custom_home).resolve() if custom_home else Path.home() / ".codex"


def _system_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items()
            if name.upper() in _SYSTEM_ENV}


class CodexCLI:
    def __init__(self) -> None:
        self.binary = _find_executable()
        if not self.binary:
            raise CodexSetupError(
                "CLI codex не найден в PATH. Установи Codex CLI и выполни `codex login`.")
        try:
            self.home = _codex_home()
            self.config = (*_CHATGPT_CONFIG, *_auth_storage_config(self.home))
        except CodexSetupError:
            raise
        except (OSError, ValueError, RuntimeError):
            raise CodexSetupError("Не удалось прочитать настройки входа Codex CLI.") from None
        self.env = _system_environment()
        self.env["CODEX_HOME"] = str(self.home)

    def run(self, args: list[str], cwd: Path, *, timeout: int,
            prompt: str | None = None) -> subprocess.CompletedProcess:
        cmd = [self.binary]
        for option in self.config:
            cmd.extend(("-c", option))
        cmd.extend(args)
        return subprocess.run(
            cmd, input=prompt, stdin=subprocess.DEVNULL if prompt is None else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=cwd, env=self.env, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def login_reason(self, cwd: Path) -> str:
        try:
            status = self.run(["login", "status"], cwd, timeout=STATUS_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return "Codex CLI не ответил на `codex login status`."
        except (OSError, subprocess.SubprocessError):
            return "Не удалось запустить `codex login status`. Проверь установку Codex CLI."
        if status.returncode == 0:
            message = (status.stderr or status.stdout or "").strip()
            if message == "Logged in using ChatGPT":
                return ""
        return LOGIN_HINT

    def exec_args(self, output: Path, model: str | None, effort: str | None, *,
                  images: list[Path] | None = None) -> list[str]:
        args = ["exec", "--sandbox", "read-only", "--skip-git-repo-check",
                "--ephemeral", "--ignore-user-config",
                "--color", "never", "--json", "--output-last-message", str(output)]
        for image in images or ():
            args.extend(("--image", str(image)))
        args.extend(("-c", 'web_search="disabled"' if images else 'web_search="live"'))
        for option in _EXEC_CONFIG:
            args.extend(("-c", option))
        if model:
            args.extend(("--model", model))
        if effort:
            args.extend(("-c", "model_reasoning_effort=" + json.dumps(effort)))
        return [*args, "-"]


_status_lock = threading.Lock()
_status_cache: tuple[tuple, float, str] | None = None


def availability_reason() -> str:
    """Панель опрашивает несколько источников подряд и делит один статус CLI."""
    global _status_cache
    try:
        cli = CodexCLI()
        key = (cli.binary, cli.home, cli.config)
        with _status_lock:
            if (_status_cache and _status_cache[0] == key
                    and time.monotonic() < _status_cache[1]):
                return _status_cache[2]
            with tempfile.TemporaryDirectory(prefix="factory-codex-") as cwd:
                reason = cli.login_reason(Path(cwd))
            _status_cache = (key, time.monotonic() + STATUS_CACHE_SECONDS, reason)
        return reason
    except CodexSetupError as error:
        return str(error)
    except OSError:
        return "Не удалось подготовить временную папку для Codex CLI."
