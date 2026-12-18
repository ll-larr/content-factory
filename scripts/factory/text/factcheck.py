"""Проверка фактов познавательного жанра: maker-checker в пустом контексте.

Сценарий пишет один вызов, проверяет ДРУГОЙ — он не видел, как сценарий
сочинялся, и не наследует его уверенности. Пустой контекст выражен данными, а не
обещанием: у стадии `factcheck` во входах стоит один только `script.md`, поэтому
ни идея, ни арка, ни правила ремесла до проверяющего не доезжают.

Методика проверки не переписана сюда: она в `.claude/skills/factory-factcheck/
SKILL.md`, и её тело становится системным промптом. Здесь выполняются
два прохода, поиск, проверка полноты доказательств и запись результата.

Почему два прохода: чтобы искать, нужны запросы, а какие утверждения проверять,
решает проверяющий, а не код. Первый проход называет утверждения и запросы,
код ищет, второй проход выносит вердикт по найденному.

Ищет либо код (ключ поиска), либо сам агент (Claude Code умеет искать
инструментами). Развилка одна и объявлена явно: подменять поиск молчанием
нельзя — проверяющий без источников честно напишет «подтверждений не нашлось» и
завалит верный факт.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList

from factory.artifact import Artifact, ArtifactError, load_artifact, save_artifact
from factory.genres import GenreError
from factory.project import ProjectError, load_project
from factory.providers import ProviderError, get_search_provider
from factory.safety import is_safe_name
from factory.text import stages as text_stages
from factory.text.engine import TextEngine, TextEngineError

STAGE_ID = "factcheck"
REPORT_NAME = "fact-check.md"

# Потолка на число поисковых запросов НЕТ (решение пользователя 2026-09-09).
# Был потолок в 40 запросов на серию; непроверенные сверх него уезжали
# проверяющему помеченными, и он обязан был вынести по ним «не проверить» — то
# есть длинная серия падала в `failed` не потому, что факт неверен, а потому,
# что запросов оказалось много. Проверка стоит дешевле неверного утверждения:
# за него площадка штрафует или банит канал.

_CLAIM_BLOCK = re.compile(
    r"===\s*CLAIM\s*===\s*(?P<body>.*?)\s*===\s*END CLAIM\s*===",
    re.DOTALL | re.IGNORECASE)
_FIELD = re.compile(r"^\s*(утверждение|запрос)\s*:\s*(?P<value>.+?)\s*$",
                    re.IGNORECASE | re.MULTILINE)
_VERDICT = re.compile(r"===\s*VERDICT:\s*(?P<value>passed|failed)\s*===",
                      re.IGNORECASE)

# Правка сценария — ПАРА «было → стало», а не переписанный целиком сценарий
# (решение 2026-09-10, живой прогон). Сценарий получасовой серии — 68 КБ; вместе
# с отчётом он не помещается в один ответ модели, и проверка вернула обрывок с
# середины, без вердикта: стадия падала не на фактах, а на длине.
_FIX_BLOCK = re.compile(
    r"===\s*FIX\s*===\s*(?P<body>.*?)\s*===\s*END FIX\s*===",
    re.DOTALL | re.IGNORECASE)
_FIX_HALVES = re.compile(
    r"---\s*было\s*---\s*(?P<old>.*?)\s*---\s*стало\s*---\s*(?P<new>.*)",
    re.DOTALL | re.IGNORECASE)

VERDICTS = ("passed", "failed")
MIN_SOURCES = 5
_SOURCES = re.compile(
    r"^=== SOURCES: ([1-9][0-9]*) ===[ \t]*\n(.*?)^=== END SOURCES ===[ \t]*$",
    re.MULTILINE | re.DOTALL)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class FactCheckError(ValueError):
    """Проверку не провести или её результат не разобрать."""


class FactCheckBlocked(FactCheckError):
    """Проверять нечего: гейт этапа не пускает.

    Отдельный класс, а не текст ошибки: у отказа гейта и у сорванной проверки
    разная природа и разные коды выхода (2 против 1). Наследование от
    FactCheckError оставлено сознательно — обработчики, ловящие общий тип, не
    начнут пропускать отказ гейта наружу трейсбеком.
    """


# Сколько символов ответа модели показать в ошибке разбора. Без хвоста «в ответе
# нет строки VERDICT» неотличимо от «модель сломалась»: живой прогон 2026-09-09
# кончился именно этим сообщением, а настоящей причиной был отсутствующий
# сценарий — в ответе проверяющий прямо это и написал, но текст никто не увидел.
TAIL_CHARS = 400


def _tail(answer: str) -> str:
    """Хвост ответа модели для сообщения об ошибке."""
    text = (answer or "").strip()
    if not text:
        return "ответ пуст"
    if len(text) > TAIL_CHARS:
        text = "…" + text[-TAIL_CHARS:]
    return f"вот чем он кончился:\n{text}"


@dataclass
class Claim:
    """Одно проверяемое утверждение и запрос, которым его проверяют."""
    text: str
    query: str
    sources: list[dict] | None = None      # None — не искали вовсе
    error: str = ""                        # поиск сорвался — так и скажем


# --- доступность ----------------------------------------------------------

def availability(engine: TextEngine | None = None) -> tuple[bool, str]:
    """Можно ли вообще проверять факты на этой машине и почему нет.

    Два пути, и достаточно любого: ключ поиска (ищет код) или Claude Code
    (ищет агент своими инструментами). Ответ здесь один на всех — его
    показывает панель, его же печатает CLI: два мнения о том, доступен ли жанр,
    это ровно та болезнь, от которой лечит `refs_problems`.
    """
    if engine is not None and getattr(engine, "name", "") == "claude-code":
        return True, ""
    try:
        get_search_provider()
        return True, ""
    except ProviderError as e:
        reason = str(e)

    from factory.text.engine import ClaudeCodeEngine
    if engine is None and ClaudeCodeEngine().available():
        return True, ""
    return False, (
        f"{reason}; и Claude Code не найден в PATH. Проверять факты нечем, "
        "а познавательный жанр без проверки не одобряется")


def genre_requires_check(project_dir: Path | str,
                         knowledge_dir: Path | str | None = None) -> bool:
    """Объявил ли жанр проекта обязательную проверку фактов.

    Непрочитанный жанр — не повод требовать проверку: настоящую причину назовут
    гейты, которые смотрят на project.json прицельно. Та же дисциплина, что у
    `genre_stage_problem`.
    """
    try:
        project = load_project(Path(project_dir) / "project.json")
        if knowledge_dir is None:
            knowledge_dir = Path(__file__).resolve().parents[3] / "knowledge"
        card = project.genre_card(knowledge_dir)
    except (ProjectError, GenreError, OSError, ValueError):
        return False
    return card.get("fact_check") == "required"


# --- проход 1: утверждения ------------------------------------------------

CLAIMS_TASK = (
    "## Проход 1 из 2: назови утверждения\n\n"
    "Сейчас первый проход. Выпиши проверяемые утверждения сценария блоками "
    "`=== CLAIM === … === END CLAIM ===`, по одному на утверждение, с полями "
    "`утверждение:` и `запрос:` — каждое одной строкой.\n\n"
    "Файлов в этом проходе не пиши: их ждут во втором проходе, когда будет "
    "что проверять.")


def parse_claims(answer: str) -> list[Claim]:
    """Утверждения из ответа первого прохода.

    Пустой список — законный ответ (в сценарии нет проверяемых фактов), поэтому
    исключения здесь нет. А вот блок без одного из полей — ошибка формата:
    утверждение без запроса нечем проверять, и молча его пропустить значит
    выдать непроверенное за проверенное.
    """
    claims: list[Claim] = []
    for block in _CLAIM_BLOCK.finditer(answer or ""):
        fields = {m.group(1).lower(): m.group("value")
                  for m in _FIELD.finditer(block.group("body"))}
        text = (fields.get("утверждение") or "").strip()
        query = (fields.get("запрос") or "").strip()
        if not text or not query:
            raise FactCheckError(
                "в блоке CLAIM нет поля 'утверждение' или 'запрос': "
                + block.group("body").strip()[:TAIL_CHARS])
        claims.append(Claim(text=text, query=query))
    return claims


# --- поиск ----------------------------------------------------------------

def gather(claims: list[Claim], provider, *, log=print) -> list[Claim]:
    """Найти источники по каждому утверждению. Сорванный поиск — не молчание.

    Провал одного запроса не роняет проверку целиком: остальные утверждения
    проверить всё ещё можно, а по этому проверяющий увидит причину и вынесет
    «не проверить». Промолчать здесь значило бы выдать сетевую ошибку за
    отсутствие подтверждений.
    """
    for i, claim in enumerate(claims):
        try:
            claim.sources = provider.search(claim.query)
        except ProviderError as e:
            claim.sources = []
            claim.error = str(e)
        log(f"  [{i + 1}/{len(claims)}] {claim.query} — "
            + (f"ошибка поиска: {claim.error}" if claim.error
               else f"{len(claim.sources)} источник(ов)"))
    return claims


# --- проход 2: вердикт ----------------------------------------------------

@lru_cache(maxsize=1)
def _suffixes() -> PublicSuffixList:
    # Локальная копия списка в пакете. Поддомены одного сайта считаются вместе.
    return PublicSuffixList(accept_unknown=False, only_icann=True)


def _domain(url: str) -> str | None:
    if any(c.isspace() or c == "\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.port == 0):
            return None
        host = parts.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
    except ValueError:
        return None
    if not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        return None
    return _suffixes().privatesuffix(host)


def _evidence_problem(body: str, count: int, claims: list[Claim] | None = None) -> str | None:
    """Минимум проверяемых ссылок для каждого факта. Смысл проверяет модель."""
    if type(count) is not int or count < 1:
        return "нет проверенных утверждений и источников"
    blocks = _SOURCES.findall(body)
    indexed = dict(blocks)
    if len(blocks) != count or len(indexed) != count:
        return "для каждого утверждения нужен отдельный блок источников SOURCES"
    for i in range(1, count + 1):
        found = claims[i - 1].sources if claims is not None else None
        allowed = {r["url"] for r in found} if found is not None else None
        domains, origins = set(), set()
        for line in indexed.get(str(i), "").splitlines():
            url, _, origin = line.partition("|")
            url = url.strip()
            origin = " ".join(re.findall(r"\w+", origin.casefold()))
            if not origin or (allowed is not None and url not in allowed):
                continue
            domain = _domain(url)
            if domain and domain not in domains and origin not in origins:
                domains.add(domain)
                origins.add(origin)
        if len(domains) < MIN_SOURCES:
            return (f"утверждение {i} — источников с разными доменами и "
                    f"первоисточниками {len(domains)} из {MIN_SOURCES}")
    return None


def verdict_task(claims: list[Claim], *, searched: bool) -> str:
    """Задание второго прохода: утверждения и то, что по ним известно."""
    parts = ["## Проход 2 из 2: вердикт", ""]
    if not claims:
        parts.append(
            "В первом проходе проверяемых утверждений не нашлось. "
            "Верни failed и объясни это в отчёте.")
        return "\n".join(parts)

    parts.append(
        "Ниже утверждения из первого прохода." + (
            " По каждому приложены выдержки из найденного — работай по ним и "
            "не считай источниками пересказы одного и того же."
            if searched else
            " Выдержек нет: ищи сам своими инструментами, по одному запросу на "
            "утверждение, и не сокращай список."))
    parts.append("")

    parts.append(
        "Внутри отчёта дай по блоку === SOURCES: N === … === END SOURCES === "
        "на каждый номер из списка ниже. В каждой строке URL | первоисточник. "
        f"Для passed нужно минимум {MIN_SOURCES} разных доменов и независимых "
        "первоисточников на каждое утверждение." +
        (" Копируй точные URL из выдачи именно этого утверждения." if searched else ""))
    for i, claim in enumerate(claims, 1):
        parts.append(f"### Утверждение {i}\n")
        parts.append(claim.text)
        parts.append(f"\nПоисковый запрос: `{claim.query}`")
        if claim.sources is None:
            parts.append(
                "\nПоиск по этому утверждению НЕ проводился. Своими "
                "инструментами проверить его, если умеешь; иначе вердикт — "
                "«не проверить».")
        elif claim.error:
            parts.append(f"\nПоиск сорвался: {claim.error}")
        elif not claim.sources:
            parts.append("\nПоиск не дал ни одного результата.")
        else:
            parts.append("")
            for src in claim.sources:
                title = src.get("title") or src["url"]
                parts.append(f"- **{title}** — {src['url']}\n"
                             f"  > {(src.get('snippet') or '').strip()}")
        parts.append("")
    return "\n".join(parts)


def parse_verdict(answer: str) -> str:
    """Вердикт серии из ответа второго прохода.

    Отсутствие вердикта — ошибка, а не «наверное failed» и тем более не
    «наверное passed»: гадать за проверяющего значит подписывать справку,
    которую он не выдавал.
    """
    match = _VERDICT.search(answer or "")
    if not match:
        raise FactCheckError(
            "в ответе нет строки '=== VERDICT: passed ===' или "
            "'=== VERDICT: failed ==='; " + _tail(answer))
    return match.group("value").lower()


# --- правки сценария ------------------------------------------------------

@dataclass
class Fix:
    """Одна точечная правка сценария: что было и чем это заменить."""
    old: str
    new: str


def parse_fixes(answer: str) -> list[Fix]:
    """Правки из ответа проверяющего. Пустой список — правок не понадобилось.

    Блок без одной из половин — ошибка формата: применить нечего, а пропустить
    молча значит выдать неисправленный факт за исправленный.
    """
    fixes: list[Fix] = []
    for block in _FIX_BLOCK.finditer(answer or ""):
        halves = _FIX_HALVES.search(block.group("body"))
        if not halves:
            raise FactCheckError(
                "в блоке FIX нет половин '--- было ---' и '--- стало ---': "
                + block.group("body").strip()[:TAIL_CHARS])
        fixes.append(Fix(old=halves.group("old"), new=halves.group("new")))
    return fixes


def apply_fixes(project_dir: Path | str, episode: str,
                fixes: list[Fix]) -> int:
    """Применить правки к сценарию. Возвращает число применённых.

    Замена ТОЧНАЯ и однозначная: фрагмент обязан встречаться в сценарии ровно
    один раз. Не найден — отказ с самим фрагментом (гадать, что имелось в виду,
    значит править не то); найден дважды — тоже отказ: какой из двух правят,
    неизвестно, а «первый попавшийся» однажды испортит соседний факт.

    Frontmatter не трогаем вовсе — там живёт `characters`, состав серии.
    """
    project_dir = Path(project_dir)
    if not fixes:
        return 0
    path = project_dir / script_rel(episode)
    try:
        art = load_artifact(path)
    except (ArtifactError, OSError) as e:
        raise FactCheckError(f"сценарий не читается: {e}") from None

    art.body = _corrected_body(art.body, fixes)
    save_artifact(art)
    return len(fixes)


def _corrected_body(body: str, fixes: list[Fix]) -> str:
    for fix in fixes:
        old = fix.old.strip("\n")
        found = body.count(old)
        if found == 0:
            raise FactCheckError(
                "правка не применена: в сценарии нет такого фрагмента — "
                + old[:TAIL_CHARS])
        if found > 1:
            raise FactCheckError(
                f"правка неоднозначна: фрагмент встречается {found} раза, "
                "непонятно, какой править — " + old[:TAIL_CHARS])
        body = body.replace(old, fix.new.strip("\n"), 1)

    return body


# --- запись результата ----------------------------------------------------

def report_rel(episode: str) -> str:
    return f"episodes/{episode}/{REPORT_NAME}"


def script_rel(episode: str) -> str:
    return f"episodes/{episode}/script.md"


def stamp_report(project_dir: Path | str, episode: str, *, verdict: str,
                 claims: int, engine: str, model: str | None, reason: str = "") -> str:
    """Проставить в отчёт машинные поля: вердикт и хеш проверенного сценария.

    Хеш обязателен: без него отчёт остаётся годным после правки сценария, и
    «проверено» относилось бы к тексту, которого больше нет. Ту же дисциплину
    несёт `content_sha` у одобренных артефактов.

    Поля ставит КОД, а не модель: справку о прохождении проверки не выдаёт себе
    сам проверяемый.
    """
    project_dir = Path(project_dir)
    if verdict not in VERDICTS:
        raise FactCheckError(f"неизвестный вердикт {verdict!r}; ждали {VERDICTS}")

    path = project_dir / report_rel(episode)
    try:
        art = load_artifact(path)
    except (ArtifactError, OSError) as e:
        raise FactCheckError(f"отчёт проверки не читается: {e}") from None

    script = project_dir / script_rel(episode)
    try:
        script_sha = load_artifact(script).sha
    except (ArtifactError, OSError) as e:
        raise FactCheckError(f"сценарий не читается: {e}") from None

    _stamp(art, script_sha, verdict, claims, engine, model, reason)
    save_artifact(art)
    return script_sha


def _stamp(art: Artifact, script_sha: str, verdict: str, claims: int, engine: str, model: str | None,
           reason: str) -> None:
    art.meta = {"kind": "fact-check", "status": "draft", "verdict": verdict,
                "script_sha": script_sha, "claims": claims, "engine": engine,
                "model": model or "", "evidence_sha": art.sha}
    if reason:
        art.meta["reason"] = reason
    art.meta["checked_at"] = dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds")


def _script_context_sha(script: Artifact) -> str:
    mechanical = {*text_stages._APPROVAL_FIELDS, "status"}
    author_data = {key: value for key, value in script.meta.items() if key not in mechanical}
    return hashlib.sha256(json.dumps(author_data, ensure_ascii=False, sort_keys=True,
                                     default=str).encode("utf-8")).hexdigest()


def _commit_report(project_dir: Path, episode: str, expected: dict, original: Artifact, fixes: list[Fix],
                   report: Artifact, *, run_id: str | None) -> None:
    from factory.manifest import Manifest, ManifestError
    from factory.production import stage_text_files

    with TemporaryDirectory() as temp:
        changes = {}
        for art in ([original, report] if fixes else [report]):
            staging = Path(temp) / art.path.name
            save_artifact(replace(art, path=staging))
            changes[art.path] = staging.read_bytes()
        try:
            with Manifest(project_dir / "manifest.json").edit() as live:
                text_stages.check_stage_versions(project_dir, expected)
                if run_id is not None:
                    stage_text_files(live, run_id, changes, episode=episode, stage=STAGE_ID)
                else:
                    for target, payload in changes.items():
                        old_sha = expected[target.relative_to(project_dir).as_posix()]
                        live.stage_file(target, payload, expected_previous_sha=old_sha)
        except (ManifestError, OSError, text_stages.StageError) as exc:
            raise FactCheckError(str(exc)) from exc


def report_problem(project_dir: Path | str, episode: str) -> str | None:
    """Что не так с проверкой фактов этой серии; None — проверка пройдена.

    ЕДИНСТВЕННЫЙ источник вердикта о проверке: его читают `factory.py approve`,
    гейты этапов и панель. Заводить копию нельзя — три команды с тремя мнениями
    об одном состоянии проекта это уже пройденная болезнь (D-3).

    Здесь только СОСТОЯНИЕ, без «что делать»: у терминала и у панели разные
    лекарства от одной болезни. Панель ставит рядом кнопку, CLI печатает
    команду (`factory.py approve`), и совет из терминала посреди панели читался
    бы как «иди в другое место» — при том что кнопка рядом.
    """
    project_dir = Path(project_dir)
    rel = report_rel(episode)
    path = project_dir / rel
    if not path.exists():
        return f"{rel}: проверки фактов не было"
    try:
        art = load_artifact(path)
    except (ArtifactError, OSError) as e:
        return f"{rel}: отчёт проверки не читается — {e}"

    verdict = art.meta.get("verdict")
    if verdict != "passed":
        reason = art.meta.get("reason") or "проверь факты заново"
        return (f"{rel}: проверка фактов не пройдена (verdict: "
                f"{verdict or 'нет поля'}) — {reason}")

    script = project_dir / script_rel(episode)
    try:
        current = load_artifact(script)
    except (ArtifactError, OSError) as e:
        return f"{script_rel(episode)}: не читается — {e}"
    context_sha = art.meta.get("script_context_sha")
    if art.meta.get("script_sha") != current.sha or (context_sha and context_sha != _script_context_sha(current)):
        return (f"{rel}: проверка относится к другой версии сценария — "
                "сценарий правили после неё, проверь заново")
    if art.meta.get("evidence_sha") != art.sha:
        return f"{rel}: отчёт изменён или создан без проверки источников, проверь заново"
    problem = _evidence_problem(art.body, art.meta.get("claims"))
    if problem:
        return f"{rel}: {problem}"
    return None


# Ссылки из отчёта. Их пишет ПРОВЕРЯЮЩИЙ, то есть модель, поэтому наружу уходят
# только http(s): `javascript:` в разметке панели — не источник, а способ
# выполнить чужой код в окне, у которого есть доступ ко всем проектам.
_LINK = re.compile(r"https?://[^\s)>\]\"']+")


def report_sources(project_dir: Path | str, episode: str) -> list[str]:
    """Ссылки, найденные в отчёте проверки, по одной и без повторов.

    Для показа в панели включаем также ссылки из старых отчётов.
    """
    try:
        body = load_artifact(Path(project_dir) / report_rel(episode)).body
    except (ArtifactError, OSError):
        return []
    found: list[str] = []
    for url in _LINK.findall(body):
        url = url.rstrip(".,;:")
        if url not in found:
            found.append(url)
    return found


def report_state(project_dir: Path | str, episode: str) -> dict:
    """Всё о проверке этой серии одним словарём — для панели.

    Вердикт берётся у `report_problem`, а не считается заново: панель обязана
    говорить ровно то, что скажет `approve`, отказываясь одобрять сценарий.
    """
    project_dir = Path(project_dir)
    path = project_dir / report_rel(episode)
    problem = report_problem(project_dir, episode)
    meta: dict = {}
    if path.exists():
        try:
            meta = load_artifact(path).meta or {}
        except (ArtifactError, OSError):
            meta = {}
    return {
        "exists": path.exists(),
        "passed": problem is None,
        "problem": problem or "",
        "verdict": meta.get("verdict") or "",
        "claims": meta.get("claims"),
        "checked_at": meta.get("checked_at") or "",
        "engine": meta.get("engine") or "",
        "model": meta.get("model") or "",
        "report": report_rel(episode),
        "sources": report_sources(project_dir, episode),
    }


# --- оркестровка ----------------------------------------------------------

def run(project_dir: Path | str, repo_root: Path | str, episode: str, *,
        engine: TextEngine, model: str | None = None, effort: str | None = None,
        search=None, log=print, run_id: str | None = None) -> dict:
    """Провести проверку целиком: два прохода, поиск между ними, запись.

    Один вход для CLI и для панели: методика проверки не должна зависеть от
    того, откуда её позвали.
    """
    if not is_safe_name(episode):
        raise FactCheckError(f"недопустимое имя серии: {episode!r}")
    project_dir = Path(project_dir)

    # Гейт стоит ЗДЕСЬ, а не в точках входа: путей запуска два (CLI и панель), и
    # проверка, скопированная в оба, однажды достанется только одному. Так уже
    # было: гейт `_fact_check_stage_problems` существовал с самого начала, но
    # звали его только `factory.py check` — а панель пускала проверку на серию
    # без сценария, и проверяющий честно отказывался выносить вердикт по
    # пустоте. Человек читал это как поломку движка.
    from factory.preprod import fact_check_input_problems

    blockers = fact_check_input_problems(project_dir, episode)
    if blockers:
        raise FactCheckBlocked("; ".join(blockers))
    versioned = load_project(project_dir / "project.json").schema_version == 2
    expected = text_stages.stage_versions(project_dir, STAGE_ID, episode) if versioned else None

    def check_inputs() -> None:
        try:
            if expected is not None:
                text_stages.check_stage_versions(project_dir, expected)
            if run_id is not None:
                from factory.production import check_text_stage

                check_text_stage(project_dir, run_id, STAGE_ID, episode)
        except (OSError, ValueError) as exc:
            raise FactCheckBlocked(str(exc)) from exc

    check_inputs()

    # Готовый провайдер поиска в аргументе — сам себе доказательство
    # доступности; спрашивать после этого «а есть ли чем искать» незачем.
    if search is None:
        ok, reason = availability(engine)
        if not ok:
            raise FactCheckError(reason)
        try:
            search = get_search_provider()
        except ProviderError as e:
            # Ключа нет — значит ищет агент. До сюда доходит только тот движок,
            # который это умеет: остальных отбила availability выше.
            log(f"поиск кодом недоступен ({e}); ищет сам агент")
            search = None

    script = project_dir / script_rel(episode)
    original = load_artifact(script)
    original_sha = original.sha

    # --- проход 1
    log("проход 1: какие утверждения проверять")
    try:
        first = text_stages.build_prompt(
            STAGE_ID, project_dir, repo_root, episode=episode, extra=CLAIMS_TASK)
    except text_stages.StageError as e:
        raise FactCheckError(str(e)) from None
    try:
        answer = text_stages.ask(engine, first.system, first.user,
                                 project_dir=project_dir, stage_id=STAGE_ID,
                                 episode=episode, model=model, effort=effort)
    except TextEngineError as e:
        raise FactCheckError(str(e)) from None
    claims = parse_claims(answer)
    if versioned:
        from factory.production import _redact

        for claim in claims:
            claim.query = _redact(claim.query)
    log(f"утверждений: {len(claims)}")

    # --- поиск
    if search is not None and claims:
        check_inputs()
        log(f"поиск через {search.name}")
        gather(claims, search, log=log)

    # --- проход 2
    log("проход 2: вердикт")
    check_inputs()
    try:
        second = text_stages.build_prompt(
            STAGE_ID, project_dir, repo_root, episode=episode,
            extra=verdict_task(claims, searched=search is not None))
    except text_stages.StageError as e:
        raise FactCheckError(str(e)) from None
    try:
        answer = text_stages.ask(engine, second.system, second.user,
                                 project_dir=project_dir, stage_id=STAGE_ID,
                                 episode=episode, model=model, effort=effort)
    except TextEngineError as e:
        raise FactCheckError(str(e)) from None

    verdict = parse_verdict(answer)
    try:
        files = text_stages.parse_files(answer)
    except text_stages.StageError as e:
        raise FactCheckError(str(e)) from None
    rel = report_rel(episode)
    if set(files) != {rel}:
        raise FactCheckError(f"ждали только {rel}, получены файлы: {list(files)}")
    if load_artifact(script).sha != original_sha:
        raise FactCheckError("сценарий изменился во время проверки, проверь заново")
    reason = _evidence_problem(files[rel], len(claims), claims) if verdict == "passed" else None
    if reason:
        verdict = "failed"
        log(reason)

    # Правки идут ПЕРЕД записью отчёта: хеш сценария в отчёте обязан относиться
    # к тексту после правок, иначе «проверено» сразу же устареет.
    fixes = parse_fixes(answer) if verdict == "passed" else []
    if fixes:
        log(f"правок в сценарии: {len(fixes)}")
    if versioned:
        if fixes:
            original.body = _corrected_body(original.body, fixes)
            original.meta["status"] = "draft"
            for key in text_stages._APPROVAL_FIELDS:
                original.meta.pop(key, None)
        script_sha = original.sha
        report = Artifact(project_dir / rel, {}, files[rel])
        _stamp(report, script_sha, verdict, len(claims), engine.name, model, reason or "")
        report.meta["script_context_sha"] = _script_context_sha(original)
        _commit_report(project_dir, episode, expected, original, fixes, report, run_id=run_id)
        written = [script_rel(episode), rel] if fixes else [rel]
    else:
        if fixes:
            apply_fixes(project_dir, episode, fixes)
        try:
            written = text_stages.write_files(
                STAGE_ID, project_dir, {rel: "---\nstatus: draft\n---\n" + files[rel]}, episode=episode)
        except text_stages.StageError as e:
            raise FactCheckError(str(e)) from None
        script_sha = stamp_report(project_dir, episode, verdict=verdict,
                                  claims=len(claims), engine=engine.name, model=model, reason=reason or "")
    return {"verdict": verdict, "claims": len(claims), "written": written,
            "fixes": len(fixes), "script_sha": script_sha, "answer": answer,
            "search": getattr(search, "name", None)}
