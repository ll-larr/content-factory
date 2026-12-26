"""Состояние обновления панели. Проверка сети и установка идут в фоне."""

from __future__ import annotations

import os
import re
import stat
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from factory.providers.local_state import StateError, read_record, write_record


_VERSION = re.compile(r"[0-9a-f]{40}", re.ASCII)
_AUTOMATIC_INTERVAL = 300
_MANUAL_INTERVAL = 20
_UPDATE_PHASES = {"installing", "restarting"}
_STATE_NAME = ".content-factory-updates.json"
BUSY_MESSAGE = "Дождитесь завершения задач и обработки запросов панели."
INSTALLING_MESSAGE = "Панель устанавливает обновление. Дождитесь перезапуска."


def valid_version(value: object) -> bool:
    return isinstance(value, str) and _VERSION.fullmatch(value) is not None


class UpdateBlocked(RuntimeError):
    """Установка ожидает, пока пользователь или другая задача освободит копию."""


class LocalVersionAhead(UpdateBlocked):
    """Запущенная версия уже содержит опубликованный коммит GitHub."""


class UpdateRequestError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Backend(Protocol):
    mode: str

    def current_version(self) -> str | None: ...
    def check(self) -> tuple[str | None, str]: ...
    def writable_reason(self, latest: str | None = None) -> str | None: ...
    def install(self, version: str) -> Callable[[], str | None]: ...
    def state_directory(self) -> Path | None: ...


def backend_for(root: Path, *, restart_git: bool, ensure_idle) -> Backend | None:
    if (os.environ.get("CONTENT_FACTORY_DESKTOP") == "1"
            or os.environ.get("CF_DESKTOP_UPDATE_PROFILE")
            or (root / "desktop-build-sha.txt").exists()):
        from factory.desktop_updates import DesktopUpdateBackend

        return DesktopUpdateBackend(root)
    if (root / ".git").exists():
        from factory.git_updates import GitUpdateBackend

        return GitUpdateBackend(root, restart=restart_git, ensure_idle=ensure_idle)
    return None


def _safe_state_file(directory: Path) -> Path:
    path = directory / _STATE_NAME
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096
            or getattr(info, "st_reparse_tag", 0) & 0x20000000):
        raise OSError("Небезопасный путь к состоянию обновлений.")
    return path


def _read_deferred(backend: Backend) -> str | None:
    try:
        directory = backend.state_directory()
        if directory is not None:
            record = read_record(_safe_state_file(directory)) or {}
            if valid_version(record.get("deferred")):
                return record["deferred"]
    except (OSError, StateError):
        pass
    return None


class UpdateController:
    def __init__(self, backend: Backend | None, *, busy=lambda: False,
                 ensure_idle=lambda: None, request_shutdown=lambda: None):
        self._backend = backend
        self._busy = busy
        self._ensure_idle = ensure_idle
        self._request_shutdown = request_shutdown
        self._lock = threading.Lock()
        self._active_operations = 0
        self._closing = False
        self._instance = uuid.uuid4().hex
        self._mode = backend.mode if backend else "none"
        self._current = backend.current_version() if backend else None
        self._latest = None
        self._title = ""
        self._deferred = _read_deferred(backend) if backend else None
        self._checked_at = None
        self._checking = False
        self._handoff = None
        self._status = "current" if backend else "unsupported"
        self._message = ("Проверяем обновления панели." if backend
                         else "Автоматическое обновление для этого запуска недоступно.")
        if backend and not valid_version(self._current):
            self._current = None
            self._status = "unsupported"
            self._message = ("Эта сборка Content Factory не поддерживает автоматическое обновление."
                             if self._mode == "desktop" else "Не удалось определить текущую версию Git.")

    def _snapshot(self) -> dict:
        status, message = self._status, self._message
        if status == "available" and (self._active_operations or self._busy()):
            status, message = "blocked", BUSY_MESSAGE
        return {
            "status": status, "message": message, "current": self._current, "latest": self._latest,
            "title": self._title, "deferred": self._latest is not None and self._deferred == self._latest,
            "mode": self._mode, "instance": self._instance,
        }

    def response_error(self, message: str) -> dict:
        with self._lock:
            return {**self._snapshot(), "error": message}

    def status(self, *, refresh: bool = False) -> dict:
        with self._lock:
            interval = _MANUAL_INTERVAL if refresh else _AUTOMATIC_INTERVAL
            due = self._checked_at is None or time.monotonic() - self._checked_at >= interval
            if (due and not self._checking and not self._closing and self._status not in _UPDATE_PHASES
                    and self._status != "unsupported"):
                self._checking = True
                self._checked_at = time.monotonic()
                self._status, self._message = "checking", "Проверяем обновления панели."
                threading.Thread(target=self._check, name="check-panel-update", daemon=True).start()
            return self._snapshot()

    def _check(self) -> None:
        latest, title = self._latest, self._title
        try:
            candidate, commit_title = self._backend.check()
            if candidate is not None and not valid_version(candidate):
                raise RuntimeError("Источник обновлений вернул некорректную версию.")
            latest, title = candidate, commit_title
            reason = self._backend.writable_reason(latest)
            if reason:
                status, message = "blocked", reason
            elif latest is None and self._mode == "desktop":
                status, message = "current", "Готовое обновление пока не опубликовано."
            elif latest == self._current:
                status, message = "current", "Установлена актуальная версия панели."
            else:
                status, message = "available", "Доступно обновление панели."
        except LocalVersionAhead as error:
            status, message, latest, title = "blocked", str(error), None, ""
        except UpdateBlocked as error:
            status, message = "blocked", str(error)
        except RuntimeError as error:
            status, message = "error", str(error)
        except Exception:
            status, message = "error", "Не удалось проверить обновления. Повторите попытку позже."
        with self._lock:
            self._latest, self._title = latest, title
            self._status, self._message = status, message
            self._checking = False

    def _require_target(self, version: str) -> None:
        if self._closing:
            raise UpdateRequestError(409, "Панель завершает работу.")
        if not valid_version(version):
            raise UpdateRequestError(400, "Укажите полный идентификатор версии обновления.")
        if self._status in _UPDATE_PHASES:
            raise UpdateRequestError(409, INSTALLING_MESSAGE)
        if version != self._latest or version == self._current or self._status == "unsupported":
            raise UpdateRequestError(409, "Обновление изменилось. Проверьте доступную версию ещё раз.")

    def defer(self, version: str) -> dict:
        with self._lock:
            self._require_target(version)
            try:
                directory = self._backend.state_directory()
                if directory is None:
                    raise ValueError("Нет каталога для сохранения обновлений.")
                write_record(_safe_state_file(directory), {"deferred": version})
            except (OSError, ValueError) as error:
                raise UpdateRequestError(409, "Не удалось сохранить отложенное обновление.") from error
            self._deferred = version
            return self._snapshot()

    @contextmanager
    def operation(self):
        """Не начинать обработку записывающих запросов во время замены кода."""
        with self._lock:
            if self._closing:
                raise UpdateRequestError(409, "Панель завершает работу.")
            if self._status in _UPDATE_PHASES:
                raise UpdateRequestError(409, INSTALLING_MESSAGE)
            self._active_operations += 1
        try:
            yield
        finally:
            with self._lock:
                self._active_operations -= 1

    def begin_install(self, version: str) -> tuple[dict, Callable[[], None]]:
        with self._lock:
            self._require_target(version)
            if self._checking:
                raise UpdateRequestError(409, "Дождитесь окончания проверки обновлений.")
            if self._status == "blocked" and self._message != BUSY_MESSAGE:
                raise UpdateRequestError(409, self._message)
            if self._active_operations or self._busy():
                raise UpdateRequestError(409, BUSY_MESSAGE)
            self._status, self._message = "installing", INSTALLING_MESSAGE
            accepted = threading.Event()
            threading.Thread(target=self._install, args=(version, accepted),
                             name="install-panel-update", daemon=False).start()
            return self._snapshot(), accepted.set

    def _install(self, version: str, accepted: threading.Event) -> None:
        accepted.wait()  # Сначала HTTP-ответ о приёме команды.
        try:
            self._ensure_idle()
            handoff = self._backend.install(version)
        except UpdateBlocked as error:
            status, message = "blocked", str(error)
        except RuntimeError as error:
            status, message = "error", str(error)
        except Exception:
            status, message = "error", "Не удалось установить обновление панели. Повторите попытку."
        else:
            with self._lock:
                self._handoff = handoff
                self._status, self._message = "restarting", "Обновление готово. Панель перезапускается."
            self._request_shutdown()
            return
        with self._lock:
            self._status, self._message = status, message
            self._checked_at = time.monotonic()

    def restarting(self) -> bool:
        with self._lock:
            return self._status == "restarting"

    def begin_shutdown(self) -> bool:
        """Reserve an idle panel for shutdown outside an update."""
        with self._lock:
            if self._status in _UPDATE_PHASES or self._active_operations or self._busy():
                return False
            self._closing = True
            return True

    def finish(self) -> str | None:
        with self._lock:
            handoff, self._handoff = self._handoff, None
        if handoff is not None:
            return handoff()
