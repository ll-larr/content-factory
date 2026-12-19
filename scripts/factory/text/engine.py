"""Claude Code, Codex через ChatGPT или модель по ключу OpenRouter."""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from factory.text import _codex_cli, catalog
from factory.text.codex_models import codex_models

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
API_KEY_ENV = "OPENROUTER_API_KEY"

# Текстовая стадия — это несколько тысяч слов сценария плюс входные артефакты, а
# у познавательного жанра ещё и поиск по источникам. Часы тут не норма, но
# десятки минут — да, и обрывать их значит платить за токены и выбрасывать
# результат. Потолок был 900 с; живой прогон 2026-09-09 упёрся в него на
# исследовании получасовой серии.
DEFAULT_TIMEOUT_SECONDS = 3600

# Переменная окружения, которой потолок поднимают под конкретный прогон. Стадии
# бывают разной длины, и зашитое число однажды окажется мало любому значению;
# имя печатается в самом отказе, чтобы человек не искал его по коду.
TIMEOUT_ENV = "FACTORY_TEXT_TIMEOUT"


def timeout_seconds() -> int:
    """Сколько ждать ответа движка. Негодное значение — не повод падать."""
    return _env_seconds(TIMEOUT_ENV, DEFAULT_TIMEOUT_SECONDS)


# Лимит сессии — это ПАУЗА, а не отказ: он кончается сам, по времени. Поэтому
# стадия не проваливается, а ждёт и запускается снова — человек уходит, лимит
# сбрасывается, конвейер продолжает без него.
#
# Сколько всего готовы ждать за одну стадию. Шесть часов покрывают обычное окно
# сброса; ноль запрещает ожидание вовсе (нужно тем, кто хочет узнать об отказе
# сразу, и тестам).
DEFAULT_LIMIT_WAIT_SECONDS = 6 * 3600
LIMIT_WAIT_ENV = "FACTORY_LIMIT_WAIT"

# Пауза между повторами, когда время сброса из сообщения вычитать не удалось.
# Формулировку пишет чужая программа, и она может смениться — тогда работает
# слепой интервал, а не отказ.
RETRY_INTERVAL_SECONDS = 600

# Запас после названного времени сброса: попасть секунда в секунду значит
# получить тот же отказ и ждать ещё круг.
RESET_MARGIN_SECONDS = 60

# Признаки исчерпанного лимита в выводе CLI. Список открытый: чужие сообщения
# меняются, и лишний повтор дешевле проваленной стадии.
#
# «session limit» — НЕ догадка: ровно так сказал CLI живому прогону 2026-09-10
# («You've hit your session limit · resets 8pm (Europe/Moscow)»). Остальные
# написаны по догадке, и именно поэтому настоящее сообщение они не узнали —
# стадия упала как «движок отказал» вместо того, чтобы дождаться сброса.
_LIMIT_MARKERS = ("session limit", "usage limit", "limit reached",
                  "limit will reset", "rate limit", "429", "too many requests")

# Временная помеха, не связанная с лимитом: сеть, шлюз, перегрузка. Такая же
# пауза, только короткая и с потолком по числу попыток — сеть либо вернётся
# через минуту, либо лежит совсем, и ждать её часами смысла нет.
# `Connection dropped (ECONNRESET)` — с живого прогона 2026-09-10: стадия
# раскадровки работала 20 минут и умерла на нём, потеряв всё написанное.
TRANSIENT_ATTEMPTS = 3
TRANSIENT_PAUSE_SECONDS = 60
_TRANSIENT_MARKERS = ("econnreset", "connection dropped", "connection error",
                      "connection reset", "socket hang up", "etimedout",
                      "econnrefused", "bad gateway", "service unavailable",
                      "gateway timeout", "overloaded", " 502", " 503", " 504")

_RESET_HHMM = re.compile(r"reset[^\d\n]{0,40}?(\d{1,2}):(\d{2})", re.IGNORECASE)
_RESET_HOUR = re.compile(r"reset[^\d\n]{0,40}?(\d{1,2})\s*(am|pm)", re.IGNORECASE)


def _env_seconds(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def limit_wait_seconds() -> int:
    """Сколько всего готовы ждать сброса лимита за одну стадию."""
    return _env_seconds(LIMIT_WAIT_ENV, DEFAULT_LIMIT_WAIT_SECONDS)


def is_limit(said: str) -> bool:
    """Похоже ли это на исчерпанный лимит, а не на поломку."""
    low = (said or "").lower()
    return any(marker in low for marker in _LIMIT_MARKERS)


def is_transient(said: str) -> bool:
    """Помеха, которая проходит сама: сеть, шлюз, перегрузка.

    Отказ ПО СУЩЕСТВУ («нет bible/idea.md») повторять нечего — он повторится
    точно так же и только потратит время. Разделять их обязательно: иначе
    повтор либо не случается там, где он бесплатен, либо случается там, где
    бесполезен.
    """
    low = (said or "").lower()
    return any(marker in low for marker in _TRANSIENT_MARKERS)


def wait_for_limit(said: str, now: dt.datetime | None = None) -> int:
    """Сколько секунд ждать по сообщению об исчерпанном лимите.

    Claude Code называет время сброса («Your limit will reset at 15:00») —
    ждём до него, а не вслепую: слепой интервал либо будит нас рано и получает
    тот же отказ, либо держит конвейер стоящим после того, как лимит вернулся.
    Время не распозналось — работает интервал.
    """
    now = now or dt.datetime.now()
    match = _RESET_HHMM.search(said or "")
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        match = _RESET_HOUR.search(said or "")
        if not match:
            return RETRY_INTERVAL_SECONDS
        hour = int(match.group(1)) % 12
        minute = 0
        if match.group(2).lower() == "pm":
            hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return RETRY_INTERVAL_SECONDS

    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        # Названное время уже прошло. Переносить его на завтра нельзя: CLI
        # печатает время в СВОЁЙ зоне («resets at 3pm (Europe/Moscow)»), и при
        # расхождении зон мы бы встали на сутки вместо десяти минут. Считаем,
        # что сброс либо уже был, либо вот-вот, и проверяем интервалом.
        return RETRY_INTERVAL_SECONDS
    return int((target - now).total_seconds()) + RESET_MARGIN_SECONDS


class TextEngineError(RuntimeError):
    """Движок не может выполнить запрос — и объясняет почему."""


# Сколько показать из недописанного ответа. Столько же, сколько показывает
# проверка фактов, разбирая ответ: у этих хвостов одна работа — не дать
# человеку гадать, что там происходило.
TAIL_CHARS = 400


def _tail(text) -> str:
    """Хвост того, что движок успел написать; пусто — так и скажем."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = (text or "").strip()
    if not text:
        return "Написать он ничего не успел."
    if len(text) > TAIL_CHARS:
        text = "…" + text[-TAIL_CHARS:]
    return "Вот что он успел написать:\n" + text


class TextEngine:
    """Общий интерфейс: доступен ли и как получить ответ."""

    name = ""
    label = ""

    def available(self) -> bool:
        raise NotImplementedError

    def unavailable_reason(self) -> str:
        raise NotImplementedError

    def complete(self, system: str, user: str, *, model: str | None = None,
                 effort: str | None = None) -> str:
        raise NotImplementedError

    def complete_with_images(self, system: str, user: str, images: list[Path], *,
                             model: str | None = None, effort: str | None = None) -> str:
        """Отправить JPEG в порядке, в котором они упомянуты в запросе."""
        raise TextEngineError("Движок не поддерживает разбор изображений.")


def _check_image_count(images: list[Path]) -> None:
    if not 1 <= len(images) <= 24:
        raise TextEngineError("Для разбора нужно от 1 до 24 изображений.")


def _image_base64(image: Path) -> str:
    try:
        data = image.read_bytes()
    except OSError:
        raise TextEngineError("Не удалось прочитать подготовленное изображение.") from None
    if not data:
        raise TextEngineError("Подготовленное изображение пустое.")
    return base64.b64encode(data).decode("ascii")


# Признаки того, что CLI не смог аутентифицироваться. Ловим их, чтобы человек
# получил не сырой ответ чужой программы, а то, что с этим делать: сообщения
# вида «API Error: 401 OAuth access token has been revoked» или «403 Request
# not allowed» не говорят ни про `claude auth login`, ни про второй движок.
_AUTH_MARKERS = ("failed to authenticate", "oauth", "api error: 401",
                 "api error: 403", "unauthorized", "not allowed")

_CLAUDE_VISION_ENV = {
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_EFFORT_LEVEL",
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL",
}


def _claude_vision_command() -> list[str]:
    binary = shutil.which("claude")
    if not binary:
        raise TextEngineError("Claude Code не найден в PATH.")
    launcher = Path(binary)
    if os.name != "nt" or launcher.suffix.lower() not in {".cmd", ".bat", ".ps1"}:
        return [binary]

    # npm может создавать cmd-обёртку. Прямой запуск сохраняет пустой
    # аргумент --tools и не передаёт произвольные параметры через cmd.exe.
    root = (launcher.parent.parent if launcher.parent.name == ".bin"
            else launcher.parent / "node_modules")
    package = root / "@anthropic-ai" / "claude-code"
    native = package / "bin" / "claude.exe"
    if native.is_file():
        return [str(native)]
    native_on_path = shutil.which("claude.exe")
    if native_on_path:
        return [native_on_path]
    script = package / "cli.js"
    node = shutil.which("node")
    if node and script.is_file():
        return [node, str(script)]
    raise TextEngineError("Для разбора кадров нужен исполняемый файл Claude Code. Проверь установку CLI.")


def _claude_vision_answer(done: subprocess.CompletedProcess) -> str:
    result = {}
    categories = set()
    for line in (done.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            result = event
        if event.get("type") == "assistant" and isinstance(event.get("error"), str):
            categories.add(event["error"])
        if event.get("type") == "system" and event.get("subtype") == "model_refusal_fallback":
            raise TextEngineError("Claude Code переключил модель во время разбора. Выбери доступную модель.")
    output = result.get("result")
    if (done.returncode == 0 and result.get("subtype") == "success"
            and result.get("is_error") is False and result.get("num_turns") != 0
            and result.get("stop_reason") not in ("max_tokens", "refusal")
            and isinstance(output, str) and output.strip()):
        return output

    # Сырой протокол может содержать исходный запрос и вложения.
    said = (done.stderr or "").lower()
    if isinstance(output, str):
        said += "\n" + output.lower()
    errors = result.get("errors")
    if isinstance(errors, list):
        said += "\n" + "\n".join(error.lower() for error in errors if isinstance(error, str))
    if "rate_limit" in categories or "rate_limit" in said or is_limit(said):
        raise TextEngineError("Claude Code исчерпал лимит. Повтори разбор после его сброса.")
    markers = ("failed to authenticate", "oauth", "api error: 401", "api error: 403",
               "unauthorized", "not logged in", "/login")
    if (categories & {"authentication_failed", "oauth_org_not_allowed"}
            or any(marker in said for marker in markers)):
        raise TextEngineError("Claude Code требует входа. Выполни `claude auth login`.")
    if categories & {"billing_error", "account_on_hold"}:
        raise TextEngineError("Claude Code отклонил запрос из-за состояния подписки или оплаты.")
    if "model_not_found" in categories:
        raise TextEngineError("Выбранная модель Claude Code недоступна.")
    if (result.get("stop_reason") == "max_tokens" or "max_output_tokens" in categories
            or "too many images" in said or "request too large" in said):
        raise TextEngineError("Достигнут лимит запроса или ответа Claude Code. Уменьши число кадров.")
    if is_transient(said) or categories & {"overloaded", "server_error"}:
        raise TextEngineError("Связь с Claude Code прервалась. Повтори разбор позднее.")
    raise TextEngineError("Claude Code не вернул завершённый разбор. Проверь версию CLI и доступность модели.")


class ClaudeCodeEngine(TextEngine):
    """Агент на этой машине. Умеет искать в сети — важно для проверки фактов."""

    name = "claude-code"
    label = "Claude Code на этой машине"

    def available(self) -> bool:
        return shutil.which("claude") is not None

    def unavailable_reason(self) -> str:
        return ("claude не найден в PATH. Установи Claude Code, войди в Codex "
                f"через `codex login` или задай {API_KEY_ENV}.")

    def complete_with_images(self, system: str, user: str, images: list[Path], *,
                             model: str | None = None, effort: str | None = None) -> str:
        _check_image_count(images)
        cmd = _claude_vision_command()
        cmd.extend([
            "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--safe-mode", "--tools", "", "--no-chrome", "--no-session-persistence",
            "--disable-slash-commands", "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--disallowedTools", "mcp__*",
            "--strict-mcp-config", "--mcp-config", "mcp.json",
        ])
        if model:
            cmd.extend(("--model", model))
        if effort:
            cmd.extend(("--effort", effort))
        content = [{"type": "text", "text": user or "Проанализируй изображения."}]
        content.extend(
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": _image_base64(image)}}
            for image in images
        )
        packet = json.dumps({
            "type": "user", "message": {"role": "user", "content": content},
            "parent_tool_use_id": None, "client_composed": True,
        }, ensure_ascii=False) + "\n"
        env = {
            **_codex_cli._system_environment(),
            **{name: value for name, value in os.environ.items()
               if name.upper() in _CLAUDE_VISION_ENV},
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
            "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
        }
        limit = timeout_seconds()
        try:
            with tempfile.TemporaryDirectory(prefix="factory-claude-vision-") as directory:
                cwd = Path(directory)
                (cwd / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
                if system:
                    (cwd / "system.txt").write_text(system, encoding="utf-8")
                    cmd.extend(("--system-prompt-file", "system.txt"))
                done = subprocess.run(
                    cmd, input=packet, cwd=cwd, env=env, capture_output=True,
                    encoding="utf-8", errors="replace", timeout=limit,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        except subprocess.TimeoutExpired:
            raise TextEngineError(
                f"Claude Code не завершил разбор за {limit} с. Увеличь {TIMEOUT_ENV}, "
                "если нужно больше времени.") from None
        except (OSError, ValueError, subprocess.SubprocessError):
            raise TextEngineError("Не удалось запустить Claude Code для разбора кадров.") from None
        return _claude_vision_answer(done)

    def complete(self, system: str, user: str, *, model: str | None = None,
                 effort: str | None = None) -> str:
        binary = shutil.which("claude")
        if binary is None:
            raise TextEngineError(self.unavailable_reason())

        # Системная и пользовательская части склеиваются: у headless-режима нет
        # отдельного системного канала, а разделитель модель читает как границу.
        prompt = f"{system}\n\n---\n\n{user}"
        cmd = [binary, "-p"]
        # Не выбрано — не передаём: у Claude Code на машине своя настройка, и
        # подставлять за человека значило бы решать за него молча.
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]

        waited = 0
        attempt = 0
        while True:
            done = self._run(cmd, prompt)
            if done.returncode == 0:
                return done.stdout
            said = (done.stderr or done.stdout or "").strip()

            # Помеха, которая проходит сама: сеть, шлюз, перегрузка. Ждём
            # коротко и с потолком по числу попыток — сеть либо вернётся, либо
            # лежит совсем, и ждать её часами (как лимит) смысла нет.
            if is_transient(said):
                attempt += 1
                if attempt >= TRANSIENT_ATTEMPTS:
                    raise TextEngineError(
                        f"связь рвётся: {TRANSIENT_ATTEMPTS} попытки подряд "
                        f"кончились одинаково. Сказано: {said}")
                print(f"связь оборвалась ({said}); попытка "
                      f"{attempt + 1} из {TRANSIENT_ATTEMPTS} через "
                      f"{TRANSIENT_PAUSE_SECONDS} с", flush=True)
                time.sleep(TRANSIENT_PAUSE_SECONDS)
                continue

            if not is_limit(said):
                raise TextEngineError(
                    self._explain(said)
                    or said
                    or f"claude вышел кодом {done.returncode}")

            # Лимит сессии кончается сам. Ждём и повторяем стадию целиком:
            # продолжить оборванный ответ нельзя — модель не возобновляет
            # начатое, а на нашей стороне ничего не осталось.
            allowed = limit_wait_seconds()
            pause = wait_for_limit(said)
            if waited + pause > allowed:
                raise TextEngineError(
                    f"лимит сессии исчерпан, а ждать больше нельзя: потолок "
                    f"ожидания {allowed} с (переменная {LIMIT_WAIT_ENV}, "
                    f"секунды), уже прождали {waited} с. Сказано: {said}")
            print(f"лимит сессии исчерпан: жду {pause} с и повторяю стадию "
                  f"({said})", flush=True)
            time.sleep(pause)
            waited += pause

    def _run(self, cmd: list[str], prompt: str):
        """Один запуск CLI. Шов наружу — здесь, и он один."""
        limit = timeout_seconds()
        try:
            return subprocess.run(
                cmd, input=prompt, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=limit)
        except subprocess.TimeoutExpired as e:
            # Процесс, проработавший четверть часа, «не запустился» — враньё, и
            # именно его человек прочитал 2026-09-09. Написанное к этому
            # моменту не выбрасываем: за него уже заплачено токенами.
            raise TextEngineError(
                f"claude не ответил за {limit} с и был прерван. Стадия может "
                f"идти дольше — подними потолок переменной {TIMEOUT_ENV} "
                f"(секунды) и запусти заново. {_tail(e.stdout)}") from None
        except (OSError, subprocess.SubprocessError) as e:
            raise TextEngineError(f"claude не запустился: {e}") from None

    @staticmethod
    def _explain(said: str) -> str:
        """Отказ аутентификации — словами и с лекарством; иначе пусто.

        `claude auth status` на такой поломке отвечает `loggedIn: true`
        (проверено 2026-09-08), то есть спросить состояние заранее нельзя:
        единственный честный сигнал — сам отказавший вызов. Поэтому объясняем
        здесь, а не гасим движок в `available()`.
        """
        low = said.lower()
        if not any(marker in low for marker in _AUTH_MARKERS):
            return ""
        return (f"Claude Code не авторизован ({said}). "
                "Выполни `claude auth login` в терминале, чтобы открыть браузер. "
                "Можно также выбрать Codex и войти через `codex login` "
                f"или настроить OpenRouter через {API_KEY_ENV} во вкладке «Ключи».")


_CODEX_AUTH_MARKERS = ("not logged in", "authentication failed",
                       "failed to authenticate", "unauthorized", "401", "403", "oauth")


def _web_search_error(item: dict) -> bool:
    status = item.get("status")
    return (
        bool(item.get("error")) or item.get("success") is False or item.get("type") == "error"
        or (isinstance(status, str) and status.strip().lower() in ("error", "failed", "cancelled", "timeout"))
        or (isinstance(status, int) and status >= 400)
    )


def _completed_web_search(event: dict) -> bool:
    item = event.get("item")
    if not isinstance(item, dict) or item.get("type") != "web_search":
        return False
    if _web_search_error(event) or _web_search_error(item):
        return False
    action = item.get("action")
    if isinstance(action, dict) and _web_search_error(action):
        return False
    if "results" not in item:
        return True  # CLI может опускать это поле у завершённого поиска.
    results = item["results"]
    return isinstance(results, list) and any(
        isinstance(result, dict) and result and not _web_search_error(result)
        for result in results
    )


def _codex_turn(stdout: str, *, check_web_search: bool = False) -> tuple[bool, str, bool]:
    """Читаем статус хода и ошибки CLI из потока событий, минуя сам ответ."""
    completed = False
    searched = False
    valid = True
    errors = []
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            valid = False
            continue
        if not isinstance(event, dict):
            valid = False
            continue
        kind = event.get("type")
        if kind == "turn.completed":
            completed = True
        elif check_web_search and not completed and not searched and kind == "item.completed":
            searched = _completed_web_search(event)
        elif kind == "turn.failed":
            valid = False
            error = event.get("error")
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                errors.append(error["message"])
        elif kind == "error":
            message = event.get("message")
            # В старых версиях CLI попытка восстановления соединения тоже
            # приходила как error. Успех подтверждает последующий turn.completed.
            if (completed or not isinstance(message, str)
                    or not message.lower().startswith("reconnecting")):
                valid = False
            if isinstance(message, str):
                errors.append(message)
    return completed and valid, "\n".join(errors), searched


class CodexEngine(TextEngine):
    """Текстовый запуск локального Codex CLI с сохранённым входом через ChatGPT."""

    name = "codex"
    label = "Codex"

    def available(self) -> bool:
        return not self.unavailable_reason()

    def unavailable_reason(self) -> str:
        return _codex_cli.availability_reason()

    def complete(self, system: str, user: str, *, model: str | None = None,
                 effort: str | None = None) -> str:
        return self._complete(system, user, model, effort)

    def complete_with_web_search(self, system: str, user: str, *, model: str | None = None,
                                 effort: str | None = None) -> str:
        """Вернуть итоговый текст после подтверждённого веб-поиска в том же ходе."""
        return self._complete(system, user, model, effort, require_web_search=True)

    def complete_with_images(self, system: str, user: str, images: list[Path], *,
                             model: str | None = None, effort: str | None = None) -> str:
        _check_image_count(images)
        if model and any(row["id"] == model and row["supports_images"] is False
                         for row in codex_models()):
            raise TextEngineError("Выбранная модель Codex не принимает изображения.")
        prompt = (
            "Выполни задачу по прикреплённым изображениям. "
            "Верни результат целиком одним итоговым сообщением.\n\n"
            f"{system}\n\n---\n\n{user}"
        )
        said, code, output = self._attempt(prompt, model, effort, images)
        if output is not None:
            return output
        if is_limit(said):
            raise TextEngineError("Лимит Codex исчерпан. Повтори разбор после его сброса.")
        if any(marker in said.lower() for marker in _CODEX_AUTH_MARKERS):
            raise TextEngineError(_codex_cli.LOGIN_HINT)
        if is_transient(said):
            raise TextEngineError("Связь с Codex прервалась. Повтори разбор позднее.")
        if code:
            raise TextEngineError(
                f"Codex CLI завершился с кодом {code}. Проверь версию CLI и доступность модели.")
        raise TextEngineError("Codex не вернул завершённый разбор изображений.")

    def _complete(self, system: str, user: str, model: str | None, effort: str | None, *,
                  require_web_search: bool = False) -> str:
        prompt = (
            "Выполни текстовую задачу и верни результат целиком одним итоговым сообщением. "
            "Для поиска источников используй встроенный веб-поиск. "
            "Оперируй переданными материалами и результатами поиска.\n\n"
            f"{system}\n\n---\n\n{user}"
        )
        waited = 0
        attempts = 0
        while True:
            said, code, output = self._attempt(prompt, model, effort, require_web_search=require_web_search)
            if output is not None:
                return output
            if is_limit(said):
                allowed = limit_wait_seconds()
                pause = wait_for_limit(said)
                if waited + pause > allowed:
                    raise TextEngineError(
                        f"Лимит Codex исчерпан. Потолок ожидания по {LIMIT_WAIT_ENV} "
                        f"составляет {allowed} с, уже прождали {waited} с.")
                print(f"Лимит Codex исчерпан. Повтор стадии через {pause} с.", flush=True)
                time.sleep(pause)
                waited += pause
            elif any(marker in said.lower() for marker in _CODEX_AUTH_MARKERS):
                raise TextEngineError(_codex_cli.LOGIN_HINT)
            elif is_transient(said):
                attempts += 1
                if attempts >= TRANSIENT_ATTEMPTS:
                    raise TextEngineError(
                        f"Связь с Codex оборвалась после {TRANSIENT_ATTEMPTS} попыток.")
                print(f"Связь с Codex оборвалась. Попытка {attempts + 1} из "
                      f"{TRANSIENT_ATTEMPTS} через {TRANSIENT_PAUSE_SECONDS} с.", flush=True)
                time.sleep(TRANSIENT_PAUSE_SECONDS)
            elif code:
                raise TextEngineError(
                    f"Codex CLI завершился с кодом {code}. Проверь версию CLI и доступность модели.")
            else:
                raise TextEngineError("Codex не вернул завершённый текст.")

    @staticmethod
    def _attempt(prompt: str, model: str | None,
                 effort: str | None, images: list[Path] | None = None, *,
                 require_web_search: bool = False) -> tuple[str, int, str | None]:
        limit = timeout_seconds()
        try:
            cli = _codex_cli.CodexCLI()
            with tempfile.TemporaryDirectory(prefix="factory-codex-") as directory:
                cwd = Path(directory)
                reason = cli.login_reason(cwd)
                if reason:
                    raise TextEngineError(reason)
                output_path = cwd / "last-message.txt"
                attachments = []
                for index, image in enumerate(images or (), start=1):
                    name = Path(f"reference-{index:02}.jpg")
                    try:
                        shutil.copyfile(image, cwd / name)
                    except OSError:
                        raise TextEngineError("Не удалось подготовить изображение для Codex.") from None
                    attachments.append(name)
                done = cli.run(cli.exec_args(output_path, model, effort, images=attachments), cwd,
                               timeout=limit, prompt=prompt)
                completed, errors, searched = _codex_turn(done.stdout or "", check_web_search=require_web_search)
                if images and any("does not support image input" in (stream or "").lower()
                                  for stream in (done.stderr, errors)):
                    raise TextEngineError("Выбранная модель Codex не принимает изображения.")
                if done.returncode == 0 and completed:
                    try:
                        output = output_path.read_text(encoding="utf-8")
                    except (OSError, UnicodeError):
                        output = ""
                    if (images and output.startswith("ERROR: Cannot read ")
                            and "image" in output.lower()):
                        raise TextEngineError("Codex не смог прочитать прикреплённые изображения.")
                    if output.strip():
                        if require_web_search and not searched:
                            raise TextEngineError("Codex не подтвердил веб-поиск при сборе источников для фактчека.")
                        return "", 0, output
                return errors or done.stderr or "", done.returncode, None
        except _codex_cli.CodexSetupError as error:
            raise TextEngineError(str(error)) from None
        except subprocess.TimeoutExpired:
            raise TextEngineError(
                f"Codex не ответил за {limit} с. Увеличь {TIMEOUT_ENV} "
                "(в секундах), если стадии нужно больше времени.") from None
        except (OSError, subprocess.SubprocessError):
            raise TextEngineError("Не удалось запустить Codex CLI.") from None


class OpenRouterEngine(TextEngine):
    """Модель по ключу. Какую именно — решает человек, а не код."""

    name = "openrouter"
    label = "Модель по ключу OpenRouter"

    def available(self) -> bool:
        return bool(os.environ.get(API_KEY_ENV))

    def unavailable_reason(self) -> str:
        return f"переменная {API_KEY_ENV} не задана"

    def _post(self, url: str, payload: dict, key: str, *, vision: bool = False) -> dict:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json",
                     # OpenRouter просит назвать приложение; без этого запрос
                     # проходит, но в их статистике проект безымянный.
                     "X-Title": "content-factory"})
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds()) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if vision:
                e.close()
                raise _openrouter_vision_error(e.code) from None
            detail = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise TextEngineError(f"OpenRouter HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, ValueError) as e:
            if vision:
                raise TextEngineError("OpenRouter недоступен или вернул некорректный ответ.") from None
            raise TextEngineError(f"OpenRouter недоступен: {e}") from None
        except OSError:
            if vision:
                raise TextEngineError("Связь с OpenRouter прервалась во время разбора.") from None
            raise

    def complete(self, system: str, user: str, *, model: str | None = None,
                 effort: str | None = None) -> str:
        # `effort` здесь не при чём: это настройка Claude Code, а у OpenRouter
        # своего такого рычага в нашем запросе нет. Молча принять и не
        # использовать честнее, чем отказать: выбор относится к другому движку.
        key = os.environ.get(API_KEY_ENV)
        if not key:
            raise TextEngineError(self.unavailable_reason())
        if not model:
            # Молчаливый дефолт потратил бы деньги человека на модель, которую он
            # не выбирал, а цены отличаются в пятьдесят раз.
            raise TextEngineError("модель не выбрана: укажи её в панели")

        data = self._post(OPENROUTER_URL, {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }, key)

        choices = data.get("choices") or []
        if not choices:
            raise TextEngineError(f"пустой ответ модели: {data}")
        return choices[0].get("message", {}).get("content", "")

    def complete_with_images(self, system: str, user: str, images: list[Path], *,
                             model: str | None = None, effort: str | None = None) -> str:
        _check_image_count(images)
        key = os.environ.get(API_KEY_ENV)
        if not key:
            raise TextEngineError(self.unavailable_reason())
        if not model:
            raise TextEngineError("Выбери модель OpenRouter с поддержкой изображений.")
        try:
            supports_images = catalog.model_supports_images(model)
        except catalog.CatalogError:
            raise TextEngineError(
                "Каталог OpenRouter недоступен. Не удалось проверить поддержку изображений.") from None
        if supports_images is not True:
            raise TextEngineError(
                "Выбранная модель OpenRouter не подтверждает поддержку изображений. "
                "Выбери модель с поддержкой изображений в панели.")

        content = [{"type": "text", "text": user or "Проанализируй изображения."}]
        content.extend(
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _image_base64(image)}}
            for image in images
        )
        data = self._post(OPENROUTER_URL, {
            "model": model,
            "provider": {"allow_fallbacks": False},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}],
        }, key, vision=True)

        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                raise _openrouter_vision_error(error.get("code"))
            choices = data.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                choice = choices[0]
                if choice.get("finish_reason") == "length":
                    raise TextEngineError("Достигнут лимит ответа OpenRouter. Уменьши число кадров.")
                message = choice.get("message")
                if (choice.get("finish_reason") not in ("error", "content_filter")
                        and not choice.get("error") and isinstance(message, dict)):
                    output = message.get("content")
                    if isinstance(output, str) and output.strip():
                        return output
        raise TextEngineError("OpenRouter не вернул завершённый разбор изображений.")


def _openrouter_vision_error(code: object) -> TextEngineError:
    status = str(code) if isinstance(code, (int, str)) else ""
    details = {
        "400": "Модель отклонила запрос. Проверь поддержку вложений и число кадров.",
        "401": "Проверь ключ OpenRouter.",
        "402": "Недостаточно средств для выбранной модели OpenRouter.",
        "403": "Нет доступа к выбранной модели OpenRouter.",
        "404": "Модель OpenRouter недоступна для запроса с изображениями.",
        "413": "Запрос слишком большой. Уменьши число кадров.",
        "429": "Лимит OpenRouter исчерпан. Повтори разбор позднее.",
    }
    if status in details:
        return TextEngineError(f"OpenRouter HTTP {status}. {details[status]}")
    if re.fullmatch(r"[45]\d{2}", status):
        return TextEngineError(f"OpenRouter HTTP {status} при разборе изображений.")
    return TextEngineError("OpenRouter отклонил запрос на разбор изображений.")


ENGINES = (ClaudeCodeEngine, CodexEngine, OpenRouterEngine)


def engine_states() -> list[dict]:
    """Что доступно на этой машине — для показа в панели."""
    rows = []
    for cls in ENGINES:
        engine = cls()
        ok = engine.available()
        rows.append({"name": engine.name, "label": engine.label,
                     "available": ok,
                     "reason": "" if ok else engine.unavailable_reason()})
    return rows


def pick_engine(preferred: str | None = None) -> TextEngine:
    """Движок для работы. Агент предпочтительнее: он умеет искать и читать файлы."""
    candidates = [cls() for cls in ENGINES]
    if preferred:
        chosen = [e for e in candidates if e.name == preferred]
        if not chosen:
            raise TextEngineError(f"неизвестный движок {preferred!r}")
        if not chosen[0].available():
            raise TextEngineError(chosen[0].unavailable_reason())
        return chosen[0]

    for engine in candidates:
        if engine.available():
            return engine
    raise TextEngineError(
        "Нечем писать тексты. Установи Claude Code, войди в Codex через "
        f"`codex login` или настрой {API_KEY_ENV}.")
