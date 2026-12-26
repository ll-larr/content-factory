"""Чего не хватает на этой машине, чтобы конвейер работал.

Продукт отдают человеку, у которого не стоит ни ffmpeg, ни node. Без этой
проверки он узнаёт о них так: нажал «Монтаж» — получил трейсбек
`FileNotFoundError: 'ffmpeg'` посреди журнала стадии, уже после оплаченной
съёмки. Отказ обязан приходить раньше и словами.

Единственное место, где записано, что нужно и зачем: список читают и панель, и
`render.py`, и оба лаунчера через сервер. Копия этого списка в трёх местах
разошлась бы в тот же день, когда появилась четвёртая зависимость.

Проверка НЕ падает и ничего не чинит: она отвечает на вопрос «что сломается» и
говорит, чем это ставится. Решение ставить — за человеком.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

# Сколько ждём ответа `--version`. Секунда — это уже застрявший процесс, а не
# медленная машина: нам нужен факт наличия, а не сама версия.
VERSION_TIMEOUT = 5

REQUIREMENTS: tuple[dict, ...] = (
    {
        "id": "ffmpeg",
        "label": "ffmpeg",
        "why": "мастеринг громкости, нормализация кадров в PNG, обработка голоса",
        "breaks": "монтаж эпизода и часть стадий звука",
        "install": {"windows": "winget install Gyan.FFmpeg",
                    "macos": "brew install ffmpeg",
                    "linux": "apt install ffmpeg"},
    },
    {
        "id": "node",
        "label": "Node.js",
        "why": "монтаж живёт в Remotion, а он выполняется в Node",
        "breaks": "монтаж эпизода",
        "install": {"windows": "winget install OpenJS.NodeJS.LTS",
                    "macos": "brew install node",
                    "linux": "apt install nodejs npm"},
    },
    {
        "id": "npx",
        "label": "npx",
        "why": "им запускается Remotion из montage/",
        "breaks": "монтаж эпизода",
        "install": {"windows": "ставится вместе с Node.js",
                    "macos": "ставится вместе с Node.js",
                    "linux": "ставится вместе с Node.js"},
    },
)

# Зависимости монтажа ставятся отдельной командой, и забыть её — обычное дело:
# node стоит, а `npx remotion` всё равно падает.
MONTAGE_MODULES = "montage/node_modules"
MONTAGE_INSTALL = "npm install --prefix montage"
DESKTOP_FLAG = "CONTENT_FACTORY_DESKTOP"
DESKTOP_BROWSER = "CONTENT_FACTORY_REMOTION_BROWSER"
DESKTOP_NODE = Path("runtime/node/node.exe")
MACOS_NODE = Path("runtime/node/bin/node")
MACOS_PROFILE = "CONTENT_FACTORY_MACOS_PROFILE"
REMOTION_CLI = Path("node_modules/@remotion/cli/remotion-cli.js")


def macos_profile() -> Path | None:
    value = os.environ.get(MACOS_PROFILE)
    return Path(value) if value and sys.platform == "darwin" else None


def macos_browser() -> Path | None:
    configured = os.environ.get(DESKTOP_BROWSER)
    if configured:
        candidates = (Path(configured).expanduser(),)
    else:
        candidates = tuple(applications / "Google Chrome.app/Contents/MacOS/Google Chrome"
                           for applications in (Path("/Applications"), Path.home() / "Applications"))
    return next((path for path in candidates
                 if path.is_absolute() and path.is_file() and os.access(path, os.X_OK)), None)


def desktop_tool_env(root: Path, cache: Path) -> dict[str, str]:
    """Окружение встроенных Node.js и браузера, с отдельным профилем приложения."""
    profile, temporary = cache / "profile", cache / "tmp"
    env = {name: os.environ[name] for name in ("SystemRoot", "windir", "COMSPEC", "PATHEXT",
                                             "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
           if name in os.environ}
    system_root = Path(env.get("SystemRoot", r"C:\Windows"))
    env.update(APPDATA=str(profile), LOCALAPPDATA=str(profile), USERPROFILE=str(profile),
               TEMP=str(temporary), TMP=str(temporary),
               PATH=os.pathsep.join((str(root / DESKTOP_NODE.parent), str(system_root / "System32"))))
    return env


def _version(tool: str) -> str:
    """Первая строка `<tool> --version`; пусто, если спросить не вышло.

    Версия — справка человеку, а не условие работы, поэтому любая осечка здесь
    оборачивается пустой строкой, а не отказом: инструмент найден, и этого для
    вердикта достаточно.
    """
    try:
        done = subprocess.run([tool, "--version"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=VERSION_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = (done.stdout or done.stderr or "").strip().splitlines()
    return out[0][:80] if out else ""


def check(repo_root: Path | str = Path(".")) -> list[dict]:
    """Состояние каждой зависимости: найдена ли, где, зачем нужна."""
    root = Path(repo_root)
    macos = macos_profile() is not None
    desktop = macos or os.environ.get(DESKTOP_FLAG) == "1"
    rows = []
    for spec in REQUIREMENTS:
        if desktop and spec["id"] == "npx":
            continue  # Настольный запуск вызывает Remotion напрямую через Node.
        if desktop and spec["id"] == "node":
            executable = (root / (MACOS_NODE if macos else DESKTOP_NODE)).absolute()
            path = str(executable) if executable.is_file() else None
        else:
            path = shutil.which(spec["id"])
        rows.append({**spec, "found": path is not None, "path": path or "",
                     "version": _version(path) if path else ""})

    if macos:
        ffprobe = shutil.which("ffprobe")
        browser = macos_browser()
        rows.extend((
            {"id": "ffprobe", "label": "ffprobe", "why": "проверка формата медиа",
             "breaks": "импорт и монтаж медиа", "install": {"macos": "brew install ffmpeg"},
             "found": ffprobe is not None, "path": ffprobe or "",
             "version": _version(ffprobe) if ffprobe else ""},
            {"id": "chrome", "label": "Google Chrome", "why": "Remotion рендерит кадры в Chrome",
             "breaks": "монтаж эпизода", "install": {"macos": "установите Google Chrome в папку «Программы»"},
             "found": browser is not None, "path": str(browser) if browser else "", "version": ""},
        ))

    modules = root / MONTAGE_MODULES
    installed = (root / "montage" / REMOTION_CLI).is_file() if desktop else modules.is_dir()
    rows.append({
        "id": "montage_modules",
        "label": "зависимости монтажа",
        "why": "Remotion и его пакеты ставятся отдельной командой",
        "breaks": "монтаж эпизода",
        "install": {os_name: MONTAGE_INSTALL
                    for os_name in ("windows", "macos", "linux")},
        "found": installed,
        "path": str(modules) if installed else "",
        "version": "",
    })
    return rows


def missing(repo_root: Path | str = Path(".")) -> list[dict]:
    return [row for row in check(repo_root) if not row["found"]]


def problems(repo_root: Path | str = Path("."), *,
             os_name: str | None = None) -> list[str]:
    """По строке на каждое отсутствующее: что сломается и чем ставится."""
    if os_name is None:
        os_name = {"win32": "windows", "darwin": "macos"}.get(
            sys.platform, "linux")
    return [f"{row['label']} не найден — не будет работать {row['breaks']}. "
            f"Поставить: {row['install'].get(os_name, '')}".strip()
            for row in missing(repo_root)]
