"""Панель управления конвейером: локальный веб-интерфейс.

Запускать из корня репозитория:
  python scripts/serve.py                 # http://127.0.0.1:8765
  python scripts/serve.py --port 9000

Тонкая обёртка над `factory.webapp`: маршрутизация, JSON и отдача файлов.
Вся логика — там, поэтому здесь нечего тестировать отдельно.

Сервер слушает ТОЛЬКО 127.0.0.1 и не имеет аутентификации: он даёт полный
доступ к проектам и запускает трату денег. В сеть его выставлять нельзя, и
адрес привязки намеренно не сделан настраиваемым — флаг `--host` появился бы в
чьей-нибудь команде раньше, чем к нему появился бы пароль.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory import autopilot, environment, webapp                         # noqa: E402
from factory.env import load_env                              # noqa: E402
from factory.manifest import ManifestConflict, ManifestError  # noqa: E402
from factory.tasks import TaskRunner                          # noqa: E402
from factory.webapp import WebappError                        # noqa: E402

HOST = "127.0.0.1"
PROJECTS_ROOT = Path("projects")
ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
POST_MAX_BYTES = 1024 * 1024
IMPORT_MAX_BYTES = 64 * 1024 * 1024

# Один реестр задач на сервер: задача принадлежит ему, а не вкладке браузера.
RUNNER = TaskRunner()

# Автономный режим ведёт СЕРВЕР: закончилась задача — водитель решает, что
# дальше, одобряет чекпоинты за человека и запускает следующий шаг. В браузере
# этой логики нет: закрытая вкладка не должна останавливать прогон.
RUNNER.on_finished = lambda task: autopilot.step(
    RUNNER, PROJECTS_ROOT, task, repo_root=ROOT)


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
                         "default-src 'self'; media-src 'self'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, code: int, message: str) -> None:
        from factory.production import _redact

        self._json({"error": _redact(message)}, code)

    # --- маршруты ---
    def do_GET(self) -> None:                       # noqa: N802 (имя из stdlib)
        url = urlparse(self.path)
        path = unquote(url.path)
        try:
            if path in ("/", "/index.html"):
                return self._file(WEB_DIR / "index.html")
            # Статика панели: строго перечисленные файлы, а не любой путь под
            # WEB_DIR. Список короткий, и перечислить его дешевле, чем городить
            # ещё одну проверку выхода за каталог.
            if path.lstrip("/") in ("app.css", "app.js", "favicon.svg", "production.js", "production.css"):
                return self._file(WEB_DIR / path.lstrip("/"))
            # Браузер просит /favicon.ico сам, без ссылки в разметке, и 404 на
            # него сыпался в консоль при каждой загрузке панели.
            if path == "/favicon.ico":
                return self._file(WEB_DIR / "favicon.svg")
            if path == "/api/projects":
                return self._json({"projects": webapp.list_projects(PROJECTS_ROOT)})
            if path.startswith("/api/project/"):
                name = path[len("/api/project/"):]
                return self._json(
                    webapp.project_overview(self._project_dir(name)))
            if path == "/api/task":
                return self._json({"task": RUNNER.current()})
            if path.startswith("/api/production/"):
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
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
                return self._json({"keys": webapp.keys_state(ROOT)})
            if path == "/api/text":
                q = parse_qs(url.query)
                name = (q.get("project") or [""])[0]
                return self._json({
                    "stages": webapp.text_stages(self._project_dir(name)),
                    **webapp.text_engines()})
            if path == "/api/models":
                q = parse_qs(url.query)
                name = (q.get("project") or [""])[0]
                project_dir = self._project_dir(name)
                return self._json({"roles": webapp.model_roles(project_dir),
                                   "text": webapp.text_choice(project_dir)})
            if path == "/api/environment":
                return self._json({"tools": webapp.environment_state()})
            if path == "/api/mixer":
                q = parse_qs(url.query)
                name = (q.get("project") or [""])[0]
                return self._json(webapp.mixer(self._project_dir(name)))
            if path == "/api/new":
                return self._json(webapp.new_project_options())
            if path == "/api/voices":
                q = parse_qs(url.query)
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
                q = parse_qs(url.query)
                name = (q.get("project") or [""])[0]
                episode = (q.get("episode") or [""])[0]
                # Без серии — смета всего остатка проекта: её показывают перед
                # стартом автономного прогона, который идёт по всем сериям.
                if not episode:
                    return self._json(webapp.project_estimate(
                        self._project_dir(name)))
                return self._json(webapp.episode_estimate(
                    self._project_dir(name), episode))
            if path.startswith("/media/"):
                rest = path[len("/media/"):]
                name, _, rel = rest.partition("/")
                return self._file(
                    webapp.media_path(self._project_dir(name), rel))
        except WebappError as e:
            return self._error(400, str(e))
        except ManifestConflict as e:
            return self._error(409, str(e))
        except (ManifestError, ValueError) as e:
            return self._error(400, str(e))
        except OSError as e:
            return self._error(404, str(e))
        self._error(404, f"нет маршрута {path}")

    def do_POST(self) -> None:                      # noqa: N802
        url = urlparse(self.path)
        origin = self.headers.get("Origin")
        if origin is not None:
            try:
                source = urlparse(origin)
            except ValueError:
                return self._error(403, "Некорректный источник запроса")
            if source.scheme not in {"http", "https"} or source.netloc.casefold() != self.headers.get("Host", "").casefold():
                return self._error(403, "Запрос должен исходить из открытой локальной панели")
        if self.headers.get_content_type() != "application/json":
            return self._error(415, "Для этого действия нужен Content-Type: application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(400, "Некорректная длина запроса")
        if length < 0:
            return self._error(400, "Некорректная длина запроса")
        limit = IMPORT_MAX_BYTES if url.path == "/api/production/import" else POST_MAX_BYTES
        if length > limit:
            return self._error(413, "Тело запроса превышает допустимый размер")
        raw = self.rfile.read(length) if length else b"{}"
        if length and len(raw) != length:
            return self._error(400, "Тело запроса неполное")
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return self._error(400, "тело запроса не разбирается как JSON")
        if not isinstance(payload, dict):
            return self._error(400, "тело запроса должно быть объектом JSON")
        try:
            if url.path.startswith("/api/production/"):
                action = unquote(url.path.removeprefix("/api/production/"))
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
            if url.path == "/api/review":
                item = webapp.review_action(
                    self._project_dir(payload.get("project", "")),
                    payload.get("item", ""), payload.get("action", ""),
                    payload.get("reason"))
                return self._json({"item": item})
            if url.path == "/api/review-all":
                # Массовая приёмка серии: семьдесят кадров по одному — это не
                # решение, а работа кликами.
                return self._json(webapp.review_all(
                    self._project_dir(payload.get("project", "")),
                    payload.get("episode", ""), payload.get("action", ""),
                    payload.get("reason")))
            if url.path == "/api/approve":
                # `auto` ставит автономный режим панели: по файлу должно быть
                # видно, что чекпоинт не смотрел человек (спека §7).
                return self._json(webapp.approve_artifact(
                    self._project_dir(payload.get("project", "")),
                    payload.get("path", ""),
                    auto=bool(payload.get("auto"))))
            if url.path == "/api/run":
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
            if url.path == "/api/autopilot":
                # Начать автономный прогон: дальше сервер ведёт его сам, и
                # закрытая вкладка этому не мешает.
                try:
                    name = payload.get("project", "")
                    project = self._project_dir(name)
                    if webapp.versioned_project(project):
                        confirmation = payload.get("confirmation")
                        if not isinstance(confirmation, dict) or confirmation.get("mode") != "full":
                            raise WebappError("Обновите смету и подтвердите полный прогон")
                        return self._json(webapp.start_production(RUNNER, project, confirmation))
                    return self._json(autopilot.kick(
                        RUNNER, PROJECTS_ROOT, name, repo_root=ROOT))
                except WebappError as e:
                    if RUNNER.is_running():
                        return self._error(409, str(e))
                    raise
            if url.path == "/api/cancel":
                current = RUNNER.current()
                if current and current.get("status") == "running" and current.get("run_id"):
                    return self._json(webapp.cancel_production(
                        RUNNER, self._project_dir(current["project"]), current["run_id"]))
                return self._json({"cancelled": RUNNER.cancel(),
                                   "task": RUNNER.current()})
            if url.path == "/api/text":
                # Текстовая стадия — та же долгая задача, что и съёмка: модель
                # думает минутами, и вкладка не должна её держать.
                try:
                    task = webapp.run_text_task(
                        RUNNER, PROJECTS_ROOT, payload.get("project", ""),
                        payload.get("stage", ""),
                        request=payload.get("request", ""),
                        episode=payload.get("episode") or None,
                        model=payload.get("model") or None,
                        engine=payload.get("engine") or None,
                        repo_root=ROOT)
                except WebappError as e:
                    if RUNNER.is_running():
                        return self._error(409, str(e))
                    raise
                return self._json({"task": task})
            if url.path == "/api/new":
                return self._json(webapp.create_project(PROJECTS_ROOT, payload))
            if url.path == "/api/delete":
                # Удаление уносит оплаченные генерации, поэтому подтверждение —
                # имя проекта целиком, и проверяет его сервер: диалог в
                # браузере закрывается одним Enter'ом.
                if RUNNER.is_running():
                    return self._error(
                        409, "идёт стадия — сначала дождись её или отмени")
                return self._json(webapp.delete_project(
                    PROJECTS_ROOT, payload.get("project", ""),
                    confirm=payload.get("confirm", "")))
            if url.path == "/api/voices":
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
            if url.path == "/api/models":
                return self._json(webapp.set_project_models(
                    self._project_dir(payload.get("project", "")),
                    payload.get("models") or {}))
            if url.path == "/api/mixer":
                return self._json(webapp.set_mixer(
                    self._project_dir(payload.get("project", "")),
                    {k: v for k, v in payload.items()
                     if k in ("volumes", "muted", "speakers", "duck",
                              "target_lufs")}))
            if url.path == "/api/settings":
                return self._json(webapp.set_project_settings(
                    self._project_dir(payload.get("project", "")),
                    # Что настраивается, знает webapp: второй список полей
                    # в сервере уже однажды съел новую настройку молча —
                    # панель показывала «Сохранено», а в бриф не попадало
                    # ничего (найдено живой проверкой 2026-09-09).
                    {k: v for k, v in payload.items() if k != "project"}))
            if url.path == "/api/keys":
                return self._json({"key": webapp.set_key(
                    ROOT, payload.get("provider", ""), payload.get("value", ""))})
        except WebappError as e:
            return self._error(400, str(e))
        except ManifestConflict as e:
            return self._error(409, str(e))
        except (ManifestError, ValueError) as e:
            return self._error(400, str(e))
        self._error(404, f"нет маршрута {url.path}")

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

    def _file(self, path: Path) -> None:
        data = Path(path).read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("+xml"):
            ctype += "; charset=utf-8"
        self._send(200, data, ctype)

    def log_message(self, fmt, *args):
        """Тише stdlib: одна строка на запрос вместо шапки с датой."""
        sys.stderr.write(f"  {self.command} {self.path}\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true",
                    help="не открывать браузер автоматически")
    args = ap.parse_args(argv)
    # Ключи из .env рядом с корнем: на чужой машине это единственный способ
    # задать их, не воюя с системными переменными окружения.
    load_env(Path(__file__).resolve().parent.parent)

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
    url = f"http://{HOST}:{args.port}/"
    print(f"Панель: {url}   (Ctrl+C — остановить)")
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
