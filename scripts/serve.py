"""Панель управления конвейером: локальный веб-интерфейс.

Запускать из корня репозитория:
  python scripts/serve.py                 # http://127.0.0.1:8765
  python scripts/serve.py --port 9000

Тонкая обёртка над `factory.webapp`: маршрутизация, JSON и отдача файлов.
Логика конвейера находится в `factory.webapp`.

Сервер слушает ТОЛЬКО 127.0.0.1 и не имеет аутентификации: он даёт полный
доступ к проектам и запускает трату денег. В сеть его выставлять нельзя, и
адрес привязки намеренно не сделан настраиваемым — флаг `--host` появился бы в
чьей-нибудь команде раньше, чем к нему появился бы пароль.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import webbrowser
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent

if (__name__ == "__main__" and (ROOT / ".git").exists()
        and not os.environ.get("CF_DESKTOP_UPDATE_PROFILE")):
    from panel_supervisor import CHILD_FLAG, supervise

    if CHILD_FLAG not in sys.argv[1:]:
        sys.exit(supervise(ROOT, sys.argv[1:]))

from factory import autopilot, environment, references, timeline, updates, webapp  # noqa: E402
from factory.env import load_env                              # noqa: E402
from factory.manifest import ManifestConflict, ManifestError  # noqa: E402
from factory.tasks import TaskBusyError, TaskRunner           # noqa: E402
from factory.webapp import WebappError                        # noqa: E402

HOST = "127.0.0.1"
PROJECTS_ROOT = Path("projects")
ENV_ROOT = ROOT
WEB_DIR = ROOT / "web"
POST_MAX_BYTES = 1024 * 1024
IMPORT_MAX_BYTES = 64 * 1024 * 1024
_UPDATE_POSTS = {"/api/updates/defer", "/api/updates/install"}
_NO_UPDATES = updates.UpdateController(None)

# URL указывает на конкретный ресурс панели. Каталоги и другие файлы web
# (например, исходные лицензии) сервер не публикует.
PANEL_ASSETS = {
    "/": "index.html",
    "/index.html": "index.html",
    "/theme.js": "theme.js",
    "/app.css": "app.css",
    "/app.js": "app.js",
    "/production.css": "production.css",
    "/production.js": "production.js",
    "/timeline.css": "timeline.css",
    "/timeline.js": "timeline.js",
    "/workflow.js": "workflow.js",
    "/references.css": "references.css",
    "/references.js": "references.js",
    "/projects.css": "projects.css",
    "/updates.css": "updates.css",
    "/updates.js": "updates.js",
    "/icons.js": "icons.js",
    "/favicon.svg": "favicon.svg",
    "/favicon.ico": "favicon.svg",
    "/cover-wide.svg": "cover-wide.svg",
    "/cover-short.svg": "cover-short.svg",
    "/astryx/theme.css": "vendor/astryx/theme.css",
    "/astryx/fonts.css": "vendor/astryx/fonts.css",
}
PANEL_ASSETS.update({
    f"/astryx/fonts/{family}-{subset}-{weight}-normal.woff2":
        f"vendor/astryx/fonts/{family}-{subset}-{weight}-normal.woff2"
    for family, subsets in (("figtree", ("latin", "latin-ext")),
                            ("onest", ("cyrillic", "cyrillic-ext")))
    for subset in subsets
    for weight in (400, 500, 600, 700)
})
PANEL_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".woff2": "font/woff2",
}

# Один реестр задач на сервер: задача принадлежит ему, а не вкладке браузера.
RUNNER = TaskRunner()
_MANUAL_REQUEST = threading.Lock()
_PROJECT_WRITES = {
    "/api/approve", "/api/review", "/api/review-all", "/api/models", "/api/mixer",
    "/api/settings", "/api/project-edit", "/api/delete", "/api/run", "/api/text", "/api/autopilot",
    "/api/references", "/api/references/upload", "/api/timeline", "/api/timeline/upload",
}
_PRODUCTION_RECOVERY = {"cancel", "reconcile", "repeat-copy", "cancel-attempt"}

# Автономный режим ведёт СЕРВЕР: закончилась задача — водитель решает, что
# дальше, одобряет чекпоинты за человека и запускает следующий шаг. В браузере
# этой логики нет: закрытая вкладка не должна останавливать прогон.
RUNNER.on_finished = lambda task: autopilot.step(
    RUNNER, PROJECTS_ROOT, task, repo_root=ROOT)


def _ensure_update_idle() -> None:
    from factory.project_edit import _generation_is_active
    from factory.safety import is_safe_name

    if RUNNER.is_running():
        raise updates.UpdateBlocked(updates.BUSY_MESSAGE)
    root = PROJECTS_ROOT.resolve()
    if root.is_dir() and any(
            is_safe_name(path.name) and path.is_dir() and path.resolve().parent == root
            and (path / "project.json").is_file() and _generation_is_active(path)
            for path in root.iterdir()):
        raise updates.UpdateBlocked("Дождитесь завершения активной генерации в проектах.")


def configure_updates(server, *, root=ROOT, restart_git=False, backend: updates.Backend | None = None) -> None:
    if backend is None:
        backend = updates.backend_for(root, restart_git=restart_git, ensure_idle=_ensure_update_idle)
    server.updates = updates.UpdateController(
        backend,
        busy=lambda: RUNNER.is_running(),
        ensure_idle=_ensure_update_idle,
        request_shutdown=server.shutdown,
    )


def finish_update(server) -> str | None:
    return server.updates.finish()


class Handler(BaseHTTPRequestHandler):
    server_version = "content-factory-panel"

    # --- ответы ---
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # Панель отдаёт файлы проекта и собственный HTML. Ни то, ни другое не
        # должно исполняться как чужой скрипт и вставляться в чужую страницу.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; media-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        if (ctype.partition(";")[0] in {"text/html", "text/javascript", "text/css"}
                or self.path.startswith("/api/updates")):
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, code: int, message: str) -> None:
        from factory.production import _redact

        self._json({"error": _redact(message)}, code)

    def _updates(self) -> updates.UpdateController:
        return getattr(getattr(self, "server", None), "updates", _NO_UPDATES)

    def _update_origin(self, *, post: bool) -> None:
        port = self.server.server_port
        suffix = "" if port == 80 else f":{port}"
        allowed = {HOST + suffix, "localhost" + suffix}
        if port == 80:
            allowed.update({f"{HOST}:80", "localhost:80"})
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        host = hosts[0].lower() if len(hosts) == 1 else ""
        if host not in allowed or ((post or origins) and origins != [f"http://{host}"]):
            raise updates.UpdateRequestError(400, "Действие доступно из открытой локальной панели.")

    def _update_get(self, query: str) -> None:
        controller = self._updates()
        try:
            self._update_origin(post=False)
            if query not in {"", "refresh=1"}:
                raise updates.UpdateRequestError(400, "Некорректный запрос проверки обновлений.")
            return self._json(controller.status(refresh=query == "refresh=1"))
        except updates.UpdateRequestError as error:
            return self._json(controller.response_error(str(error)), error.code)

    def _update_post(self, path: str, query: str) -> None:
        controller = self._updates()
        try:
            self._update_origin(post=True)
            if (query or self.headers.get_all("Transfer-Encoding")
                    or len(self.headers.get_all("Content-Type", [])) != 1
                    or self.headers.get_content_type() != "application/json"):
                raise updates.UpdateRequestError(400, "Ожидается запрос с телом application/json.")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,3}", lengths[0]) is None:
                raise updates.UpdateRequestError(400, "Некорректная длина запроса.")
            size = int(lengths[0])
            # Поля тела короткие. Ограничение ожидания защищает поток HTTP,
            # если соединение оборвалось до получения всего тела.
            self.connection.settimeout(5)
            body = self.rfile.read(size)
            fields = json.loads(body.decode("utf-8"), object_pairs_hook=tuple)
            if (len(body) != size or not isinstance(fields, tuple) or len(fields) != 1
                    or fields[0][0] != "version" or not updates.valid_version(fields[0][1])):
                raise updates.UpdateRequestError(400, "Укажите полный идентификатор версии обновления.")
            version = fields[0][1]
            if path == "/api/updates/defer":
                return self._json(controller.defer(version))
            result, accept = controller.begin_install(version)
            try:
                return self._json(result)
            finally:
                accept()
        except updates.UpdateRequestError as error:
            return self._json(controller.response_error(str(error)), error.code)
        except (ValueError, TimeoutError, RecursionError):
            return self._json(controller.response_error("Некорректное тело запроса."), 400)

    # --- маршруты ---
    def do_GET(self) -> None:                       # noqa: N802 (имя из stdlib)
        url = urlparse(self.path)
        path = unquote(url.path)
        # GET проекта тоже может восстановить прерванную транзакцию манифеста.
        guarded = path.startswith("/api/") and path not in {"/api/updates", "/api/task"}
        try:
            with self._updates().operation() if guarded else nullcontext():
                return self._get(path, url.query)
        except updates.UpdateRequestError as error:
            return self._error(error.code, str(error))

    def _get(self, path: str, raw_query: str) -> None:
        try:
            asset = PANEL_ASSETS.get(path)
            if asset:
                file = WEB_DIR / asset
                return self._file(file, PANEL_MIME_TYPES[file.suffix])
            if path == "/api/updates":
                return self._update_get(raw_query)
            if path == "/api/projects":
                return self._json(webapp.project_index(PROJECTS_ROOT))
            if path.startswith("/api/project/"):
                name = path[len("/api/project/"):]
                return self._json(
                    webapp.project_overview(self._project_dir(name)))
            if path == "/api/task":
                return self._json({"task": RUNNER.current()})
            if path.startswith("/api/production/"):
                query = {key: values[0] for key, values in parse_qs(raw_query).items()}
                action = path.removeprefix("/api/production/")
                if action in ("plan", "catalog", "run"):
                    project = self._project_dir(query.get("project", ""))
                    if action == "plan":
                        return self._json(webapp.production_plan_view(project, query.get("episode", "")))
                    if action == "catalog":
                        return self._json(webapp.production_catalog(project))
                    from factory.production import get_run
                    return self._json({"run": get_run(project, query["run_id"]) if query.get("run_id") else
                                       webapp.latest_production_run(project)})
                return self._production_extension(action, query)
            if path == "/api/keys":
                return self._json({"keys": webapp.keys_state(ENV_ROOT)})
            if path == "/api/text":
                q = parse_qs(raw_query)
                name = (q.get("project") or [""])[0]
                project = self._project_dir(name)
                options = webapp.text_engines()
                return self._json({
                    "stages": webapp.text_stages(project, fact_check=options.get("fact_check")),
                    **options})
            if path == "/api/references":
                query = self._reference_query(raw_query, {"project"})
                project = self._project_dir(query.get("project", ""))
                return self._json({"references": references.list_references(project)})
            if path in {"/api/timeline", "/api/timeline/models", "/api/timeline/sources", "/api/timeline/media"}:
                keys = {"project", "episode", "kind", "id"} if path.endswith("/media") else {"project", "episode"}
                options = self._reference_query(raw_query, keys)
                editor = self._timeline(options)
                if path.endswith("/media"):
                    return self._timeline_file(*editor.media(options.get("kind"), options.get("id")))
                if path.endswith("/models"):
                    return self._json(timeline.local_models())
                if path.endswith("/sources"):
                    return self._json({"sources": editor.sources()})
                return self._json(editor.view())
            if path == "/api/models":
                q = parse_qs(raw_query)
                name = (q.get("project") or [""])[0]
                project_dir = self._project_dir(name)
                return self._json({"roles": webapp.model_roles(project_dir),
                                   "text": webapp.text_choice(project_dir)})
            if path == "/api/environment":
                return self._json({"tools": webapp.environment_state()})
            if path == "/api/mixer":
                q = parse_qs(raw_query)
                name = (q.get("project") or [""])[0]
                return self._json(webapp.mixer(self._project_dir(name)))
            if path == "/api/new":
                return self._json(webapp.new_project_options())
            if path == "/api/project-status":
                name = (parse_qs(raw_query).get("project") or [""])[0]
                return self._json(webapp.project_mutation_status(RUNNER, self._project_dir(name)))
            if path in ("/api/project-edit", "/api/delete"):
                name = (parse_qs(raw_query).get("project") or [""])[0]
                result = (webapp.project_edit_form(PROJECTS_ROOT, name) if path == "/api/project-edit"
                          else webapp.project_deletion_info(PROJECTS_ROOT, name, runner=RUNNER))
                return self._json(result)
            if path == "/api/voices":
                q = parse_qs(raw_query)
                return self._json(webapp.voice_catalog(
                    (q.get("language") or ["ru"])[0]))
            if path.startswith("/voice-sample/"):
                # <модель>/<язык>/<пресет>.mp3 — три имени из URL, каждое
                # проверяется как имя файла (webapp.voice_sample_file).
                parts = path[len("/voice-sample/"):].split("/")
                if len(parts) != 3:
                    return self._error(404, f"нет маршрута {path}")
                model, language, name = parts
                return self._file(webapp.voice_sample_file(
                    model, language, name.removesuffix(".mp3")))
            if path == "/api/balances":
                return self._json({"balances": webapp.balances()})
            if path == "/api/estimate":
                q = parse_qs(raw_query)
                name = (q.get("project") or [""])[0]
                episode = (q.get("episode") or [""])[0]
                # Запрос без серии собирает смету по всему проекту.
                if not episode:
                    return self._json(webapp.project_estimate(
                        self._project_dir(name)))
                return self._json(webapp.episode_estimate(
                    self._project_dir(name), episode))
            if path.startswith("/media/"):
                rest = path[len("/media/"):]
                name, _, rel = rest.partition("/")
                project = self._project_dir(name)
                if timeline.private_media(project, rel):
                    return self._error(404, "Медиафайл дорожки недоступен.")
                return self._file(webapp.media_path(project, rel))
        except WebappError as e:
            return self._error(400, str(e))
        except (ManifestConflict, references.ReferenceConflict) as e:
            return self._error(409, str(e))
        except (ManifestError, ValueError) as e:
            return self._error(400, str(e))
        except OSError as e:
            return self._error(404, str(e))
        self._error(404, f"нет маршрута {path}")

    def do_POST(self) -> None:                      # noqa: N802
        url = urlparse(self.path)
        if url.path in _UPDATE_POSTS:
            return self._update_post(url.path, url.query)
        origin = self.headers.get("Origin")
        if origin is not None:
            try:
                source = urlparse(origin)
            except ValueError:
                return self._error(403, "Некорректный источник запроса")
            if source.scheme not in {"http", "https"} or source.netloc.casefold() != self.headers.get("Host", "").casefold():
                return self._error(403, "Запрос должен исходить из открытой локальной панели")
        reference_upload = url.path == "/api/references/upload"
        timeline_upload = url.path == "/api/timeline/upload"
        upload = reference_upload or timeline_upload
        content_type = "application/octet-stream" if upload else "application/json"
        if self.headers.get_content_type() != content_type:
            return self._error(415, f"Для этого действия нужен Content-Type: {content_type}")
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) > 1 or self.headers.get("Transfer-Encoding") is not None
                or upload and not lengths):
            return self._error(400, "Некорректная длина запроса")
        declared = lengths[0] if lengths else "0"
        if not declared.isascii() or not declared.isdecimal():
            return self._error(400, "Некорректная длина запроса")
        try:
            length = int(declared)
        except ValueError:
            return self._error(400, "Некорректная длина запроса")
        if reference_upload:
            limit = references.MAX_FILE_BYTES
        elif timeline_upload:
            limit = timeline.MAX_FILE_BYTES
        else:
            limit = IMPORT_MAX_BYTES if url.path == "/api/production/import" else POST_MAX_BYTES
        if length > limit:
            return self._error(413, "Тело запроса превышает допустимый размер")
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            return self._error(400, "Тело запроса неполное")
        try:
            with self._updates().operation():
                if reference_upload:
                    return self._upload_reference(url.query, raw)
                if timeline_upload:
                    return self._upload_timeline(url.query, raw)
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    return self._error(400, "тело запроса не разбирается как JSON")
                if not isinstance(payload, dict):
                    return self._error(400, "тело запроса должно быть объектом JSON")
                with self._manual_request(url.path, payload):
                    return self._post_json(url.path, payload)
        except WebappError as e:
            return self._error(400, str(e))
        except updates.UpdateRequestError as error:
            return self._error(error.code, str(error))
        except (ManifestConflict, references.ReferenceConflict, TaskBusyError) as e:
            return self._error(409, str(e))
        except (ManifestError, ValueError) as e:
            return self._error(400, str(e))

    @contextmanager
    def _manual_request(self, path: str, values: dict):
        prefix = "/api/production/"
        production_action = unquote(path.removeprefix(prefix)) if path.startswith(prefix) else None
        global_request = path in {"/api/new", "/api/voices"}
        production_write = production_action is not None and production_action not in _PRODUCTION_RECOVERY
        if not (global_request or production_write or path in _PROJECT_WRITES):
            yield
            return
        if not _MANUAL_REQUEST.acquire(blocking=path == "/api/delete"):
            raise TaskBusyError("Панель уже выполняет другое действие. Повторите попытку.")
        try:
            if path not in {"/api/new", "/api/delete"}:
                project = None if global_request else self._project_dir(values.get("project", ""))
                reference_change = path in {"/api/references", "/api/references/upload"}
                launches = (path in {"/api/run", "/api/text", "/api/autopilot", "/api/voices"}
                            or production_action in {"run", "audio-preview", "worker"}
                            or (path == "/api/references" and values.get("action") == "analyze")
                            or (path == "/api/timeline" and values.get("action") in ("build", "generate")))
                webapp.check_manual_action(RUNNER, project, launches=launches, reference_change=reference_change)
            # Замок принадлежит HTTP-запросам. TaskRunner и драйвер прогона
            # используют свои блокировки и могут завершиться во время запроса.
            yield
        finally:
            _MANUAL_REQUEST.release()

    def _post_json(self, path: str, payload: dict) -> None:
        if path.startswith("/api/production/"):
            action = unquote(path.removeprefix("/api/production/"))
            if action == "run":
                project = self._project_dir(payload.get("project", ""))
                return self._json(webapp.start_production(RUNNER, project, payload))
            if action == "cancel":
                project = self._project_dir(payload.get("project", ""))
                return self._json(webapp.cancel_production(RUNNER, project, payload.get("run_id", "")))
            if action == "audio-preview":
                project = self._project_dir(payload.get("project", ""))
                return self._json(webapp.start_audio_preview(
                    RUNNER, project, payload.get("episode", ""), payload.get("format")))
            return self._production_extension(action, payload, post=True)
        if path == "/api/review":
            item = webapp.review_action(
                self._project_dir(payload.get("project", "")),
                payload.get("item", ""), payload.get("action", ""),
                payload.get("reason"))
            return self._json({"item": item})
        if path == "/api/review-all":
            # Массовая приёмка серии: семьдесят кадров по одному — это не
            # решение, а работа кликами.
            return self._json(webapp.review_all(
                self._project_dir(payload.get("project", "")),
                payload.get("episode", ""), payload.get("action", ""),
                payload.get("reason")))
        if path == "/api/approve":
            # `auto` ставит автономный режим панели: по файлу должно быть
            # видно, что чекпоинт не смотрел человек (спека §7).
            return self._json(webapp.approve_artifact(
                self._project_dir(payload.get("project", "")),
                payload.get("path", ""),
                auto=bool(payload.get("auto"))))
        if path == "/api/run":
            try:
                task = webapp.run_stage(
                    RUNNER, PROJECTS_ROOT, payload.get("project", ""),
                    payload.get("episode", ""), payload.get("stage", ""))
            except WebappError as e:
                # Занятый реестр — не ошибка запроса: человек не сделал
                # ничего плохого, просто ещё идёт оплаченная съёмка.
                if RUNNER.is_running():
                    return self._error(409, str(e))
                raise
            return self._json({"task": task})
        if path == "/api/autopilot":
            # Начать автономный прогон: дальше сервер ведёт его сам, и
            # закрытая вкладка этому не мешает.
            try:
                name = payload.get("project", "")
                self._project_dir(name)
                return self._json(autopilot.kick(
                    RUNNER, PROJECTS_ROOT, name, repo_root=ROOT, confirmation=payload.get("confirmation", payload)))
            except WebappError as e:
                if RUNNER.is_running():
                    return self._error(409, str(e))
                raise
        if path == "/api/cancel":
            if "task_id" in payload:
                task_id = payload["task_id"]
                if not isinstance(task_id, str) or not task_id or len(task_id) > 128:
                    raise WebappError("Укажите идентификатор задачи")
                return self._json({"cancelled": RUNNER.cancel(task_id=task_id),
                                   "task": RUNNER.current()})
            current = RUNNER.current()
            if current and current.get("status") == "running" and current.get("run_id"):
                return self._json(webapp.cancel_production(
                    RUNNER, self._project_dir(current["project"]), current["run_id"]))
            return self._json({"cancelled": RUNNER.cancel(),
                               "task": RUNNER.current()})
        if path == "/api/text":
            # Текстовая стадия — та же долгая задача, что и съёмка: модель
            # думает минутами, и вкладка не должна её держать.
            try:
                task = webapp.run_text_task(
                    RUNNER, PROJECTS_ROOT, payload.get("project", ""),
                    payload.get("stage", ""),
                    request=payload.get("request", ""),
                    episode=payload.get("episode"),
                    model=payload.get("model"), engine=payload.get("engine"),
                    effort=payload.get("effort"),
                    codex_override=payload.get("codex_override", False),
                    repo_root=ROOT)
            except WebappError as e:
                if RUNNER.is_running():
                    return self._error(409, str(e))
                raise
            return self._json({"task": task})
        if path == "/api/references":
            return self._json(webapp.reference_action(
                RUNNER, self._project_dir(payload.get("project", "")), payload))
        if path == "/api/timeline":
            return self._timeline_action(payload)
        if path == "/api/new":
            return self._json(webapp.create_project(PROJECTS_ROOT, payload))
        if path == "/api/project-edit":
            return self._json(webapp.edit_project(
                PROJECTS_ROOT, payload.get("project", ""), payload.get("fields"),
                payload.get("revision", ""), confirm_archive=payload.get("confirm_archive"), runner=RUNNER))
        if path == "/api/delete":
            return self._json(webapp.delete_project(
                PROJECTS_ROOT, payload.get("project", ""),
                confirm=payload.get("confirm", ""), revision=payload.get("revision"), runner=RUNNER))
        if path == "/api/voices":
            try:
                task = webapp.run_voice_samples(
                    RUNNER, payload.get("language") or "ru",
                    payload.get("model") or webapp.VOICE_MODEL,
                    voices_wanted=payload.get("voices") or None)
            except WebappError as e:
                if RUNNER.is_running():
                    return self._error(409, str(e))
                raise
            return self._json({"task": task})
        if path == "/api/models":
            return self._json(webapp.set_project_models(
                self._project_dir(payload.get("project", "")),
                payload.get("models", {})))
        if path == "/api/mixer":
            return self._json(webapp.set_mixer(
                self._project_dir(payload.get("project", "")),
                {k: v for k, v in payload.items()
                 if k in ("volumes", "muted", "speakers", "duck",
                          "target_lufs")}))
        if path == "/api/settings":
            return self._json(webapp.set_project_settings(
                self._project_dir(payload.get("project", "")),
                # Что настраивается, знает webapp: второй список полей
                # в сервере уже однажды съел новую настройку молча —
                # панель показывала «Сохранено», а в бриф не попадало
                # ничего (найдено живой проверкой 2026-09-09).
                {k: v for k, v in payload.items() if k != "project"}))
        if path == "/api/keys":
            return self._json({"key": webapp.set_key(
                ENV_ROOT, payload.get("provider", ""), payload.get("value", ""))})
        return self._error(404, f"нет маршрута {path}")

    @staticmethod
    def _reference_query(query: str, keys: set[str]) -> dict[str, str]:
        values = parse_qs(query, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=len(keys))
        if any(key not in keys or len(items) != 1 for key, items in values.items()):
            raise WebappError("Некорректные параметры запроса референсов")
        return {key: items[0] for key, items in values.items()}

    def _upload_reference(self, query: str, data: bytes) -> None:
        try:
            options = self._reference_query(query, {"project", "name", "id", "revision"})
            raw_revision = options.get("revision")
            revision = None
            if raw_revision is not None:
                if not raw_revision.isascii() or not raw_revision.isdecimal():
                    raise WebappError("Укажите версию референса")
                revision = int(raw_revision)
            with self._manual_request("/api/references/upload", options):
                project = self._project_dir(options.get("project", ""))
                record = references.add_file(project, options.get("name", ""), data,
                                             ref_id=options.get("id"), revision=revision)
            return self._json({"reference": record})
        except (references.ReferenceConflict, ManifestConflict, TaskBusyError) as error:
            return self._error(409, str(error))
        except ValueError as error:
            return self._error(400, str(error))

    def _timeline(self, values: dict) -> timeline.Timeline:
        return timeline.Timeline(self._project_dir(values.get("project", "")), values.get("episode"))

    def _upload_timeline(self, query: str, data: bytes) -> None:
        try:
            options = self._reference_query(query, {"project", "episode", "name", "revision", "clip_id"})
            revision = options.get("revision", "")
            if not revision.isascii() or not revision.isdecimal():
                raise timeline.TimelineError("Укажите версию дорожки.")
            with self._manual_request("/api/timeline/upload", options):
                result = self._timeline(options).upload(options.get("name"), data, int(revision),
                                                        clip_id=options.get("clip_id"))
            return self._json(result)
        except (ManifestConflict, TaskBusyError) as error:
            return self._error(409, str(error))
        except (ValueError, OSError) as error:
            return self._error(400, str(error))

    def _timeline_action(self, payload: dict) -> None:
        action = payload.get("action")
        try:
            editor = self._timeline(payload)
            if action in ("add", "edit", "move", "remove"):
                return self._json(editor.edit_clips(payload))
            if action == "source":
                return self._json(editor.use_source(payload))
            if action in ("build", "generate"):
                return self._json(timeline.start_task(RUNNER, editor, payload))
            return self._error(400, "Неизвестное действие дорожки.")
        except OSError:
            return self._error(400, "Не удалось прочитать или сохранить материалы дорожки.")

    def _timeline_file(self, path: Path, ctype: str) -> None:
        with path.open("rb") as file:
            size = path.stat().st_size
            start, end = 0, size - 1
            ranges = self.headers.get_all("Range", []) if ctype == "video/mp4" else []
            if ranges:
                match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", ranges[0], re.ASCII) if len(ranges) == 1 else None
                if match and match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                elif match and match[2] and int(match[2]) > 0:
                    start = max(0, size - int(match[2]))
                else:
                    start = size
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(206 if ranges else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            if ctype == "video/mp4":
                self.send_header("Accept-Ranges", "bytes")
            if ranges:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            file.seek(start)
            remaining = end - start + 1
            try:
                while remaining and (chunk := file.read(min(remaining, 256 * 1024))):
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # Плеер может закрыть диапазон и сразу запросить другой.

    def _production_extension(self, action: str, values: dict, *, post: bool = False) -> None:
        from factory.safety import is_safe_name

        if not is_safe_name(action):
            return self._error(404, "Нет такого действия производства")
        try:
            from factory import production_web
        except ImportError:
            return self._error(404, "Нет такого действия производства")
        handler = production_web.post if post else production_web.get
        try:
            return self._json(handler(PROJECTS_ROOT, action, values))
        except (ManifestError, ValueError, OSError) as exc:
            from factory.production import _safe
            return self._error(409 if isinstance(exc, ManifestConflict) else 400, _safe(exc))

    # --- вспомогательное ---
    def _project_dir(self, name: str) -> Path:
        """Каталог проекта по имени из запроса.

        Имя приходит из URL, поэтому проверяется как имя файла: без этого
        `/api/project/../../` читал бы что угодно (тот же класс ошибки, что
        закрыт в audio.json и shots.json ревью безопасности 2026-09-05).
        """
        from factory.safety import inside, is_safe_name
        if not isinstance(name, str) or not is_safe_name(name):
            raise WebappError(f"негодное имя проекта: {name!r}")
        directory = PROJECTS_ROOT / name
        if not inside(PROJECTS_ROOT, directory / "project.json") or not (directory / "project.json").is_file():
            raise WebappError(f"нет проекта {name!r}")
        return directory

    def _file(self, path: Path, ctype: str | None = None) -> None:
        data = Path(path).read_bytes()
        if ctype is None:
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("+xml"):
                ctype += "; charset=utf-8"
        self._send(200, data, ctype)

    def log_message(self, fmt, *args):
        """Тише stdlib: одна строка на запрос вместо шапки с датой."""
        path = self.path.partition("?")[0] if self.path.startswith(("/api/references", "/api/timeline")) else self.path
        sys.stderr.write(f"  {self.command} {path}\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true",
                    help="не открывать браузер автоматически")
    ap.add_argument("--panel-server-process", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--panel-port-file", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    # Ключи из .env рядом с корнем: на чужой машине это единственный способ
    # задать их, не воюя с системными переменными окружения.
    load_env(ENV_ROOT)

    if not WEB_DIR.exists():
        print(f"нет каталога {WEB_DIR} — панель не собрана")
        return 1

    # Чего не хватает на машине — сразу, в окне лаунчера. Панель показывает то
    # же самое баннером, но человек, запустивший её двойным кликом, смотрит
    # именно сюда, и узнать про отсутствующий ffmpeg лучше до съёмки, а не
    # трейсбеком после неё. Это не отказ: ревью кадров работает и без ffmpeg.
    blockers = environment.problems(ROOT)
    if blockers:
        print("Не всё установлено — часть конвейера работать не будет:")
        for line in blockers:
            print(f"  - {line}")
        print()

    server = ThreadingHTTPServer((HOST, args.port), Handler)
    configure_updates(server, restart_git=args.panel_server_process)
    if args.panel_port_file:
        args.panel_port_file.write_text(str(server.server_port), encoding="ascii")
    url = f"http://{HOST}:{server.server_port}/"
    print(f"Панель: {url}   (Ctrl+C — остановить)", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()
    if server.updates.restarting():
        from panel_supervisor import RESTART_EXIT_CODE

        finish_update(server)
        return RESTART_EXIT_CODE
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
