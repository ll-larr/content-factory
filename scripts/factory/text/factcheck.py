"""Codex собирает факты и отрывки, Jev проверяет итоговые формулировки."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
import unicodedata
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList

from factory.artifact import Artifact, ArtifactError, load_artifact, save_artifact
from factory.genres import GenreError
from factory.project import ProjectError, load_project
from factory.providers import ProviderError
from factory.providers.jev import JevProvider
from factory.safety import is_safe_name
from factory.text import stages as text_stages
from factory.text.engine import TextEngine, TextEngineError, engine_states

STAGE_ID = "factcheck"
REPORT_NAME = "fact-check.md"
MIN_SOURCES = 5

_CHUNK_CHARS = 6000
_CONTEXT_CHARS = 800
_SEARCH_BATCH_SIZE = 3
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")
_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\n(.*?)\n[ \t]*```", re.IGNORECASE | re.DOTALL)
_LEGACY_LINK = re.compile(r"https?://[^\s)>\]\"']+")
_REPORT_LINK = re.compile(r"^- <(https?://[^<>\n]+)>", re.MULTILINE | re.IGNORECASE)
_CHOICE_LABELS = {
    "supports": "подтверждает",
    "contradicts": "противоречит",
    "insufficient": "недостаточно сведений",
}


class FactCheckError(ValueError):
    """Проверка сорвалась или пришёл ответ неверного формата."""


class FactCheckBlocked(FactCheckError):
    """Входы или настройки не позволяют запустить проверку."""


@dataclass(frozen=True)
class Fix:
    start: int
    old: str
    new: str

    @property
    def end(self) -> int:
        return self.start + len(self.old)


@dataclass
class Source:
    url: str
    origin: str
    excerpt: str
    domain: str | None = None
    problem: str = ""
    choice: str = ""
    confidence: float | None = None
    counted: bool = False


@dataclass
class Claim:
    number: int
    start: int
    text: str
    final: str = ""
    sources: list[Source] = field(default_factory=list)
    problem: str = ""

    @property
    def end(self) -> int:
        return self.start + len(self.text)


def availability(*, states: list[dict] | None = None) -> tuple[bool, str]:
    """Доступность именно связки Codex и Jev для проверки фактов."""
    judge = JevProvider()
    reasons = []
    if not judge.available():
        reasons.append(judge.unavailable_reason())
    if states is None:
        states = engine_states()
    codex = next((row for row in states if row.get("name") == "codex"), {})
    if not codex.get("available"):
        detail = codex.get("reason")
        reasons.append(f"Для проверки фактов требуется Codex. {detail or 'Настройте Codex CLI.'}")
    return not reasons, " ".join(reasons)


def genre_requires_check(project_dir: Path | str,
                         knowledge_dir: Path | str | None = None) -> bool:
    """Объявил ли жанр проекта обязательную проверку фактов."""
    try:
        project = load_project(Path(project_dir) / "project.json")
        if knowledge_dir is None:
            knowledge_dir = Path(__file__).resolve().parents[3] / "knowledge"
        card = project.genre_card(knowledge_dir)
    except (ProjectError, GenreError, OSError, ValueError):
        return False
    return card.get("fact_check") == "required"


def _chunks(body: str):
    """Все части сценария с границами преимущественно между абзацами."""
    start = 0
    while start < len(body):
        end = min(start + _CHUNK_CHARS, len(body))
        if end < len(body):
            for separator in ("\n\n", "\n", ". ", "? ", "! ", " "):
                boundary = body.rfind(separator, start + _CHUNK_CHARS // 2, end)
                if boundary >= 0:
                    end = boundary + len(separator)
                    break
        yield start, end
        start = end


def _json_reply(answer: str, step: str) -> object:
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate JSON field")
        return fields

    answer = answer.strip()
    fence = _JSON_FENCE.fullmatch(answer)
    if fence:
        answer = fence.group(1)
    try:
        return json.loads(answer, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        problem = "ответ пуст" if not answer else "ожидался один JSON-объект"
        raise FactCheckError(f"Ответ Codex ({step}) не разобран — {problem}.") from None


def _shape(data: object, fields: set[str]) -> bool:
    return isinstance(data, dict) and data.keys() == fields


def _literal(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not _INVALID_TEXT.search(value)


def _locate_claim(body: str, text: str, start: int, end: int) -> int:
    window_start = max(0, start - _CONTEXT_CHARS)
    window_end = min(len(body), end + _CONTEXT_CHARS)
    # Допускаем точный фрагмент с контекстом по обе стороны границы части.
    first = body.find(text, max(window_start, start - len(text) + 1), window_end)
    if first < 0 or first >= end:
        raise FactCheckError("Утверждение Codex не совпадает с фрагментом сценария в этой части.")
    second = body.find(text, first + 1, window_end)
    if 0 <= second < end:
        raise FactCheckError("Утверждение Codex неоднозначно. Нужен более точный фрагмент сценария.")
    return first


def _extract_claims(body: str, ask, *, log) -> list[Claim]:
    from factory.production import _redact

    spans = {}
    chunks = list(_chunks(body))
    for chunk, (start, end) in enumerate(chunks, 1):
        materials = {
            "chunk": chunk,
            "before": _redact(body[max(0, start - _CONTEXT_CHARS):start]),
            "body": _redact(body[start:end]),
            "after": _redact(body[end:end + _CONTEXT_CHARS]),
        }
        step = f"выделение утверждений, часть {chunk} из {len(chunks)}"
        log(f"Codex · {step}")
        user = ("Выполни этап «Выделение утверждений» для этой части сценария.\n\n"
                + json.dumps(materials, ensure_ascii=False))
        data = _json_reply(ask(user), step)
        if (not _shape(data, {"chunk", "claims"}) or type(data["chunk"]) is not int
                or data["chunk"] != chunk or not isinstance(data["claims"], list)):
            raise FactCheckError(f"Ответ Codex ({step}) не содержит списка утверждений этой части.")
        seen = set()
        for text in data["claims"]:
            if not _literal(text) or _redact(text) != text:
                raise FactCheckError(f"Ответ Codex ({step}) содержит недопустимое утверждение.")
            position = _locate_claim(body, text, start, end)
            if (position, text) in seen:
                raise FactCheckError(f"Ответ Codex ({step}) повторяет один и тот же фрагмент.")
            seen.add((position, text))
            spans[position, text] = None
    return [Claim(number, start, text) for number, (start, text) in enumerate(sorted(spans), 1)]


@lru_cache(maxsize=1)
def _suffixes() -> PublicSuffixList:
    return PublicSuffixList(accept_unknown=False, only_icann=True)


def _domain(url: str) -> str | None:
    if any(c.isspace() or ord(c) < 32 or c in "\\<>\"'" for c in url):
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


def _identity(text: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def _source(record: object, step: str) -> Source:
    from factory.production import _redact

    fields = {"url", "origin", "excerpt"}
    if (not isinstance(record, dict) or record.keys() - fields
            or any(not isinstance(value, str) for value in record.values())):
        raise FactCheckError(f"Ответ Codex ({step}) содержит некорректную запись источника.")
    source = Source(**{key: _redact(record[key]).strip() if _literal(record.get(key)) else ""
                       for key in fields})
    source.domain = _domain(source.url)
    if any(_redact(value) != value for value in record.values()):
        source.problem = "в записи обнаружены конфиденциальные данные"
    elif not source.domain:
        source.problem = "нет допустимого адреса публикации"
    elif not _identity(source.origin):
        source.problem = "не указан первоисточник сведений"
    elif not _identity(_LEGACY_LINK.sub("", source.excerpt)):
        source.problem = "нет дословного отрывка из публикации"
    return source


def _fix(claim: Claim, record: object, step: str) -> Fix | None:
    from factory.production import _redact

    if record is None:
        return None
    if (not _shape(record, {"old", "new"}) or
            not all(_literal(value) and _redact(value) == value for value in record.values())):
        raise FactCheckError(f"Ответ Codex ({step}) содержит правку без точного «было» или «стало».")
    old, new = record["old"], record["new"]
    offset = claim.text.find(old)
    if offset < 0:
        raise FactCheckError(f"Утверждение {claim.number} — фрагмента «{old[:160]}» нет в исходном тексте.")
    if claim.text.find(old, offset + 1) >= 0:
        raise FactCheckError(f"Утверждение {claim.number} — правка «{old[:160]}» неоднозначна внутри фрагмента.")
    if old == new:
        raise FactCheckError(f"Утверждение {claim.number} — «было» и «стало» совпадают.")
    return Fix(claim.start + offset, old, new)


def _gather_sources(claims: list[Claim], search, *, log) -> list[Fix]:
    fixes = []
    for offset in range(0, len(claims), _SEARCH_BATCH_SIZE):
        batch = claims[offset:offset + _SEARCH_BATCH_SIZE]
        step = f"источники к утверждениям {batch[0].number}–{batch[-1].number} из {len(claims)}"
        log(f"Codex · {step}")
        supplied = {claim.number: claim for claim in batch}
        materials = [{"id": claim.number, "original": claim.text} for claim in batch]
        user = (f"Выполни этап «Сбор источников» с помощью встроенного веб-поиска. "
                f"Нужно не менее {MIN_SOURCES} независимых первоисточников на разных доменах "
                "для каждого утверждения.\n\n" + json.dumps(materials, ensure_ascii=False))
        data = _json_reply(search(user), step)
        if not _shape(data, {"claims"}) or not isinstance(data["claims"], list):
            raise FactCheckError(f"Ответ Codex ({step}) не содержит списка утверждений с источниками.")
        for row in data["claims"]:
            if not _shape(row, {"id", "original", "fix", "sources"}) or type(row["id"]) is not int:
                raise FactCheckError(f"Ответ Codex ({step}) содержит неполную запись утверждения.")
            claim = supplied.pop(row["id"], None)
            if claim is None:
                raise FactCheckError(f"Ответ Codex ({step}) содержит повторный или неизвестный номер утверждения.")
            if row["original"] != claim.text:
                raise FactCheckError(f"Утверждение {claim.number} — Codex изменил исходную формулировку.")
            fix = _fix(claim, row["fix"], step)
            if fix:
                fixes.append(fix)
            if not isinstance(row["sources"], list):
                raise FactCheckError(f"Утверждение {claim.number} — ожидался список источников.")
            claim.sources = [_source(source, step) for source in row["sources"]]
        if supplied:
            missing = ", ".join(str(number) for number in supplied)
            raise FactCheckError(f"Ответ Codex ({step}) пропустил утверждения {missing}.")

    fixes = sorted(set(fixes), key=lambda fix: fix.start)
    if any(first.end > second.start for first, second in zip(fixes, fixes[1:])):
        raise FactCheckError("Правки Codex пересекаются в сценарии.")
    return fixes


def _rewrite(text: str, fixes: list[Fix], start: int = 0) -> str:
    for fix in reversed(fixes):
        text = text[:fix.start - start] + fix.new + text[fix.end - start:]
    return text


def _prepare_claims(claims: list[Claim], fixes: list[Fix]) -> None:
    """Сверяем каждое утверждение с тем, что действительно окажется в сценарии."""
    from factory.production import _redact

    for claim in claims:
        relevant = [fix for fix in fixes if fix.start < claim.end and fix.end > claim.start]
        if any(fix.start < claim.start or fix.end > claim.end for fix in relevant):
            raise FactCheckError(f"Правка Codex пересекает границу утверждения {claim.number}.")
        claim.final = _rewrite(claim.text, relevant, claim.start)
        if not _literal(claim.final) or _redact(claim.final) != claim.final:
            raise FactCheckError(f"Итоговая формулировка утверждения {claim.number} недопустима.")


def _count_support(sources: list[Source]) -> int:
    """Найти независимые подтверждения, даже если на домене несколько источников."""
    domains = {}
    origins_by_excerpt = {}
    aliases = {}

    def origin_key(origin):
        while origin in aliases:
            origin = aliases[origin]
        return origin

    for source in sources:
        if source.choice != "supports":
            continue
        origin = _identity(source.origin)
        quoted = _identity(source.excerpt)
        other = origins_by_excerpt.setdefault(quoted, origin)
        if origin_key(origin) != origin_key(other):
            aliases[origin_key(origin)] = origin_key(other)
        domains.setdefault(source.domain, []).append((origin, source))

    matched = {}

    def assign(domain, visited):
        for origin, source in domains[domain]:
            key = origin_key(origin)
            if key in visited:
                continue
            visited.add(key)
            previous = matched.get(key)
            if previous is None or assign(previous.domain, visited):
                matched[key] = source
                return True
        return False

    for domain in domains:
        assign(domain, set())
    for source in matched.values():
        source.counted = True
    return len(matched)


def _judge_claim(claim: Claim, judge) -> None:
    from factory.production import _safe

    eligible = [source for source in claim.sources if not source.problem]
    if eligible:
        excerpts = list(dict.fromkeys(source.excerpt for source in eligible))
        try:
            decisions = judge.judge(claim.final, excerpts)
        except ProviderError as exc:
            raise FactCheckError(f"Jev не завершил проверку утверждения {claim.number}. {_safe(exc)}") from None
        if not isinstance(decisions, list) or len(decisions) != len(excerpts):
            raise FactCheckError(f"Jev вернул неполный ответ для утверждения {claim.number}.")
        by_excerpt = dict(zip(excerpts, decisions))
        for source in eligible:
            decision = by_excerpt[source.excerpt]
            if not isinstance(decision, dict):
                raise FactCheckError(f"Jev вернул неверный формат для утверждения {claim.number}.")
            choice, confidence = decision.get("choice"), decision.get("confidence")
            if (not isinstance(choice, str) or choice not in _CHOICE_LABELS
                    or type(confidence) not in (int, float) or not 0 <= confidence <= 1):
                raise FactCheckError(f"Jev вернул неверное решение по утверждению {claim.number}.")
            source.choice, source.confidence = choice, confidence

    count = _count_support(claim.sources)
    if any(source.choice == "contradicts" for source in claim.sources):
        claim.problem = "Jev обнаружил противоречие итоговой формулировке."
    elif count < MIN_SOURCES:
        claim.problem = (f"Число подтверждающих независимых первоисточников на разных доменах "
                         f"по оценке Jev — {count} из {MIN_SOURCES} необходимых.")


def _markdown(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]|])", r"\\\1", html.escape(text, quote=False))


def _quote(text: str) -> str:
    return "\n".join(f"> {_markdown(line)}" for line in text.splitlines())


def _report(claims: list[Claim], verdict: str, reason: str, fixes: list[Fix]) -> str:
    result = "пройдена" if verdict == "passed" else "не пройдена"
    lines = ["# Проверка фактов", "", f"**Проверка {result}.**",
             "", "Codex собрал источники. Jev оценил каждый допущенный отрывок.",
             f"Утверждений в отчёте — {len(claims)}. Внесено правок — {len(fixes)}.", ""]
    if reason:
        lines.extend([reason, ""])
    for claim in claims:
        lines.extend([f"## Утверждение {claim.number}", ""])
        if claim.text != claim.final:
            lines.extend(["Исходная формулировка", "", _quote(claim.text), "", "Проверенная формулировка", ""])
        lines.extend([_quote(claim.final), "", claim.problem or "Jev подтвердил утверждение.", ""])
        for source in claim.sources:
            address = f"<{source.url}>" if source.domain else "Источник без допустимой ссылки"
            origin = f" · {_markdown(' '.join(source.origin.split()))}" if source.origin else ""
            if source.problem:
                status = f"отклонён, {source.problem}"
            else:
                status = f"Jev {_CHOICE_LABELS[source.choice]} ({source.confidence:.0%})"
                if source.choice == "supports":
                    status += " · учтён" if source.counted else " · повтор источника"
            lines.append(f"- {address}{origin} · {status}")
            if source.excerpt:
                lines.extend(["", "  " + _quote(source.excerpt).replace("\n", "\n  "), ""])
        lines.append("")
    return "\n".join(lines).strip()


def report_rel(episode: str) -> str:
    return f"episodes/{episode}/{REPORT_NAME}"


def script_rel(episode: str) -> str:
    return f"episodes/{episode}/script.md"


def _script_context_sha(script: Artifact) -> str:
    mechanical = {*text_stages._APPROVAL_FIELDS, "status"}
    author_data = {key: value for key, value in script.meta.items() if key not in mechanical}
    return _sha(author_data)


def _sha(data) -> str:
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _report_sha(art: Artifact) -> str:
    fields = ("verdict", "script_sha", "script_context_sha", "claims", "engine",
              "model", "judge", "judge_model", "reason")
    return _sha([art.sha, {key: art.meta.get(key) for key in fields}])


def _stamp(report: Artifact, script: Artifact, *, verdict: str, claims: int,
           model: str | None, judge_model: str, reason: str) -> None:
    report.meta = {
        "kind": "fact-check", "status": "draft", "verdict": verdict,
        "script_sha": script.sha, "script_context_sha": _script_context_sha(script),
        "claims": claims, "engine": "codex", "model": model or "",
        "judge": "jev", "judge_model": judge_model,
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if reason:
        report.meta["reason"] = reason
    report.meta["evidence_sha"] = _report_sha(report)


def _commit_report(project_dir: Path, episode: str, expected: dict, report: Artifact,
                   corrected: Artifact | None, *, run_id: str | None) -> list[str]:
    from factory.manifest import Manifest
    from factory.production import _safe, stage_text_files

    try:
        with TemporaryDirectory() as temp:
            changes = {}
            for art in ([corrected, report] if corrected else [report]):
                staging = Path(temp) / art.path.name
                save_artifact(replace(art, path=staging))
                changes[art.path] = staging.read_bytes()
            with Manifest(project_dir / "manifest.json").edit() as live:
                text_stages.check_stage_versions(project_dir, expected)
                if run_id is not None:
                    stage_text_files(live, run_id, changes, episode=episode, stage=STAGE_ID)
                else:
                    for target, payload in changes.items():
                        old_sha = expected[target.relative_to(project_dir).as_posix()]
                        live.stage_file(target, payload, expected_previous_sha=old_sha)
    except (OSError, ValueError) as exc:
        raise FactCheckError(_safe(exc)) from None
    return [target.relative_to(project_dir).as_posix() for target in changes]


def _uses_jev(report: Artifact) -> bool:
    return (report.meta.get("engine") == "codex" and report.meta.get("judge") == "jev"
            and _literal(report.meta.get("judge_model")))


def _report_problem(report: Artifact, project_dir: Path, episode: str) -> str | None:
    rel = report_rel(episode)
    if not _uses_jev(report):
        return f"{rel}: прежний отчёт без Jev AI. Проверьте факты заново через Codex и Jev AI."
    if report.meta.get("evidence_sha") != _report_sha(report):
        return f"{rel}: отчёт изменён, проверьте факты заново."

    verdict = report.meta.get("verdict")
    if verdict != "passed":
        reason = report.meta.get("reason") or "проверь факты заново"
        return f"{rel}: проверка фактов не пройдена — {reason}"

    count = report.meta.get("claims")
    if type(count) is not int or count < 1:
        return f"{rel}: нет проверенных утверждений."
    try:
        current = load_artifact(project_dir / script_rel(episode))
    except (ValueError, OSError):
        return f"{script_rel(episode)}: сценарий не читается."
    if (report.meta.get("script_sha") != current.sha
            or report.meta.get("script_context_sha") != _script_context_sha(current)):
        return f"{rel}: проверка относится к другой версии сценария, проверьте факты заново."
    return None


def _read_report(project_dir: Path, episode: str) -> tuple[Artifact | None, str]:
    rel = report_rel(episode)
    try:
        return load_artifact(project_dir / rel), ""
    except FileNotFoundError:
        return None, f"{rel}: проверки фактов не было"
    except (ValueError, OSError):
        return None, f"{rel}: отчёт проверки не читается."


def report_problem(project_dir: Path | str, episode: str) -> str | None:
    """Один и тот же гейт проверки для approve, панели и стадий."""
    project_dir = Path(project_dir)
    report, error = _read_report(project_dir, episode)
    return error if report is None else _report_problem(report, project_dir, episode)


def _report_sources(report: Artifact) -> list[str]:
    if _uses_jev(report):
        return list(dict.fromkeys(url for url in _REPORT_LINK.findall(report.body) if _domain(url)))
    return list(dict.fromkeys(url.rstrip(".,;:") for url in _LEGACY_LINK.findall(report.body)))


def report_sources(project_dir: Path | str, episode: str) -> list[str]:
    """Ссылки из отчёта, включая старые отчёты, по одной и без повторов."""
    report, _ = _read_report(Path(project_dir), episode)
    return _report_sources(report) if report else []


def report_state(project_dir: Path | str, episode: str) -> dict:
    project_dir = Path(project_dir)
    path = project_dir / report_rel(episode)
    report, error = _read_report(project_dir, episode)
    problem = error if report is None else _report_problem(report, project_dir, episode)
    meta = report.meta if report else {}
    return {
        "exists": path.exists(),
        "passed": problem is None,
        "problem": problem or "",
        "verdict": meta.get("verdict") or "",
        "claims": meta.get("claims"),
        "checked_at": meta.get("checked_at") or "",
        "engine": meta.get("engine") or "",
        "model": meta.get("model") or "",
        "judge": meta.get("judge") or "",
        "judge_model": meta.get("judge_model") or "",
        "report": report_rel(episode),
        "sources": _report_sources(report) if report else [],
    }


def run(project_dir: Path | str, repo_root: Path | str, episode: str, *,
        engine: TextEngine, model: str | None = None, effort: str | None = None,
        judge=None, log=print, run_id: str | None = None) -> dict:
    """Проверяет сценарий и сохраняет отчёт и подтверждённые правки вместе."""
    from factory.preprod import fact_check_input_problems
    from factory.production import _redact, _safe, check_text_stage

    if not is_safe_name(episode):
        raise FactCheckError(f"недопустимое имя серии: {episode!r}")
    project_dir, repo_root = Path(project_dir).resolve(), Path(repo_root)
    blockers = fact_check_input_problems(project_dir, episode)
    if blockers:
        raise FactCheckBlocked("; ".join(blockers))
    if getattr(engine, "name", None) != "codex":
        raise FactCheckBlocked("Для проверки фактов требуется Codex.")
    judge = JevProvider() if judge is None else judge
    if not judge.available():
        raise FactCheckBlocked(_safe(judge.unavailable_reason()))
    judge_model = judge.model
    if not _literal(judge_model) or _redact(judge_model) != judge_model:
        raise FactCheckBlocked("В настройках Jev отсутствует допустимое название модели.")
    search = getattr(engine, "complete_with_web_search", None)
    if not callable(search):
        raise FactCheckBlocked("Этот движок Codex не предоставляет веб-поиск для проверки фактов.")

    try:
        expected = text_stages.stage_versions(project_dir, STAGE_ID, episode)
        original = load_artifact(project_dir / script_rel(episode))
        project = load_project(project_dir / "project.json")
        skill = text_stages.skill_body(repo_root, text_stages.STAGES[STAGE_ID].skill)
        genre = load_artifact(repo_root / "knowledge" / "genres" / f"{project.genre}.md").body
    except (OSError, ValueError) as exc:
        raise FactCheckError(_safe(exc)) from None
    if run_id is not None and project.schema_version != 2:
        raise FactCheckBlocked("Хранимый текстовый прогон требует проекта версии 0.2.")
    system = _redact(f"{skill}\n\n## Жанр проекта\n\n{genre}")

    def check_inputs() -> None:
        try:
            text_stages.check_stage_versions(project_dir, expected)
            if run_id is not None:
                check_text_stage(project_dir, run_id, STAGE_ID, episode)
        except (OSError, ValueError) as exc:
            raise FactCheckBlocked(_safe(exc)) from None

    def ask(user: str, *, complete=engine.complete) -> str:
        check_inputs()
        try:
            answer = complete(system, user, model=model, effort=effort)
        except TextEngineError as exc:
            raise FactCheckError(_safe(exc)) from None
        if not isinstance(answer, str):
            raise FactCheckError("Codex не вернул текстовый ответ.")
        text_stages._save_answer(project_dir, STAGE_ID, episode, _redact(answer))
        return answer

    check_inputs()
    claims = _extract_claims(original.body, ask, log=log)
    fixes = _gather_sources(claims, lambda user: ask(user, complete=search), log=log)
    _prepare_claims(claims, fixes)
    for claim in claims:
        check_inputs()
        log(f"Jev · утверждение {claim.number} из {len(claims)}")
        _judge_claim(claim, judge)

    reason = next((f"Утверждение {claim.number}. {claim.problem}" for claim in claims if claim.problem), "")
    if not claims:
        reason = "В сценарии нет проверяемых утверждений."
    verdict = "failed" if reason else "passed"
    if reason:
        log(reason)
        fixes = []
    corrected = None
    if fixes:
        meta = {key: value for key, value in original.meta.items() if key not in text_stages._APPROVAL_FIELDS}
        meta["status"] = "draft"
        corrected = replace(original, meta=meta, body=_rewrite(original.body, fixes))
    answer = _report(claims, verdict, reason, fixes)
    report = Artifact(project_dir / report_rel(episode), {}, answer)
    _stamp(report, corrected or original, verdict=verdict, claims=len(claims),
           model=model, judge_model=judge_model, reason=reason)
    written = _commit_report(project_dir, episode, expected, report, corrected, run_id=run_id)
    return {"verdict": verdict, "claims": len(claims), "written": written, "fixes": len(fixes),
            "script_sha": report.meta["script_sha"], "answer": answer, "engine": "codex",
            "model": model, "judge": "jev", "judge_model": judge_model}
