"""Фактчек, отчёты и гейты на локальных заглушках Codex и Jev."""

import json
from pathlib import Path

import pytest

from factory import preprod
from factory.artifact import Artifact, load_artifact, save_artifact
from factory.providers import ProviderError
from factory.text import factcheck, stages
from factory.text.engine import TextEngineError

REPO = Path(__file__).resolve().parents[1]
KNOWLEDGE = REPO / "knowledge"
EP = "ep01"
SCRIPT_REL = "episodes/ep01/script.md"
REPORT_REL = "episodes/ep01/fact-check.md"
CLAIM = "Аполлон-11 сел на Луну в 1969 году."
WRONG_CLAIM = CLAIM.replace("1969", "1970")
SCRIPT = f"---\nkind: script\nstatus: draft\ncharacters: []\n---\nДиктор: {CLAIM}\n"

URLS = [f"https://{host}/history/apollo11/landing?chapter=2&lang=en" for host in
        ("www.nasa.gov", "www.esa.int", "airandspace.si.edu", "britannica.com", "www.bbc.co.uk")]
EXCERPTS = [
    "Apollo 11 made its historic landing on 20 July 1969.",
    "On July 20, 1969, the first lunar landing was accomplished on Apollo 11.",
    "In 1969 the Apollo 11 crew successfully landed astronauts on the Moon.",
    "The Apollo 11 lunar module landed on the Moon in July 1969.",
    "The Eagle touched down on 20 July 1969 during the Apollo 11 mission.",
]


def evidence(urls=URLS):
    return [{"url": url, "origin": f"Архив {i + 1}", "excerpt": EXCERPTS[i % len(EXCERPTS)]}
            for i, url in enumerate(urls)]


def claims_answer(*texts, chunk=1):
    return json.dumps({"chunk": chunk, "claims": texts}, ensure_ascii=False)


def finding(number=1, original=CLAIM, *, sources=None, fix=None):
    return {"id": number, "original": original, "fix": fix,
            "sources": evidence() if sources is None else sources}


def search_answer(*rows):
    return json.dumps({"claims": rows}, ensure_ascii=False)


CLAIMS_ANSWER = claims_answer(CLAIM)
SEARCH_ANSWER = search_answer(finding())
FIX_CLAIMS_ANSWER = claims_answer(WRONG_CLAIM)
FIX_ANSWER = search_answer(finding(original=WRONG_CLAIM, fix={"old": "1970", "new": "1969"}))


class FakeEngine:
    name = "codex"
    label = "Codex"

    def __init__(self, extracts=(CLAIMS_ANSWER,), searches=(SEARCH_ANSWER,)):
        self.extracts = iter(extracts)
        self.searches = iter(searches)
        self.calls = []

    def _reply(self, kind, answers, system, user, model, effort):
        self.calls.append({"kind": kind, "system": system, "user": user, "model": model, "effort": effort})
        return next(answers)

    def complete(self, system, user, *, model=None, effort=None):
        return self._reply("extract", self.extracts, system, user, model, effort)

    def complete_with_web_search(self, system, user, *, model=None, effort=None):
        return self._reply("search", self.searches, system, user, model, effort)


class FakeJudge:
    model = "jev-test"

    def __init__(self, choices=None):
        self.choices = choices
        self.calls = []

    def available(self):
        return True

    def judge(self, claim, excerpts):
        self.calls.append((claim, list(excerpts)))
        return [{"choice": choice, "confidence": 0.9} for choice in self.choices or ["supports"] * len(excerpts)]


@pytest.fixture
def project(tmp_path):
    pdir = tmp_path / "познавательный"
    (pdir / "bible").mkdir(parents=True)
    (pdir / "episodes" / EP).mkdir(parents=True)
    (pdir / "project.json").write_text(json.dumps({
        "name": "познавательный", "type": "series", "genre": "educational",
        "theme": "космос", "episodes": 1, "episode_duration_sec": 60,
        "language": "ru",
        "models": {"image": {"model": "z_image_turbo"},
                   "video": {"model": "vidu_q2_turbo"}}},
    ensure_ascii=False), encoding="utf-8")
    (pdir / SCRIPT_REL).write_text(SCRIPT, encoding="utf-8")
    (pdir / "bible/craft-notes.md").write_text("не объяснять шутки\n", encoding="utf-8")
    return pdir


@pytest.fixture
def cartoon(project):
    path = project / "project.json"
    card = json.loads(path.read_text(encoding="utf-8"))
    card.pop("genre")
    card.update(type="animated_series", audience="6+")
    path.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    return project


def run_check(project, *, engine=None, judge=None, **options):
    return factcheck.run(project, REPO, EP, engine=engine or FakeEngine(),
                         judge=judge if judge is not None else FakeJudge(),
                         log=lambda *_: None, **options)


def _write_script(project, body):
    script = load_artifact(project / SCRIPT_REL)
    script.body = body
    save_artifact(script)
    return script.path


def _bible(project):
    for rel in ("bible/idea.md", "bible/season-arc.md"):
        save_artifact(Artifact(project / rel, {"status": "draft"}, "текст"))


def _approve(path: Path, body: str) -> None:
    art = Artifact(path, {"status": "approved"}, body)
    art.meta["content_sha"] = art.sha
    save_artifact(art)


# Доступность и входные гейты.

def test_availability_requires_a_jev_key_even_with_codex(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    ok, reason = factcheck.availability(states=[{"name": "codex", "available": True}])
    assert not ok and "TYPESAFE_API_KEY" in reason


def test_availability_requires_codex_even_with_other_engines(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "fixture-jev-key")
    states = [{"name": "claude-code", "available": True}, {"name": "openrouter", "available": True},
              {"name": "codex", "available": False, "reason": "Требуется вход."}]
    ok, reason = factcheck.availability(states=states)
    assert not ok and "Codex" in reason and "Требуется вход." in reason
    states[-1]["available"] = True
    assert factcheck.availability(states=states) == (True, "")


def test_missing_key_blocks_before_codex_calls(project, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    engine = FakeEngine()
    with pytest.raises(factcheck.FactCheckBlocked, match="TYPESAFE_API_KEY"):
        factcheck.run(project, REPO, EP, engine=engine)
    assert engine.calls == []
    assert not (project / REPORT_REL).exists()


def test_a_different_engine_cannot_run_factcheck(project):
    engine = FakeEngine()
    engine.name = "openrouter"
    with pytest.raises(factcheck.FactCheckBlocked, match="Codex"):
        run_check(project, engine=engine)
    assert engine.calls == []


def test_script_and_genre_gate(project):
    engine = FakeEngine()
    (project / SCRIPT_REL).unlink()
    with pytest.raises(factcheck.FactCheckBlocked, match="сначала этап script"):
        run_check(project, engine=engine)
    assert engine.calls == []
    assert any("сначала этап script" in p for p in preprod.stage_problems(project, "factcheck", EP)[0])


def test_run_refuses_a_genre_that_does_not_check_facts(cartoon):
    with pytest.raises(factcheck.FactCheckBlocked, match="не существует у этого жанра"):
        run_check(cartoon)
    assert "не существует у этого жанра" in preprod.stage_problems(cartoon, "factcheck", EP)[0][0]


def test_run_refuses_unsafe_episode_name(project):
    with pytest.raises(factcheck.FactCheckError, match="недопустимое имя"):
        factcheck.run(project, REPO, "../../секреты", engine=FakeEngine(), judge=FakeJudge())


# Codex готовит данные, оценка и запись принадлежат пайплайну.

def test_run_assigns_search_to_codex_and_sends_only_excerpts_and_claim_to_jev(project, monkeypatch):
    _bible(project)
    (project / "bible/idea.md").write_text("секретный замысел автора", encoding="utf-8")
    monkeypatch.setenv("TYPESAFE_API_KEY", "LOCAL-KEY-PRIVATE-0123")
    script = load_artifact(project / SCRIPT_REL)
    script.meta["private_key"] = "LOCAL-KEY-PRIVATE-0123"
    script.body += "\n\nЗаметка автора LOCAL-KEY-PRIVATE-0123. C:\\копия\\секрет.txt"
    save_artifact(script)
    engine, judge = FakeEngine(), FakeJudge()
    result = run_check(project, engine=engine, judge=judge, model="codex-fixture", effort="high")

    assert result["verdict"] == "passed"
    assert result["written"] == [REPORT_REL] and result["fixes"] == 0
    assert [call["kind"] for call in engine.calls] == ["extract", "search"]
    for call in engine.calls:
        for secret in ("секретный замысел", "private_key", "LOCAL-KEY-PRIVATE-0123", "секрет.txt"):
            assert secret not in call["user"]
        assert call["model"] == "codex-fixture" and call["effort"] == "high"
    assert CLAIM in engine.calls[0]["user"] and CLAIM in engine.calls[1]["user"]
    assert "Заметка автора" not in engine.calls[1]["user"]
    assert judge.calls == [(CLAIM, EXCERPTS)]

    report = load_artifact(project / REPORT_REL)
    assert report.meta["verdict"] == "passed"
    assert report.meta["script_sha"] == load_artifact(project / SCRIPT_REL).sha
    assert report.body == result["answer"] and "Jev подтверждает" in report.body
    assert preprod.artifact_state(project, project / REPORT_REL) == "draft"
    state = factcheck.report_state(project, EP)
    assert state["engine"] == "codex" and state["model"] == "codex-fixture"
    assert state["judge"] == "jev" and state["judge_model"] == FakeJudge.model
    assert state["passed"] and state["sources"] == URLS


def test_url_with_key_is_rejected_without_leaking_to_report_or_jev(project, monkeypatch):
    secret = "PRIVATE-KEY-0123"
    monkeypatch.setenv("TYPESAFE_API_KEY", secret)
    sources = evidence()
    sources[0]["url"] += f"&key={secret}"
    judge = FakeJudge()
    result = run_check(project, engine=FakeEngine(searches=[search_answer(finding(sources=sources))]), judge=judge)
    assert result["verdict"] == "failed"
    assert judge.calls == [(CLAIM, EXCERPTS[1:])]
    assert secret not in result["answer"]
    assert "конфиденциальные данные" in result["answer"]
    assert factcheck.report_sources(project, EP) == URLS[1:]


def test_missing_codex_web_search_blocks_before_jev(project):
    class Searchless(FakeEngine):
        def complete_with_web_search(self, *args, **kwargs):
            raise TextEngineError("Codex не подтвердил веб-поиск.")

    judge = FakeJudge()
    with pytest.raises(factcheck.FactCheckError, match="не подтвердил веб-поиск"):
        run_check(project, engine=Searchless(), judge=judge)
    assert judge.calls == []
    assert not (project / REPORT_REL).exists()


def test_sentence_with_pronoun_goes_to_jev_with_literal_context(project):
    context = f"{CLAIM} Она длилась восемь дней."
    _write_script(project, context)
    engine = FakeEngine([claims_answer(context)], [search_answer(finding(original=context))])
    judge = FakeJudge()
    assert run_check(project, engine=engine, judge=judge)["verdict"] == "passed"
    assert judge.calls == [(context, EXCERPTS)]


def test_context_crosses_a_chunk_boundary_without_duplicate_claims(project, monkeypatch):
    filler = "Экран остаётся тёмным, играет музыка." * 3
    context = f"{CLAIM}\n\nОна длилась восемь дней."
    _write_script(project, f"{filler}\n\n{context}")
    monkeypatch.setattr(factcheck, "_CHUNK_CHARS", len(filler) + len(CLAIM) + 4)
    engine = FakeEngine([claims_answer(context, chunk=1), claims_answer(context, chunk=2)], [
        search_answer(finding(original=context))])
    judge = FakeJudge()

    assert run_check(project, engine=engine, judge=judge)["claims"] == 1
    assert judge.calls == [(context, EXCERPTS)]
    first, second = [json.loads(call["user"].partition("\n\n")[2]) for call in engine.calls[:2]]
    assert first["after"] == "Она длилась восемь дней." and CLAIM in second["before"]


def test_chunk_and_search_batch_limits_do_not_skip_claims(project):
    claims = [f"У объекта номер {number} указано в каталоге." for number in range(50)]
    _write_script(project, "\n\n".join(f"{claim}\n{('фон ' * 45)}" for claim in claims))

    class ManyFacts(FakeEngine):
        def complete(self, system, user, **kwargs):
            part = json.loads(user.partition("\n\n")[2])
            self.calls.append(("extract", part["chunk"]))
            return claims_answer(*(claim for claim in claims if claim in part["body"]), chunk=part["chunk"])

        def complete_with_web_search(self, system, user, **kwargs):
            batch = json.loads(user.partition("\n\n")[2])
            self.calls.append(("search", len(batch)))
            return search_answer(*(finding(item["id"], item["original"]) for item in batch))

    engine, judge = ManyFacts(), FakeJudge()
    result = run_check(project, engine=engine, judge=judge)
    assert result["verdict"] == "passed" and result["claims"] == 50
    assert [claim for claim, _ in judge.calls] == claims
    assert len([1 for step, _ in engine.calls if step == "extract"]) > 1
    searches = [size for step, size in engine.calls if step == "search"]
    assert len(searches) > 1 and sum(searches) == 50 and max(searches) < 50


@pytest.mark.parametrize("body", [None, "Шум за кадром."])
def test_a_script_without_facts_cannot_pass(project, body):
    script = _write_script(project, body or "")
    original = script.read_bytes()
    engine, judge = FakeEngine([claims_answer()], []), FakeJudge()
    result = run_check(project, engine=engine, judge=judge)
    assert result["verdict"] == "failed" and result["claims"] == 0
    assert "нет проверяемых утверждений" in result["answer"]
    assert judge.calls == [] and not any(call["kind"] == "search" for call in engine.calls)
    assert script.read_bytes() == original


@pytest.mark.parametrize("invalid", [
    "",
    '{"chunk":1,"claims":[],"claims":[]}',
    '{"chunk":2,"claims":[]}',
    '{"chunk":true,"claims":[]}',
    '{"chunk":1,"claims":["Пересказ вместо точной цитаты."]}',
])
def test_bad_extraction_is_refused_before_search(project, invalid):
    engine, judge = FakeEngine([invalid], []), FakeJudge()
    with pytest.raises(factcheck.FactCheckError):
        run_check(project, engine=engine, judge=judge)
    assert len(engine.calls) == 1 and judge.calls == []
    assert not (project / REPORT_REL).exists()


@pytest.mark.parametrize("invalid", [
    search_answer(),
    search_answer(finding(), finding()),
    search_answer(finding(number=2)),
    search_answer(finding(original="Новая формулировка без привязки к сценарию.")),
    json.dumps({"verdict": "passed", "claims": [finding()]}),
    "=== FILE: episodes/ep01/script.md ===\nпосторонний сценарий\n=== END FILE ===",
])
def test_incomplete_or_forged_codex_result_is_refused_before_jev(project, invalid):
    engine, judge = FakeEngine(searches=[invalid]), FakeJudge()
    with pytest.raises(factcheck.FactCheckError):
        run_check(project, engine=engine, judge=judge)
    assert judge.calls == []
    assert not (project / REPORT_REL).exists()


def test_code_fenced_json_is_supported(project):
    engine = FakeEngine([f"```json\n{CLAIMS_ANSWER}\n```"])
    assert run_check(project, engine=engine)["verdict"] == "passed"


# Только решения Jev о независимых источниках идут в зачёт.

@pytest.mark.parametrize("sources", [
    [],
    [{"url": url, "origin": f"Архив {i + 1}"} for i, url in enumerate(URLS)],
    [{"url": url, "origin": f"Архив {i + 1}", "excerpt": url} for i, url in enumerate(URLS)],
    evidence([f"https://site{i}.bbc.co.uk/story/landing" for i in range(5)]),
    [{**source, "origin": "Официальный  архив!" if i % 2 else "официальный архив"}
     for i, source in enumerate(evidence())],
    [{**source, "excerpt": EXCERPTS[0]} for source in evidence()],
    evidence([*URLS[:4], "https://127.0.0.1/"]),
])
def test_sources_without_independent_excerpts_cannot_pass(project, sources):
    result = run_check(project, engine=FakeEngine(searches=[search_answer(finding(sources=sources))]))
    assert result["verdict"] == "failed"
    assert "первоисточник" in factcheck.report_problem(project, EP)
    assert factcheck.report_state(project, EP)["verdict"] == "failed"


def test_repeated_domain_can_supply_an_alternate_independent_origin(project):
    sources = evidence()
    sources[4]["origin"] = sources[0]["origin"]
    alternate = {"url": "https://www.nasa.gov/archive/another",
                 "origin": "Другой архив", "excerpt": "Apollo 11 reached the lunar surface in 1969."}
    engine = FakeEngine(searches=[search_answer(finding(sources=[*sources, alternate]))])
    result = run_check(project, engine=engine)
    assert result["verdict"] == "passed"
    assert result["answer"].count(" · учтён") == 5


def test_identical_excerpt_is_checked_once_and_copies_do_not_count(project):
    sources = evidence()
    sources[-1]["excerpt"] = sources[0]["excerpt"]
    judge = FakeJudge()
    result = run_check(project, engine=FakeEngine(searches=[search_answer(finding(sources=sources))]), judge=judge)
    assert judge.calls == [(CLAIM, EXCERPTS[:4])]
    assert result["verdict"] == "failed"
    assert "повтор источника" in result["answer"]


def test_jev_marks_an_excerpt_insufficient(project):
    judge = FakeJudge(["supports"] * 4 + ["insufficient"])
    result = run_check(project, judge=judge)
    assert result["verdict"] == "failed"
    assert "4 из 5" in result["answer"] and "недостаточно сведений" in result["answer"]


def test_a_duplicate_domain_and_origin_can_still_contradict(project):
    sources = evidence()
    contradiction = "Apollo 11 lunar landing is dated to a different year in this entry."
    sources.append({**sources[0], "excerpt": contradiction})
    judge = FakeJudge(["supports"] * 5 + ["contradicts"])
    result = run_check(project, engine=FakeEngine(searches=[search_answer(finding(sources=sources))]), judge=judge)
    assert judge.calls == [(CLAIM, [*EXCERPTS, contradiction])]
    assert result["verdict"] == "failed"
    assert "Jev обнаружил противоречие" in factcheck.report_problem(project, EP)
    assert "Jev противоречит" in result["answer"]


def test_a_choice_cannot_be_missing(project):
    judge = FakeJudge(["supports"] * 4)
    with pytest.raises(factcheck.FactCheckError, match="Jev вернул неполный ответ"):
        run_check(project, judge=judge)
    assert not (project / REPORT_REL).exists()


def test_error_from_jev_keeps_existing_artifacts_and_redacts_details(project, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "PRIVATE-KEY-0123")
    run_check(project)
    script = _write_script(project, WRONG_CLAIM)
    original, prior = script.read_bytes(), (project / REPORT_REL).read_bytes()

    class FailedJudge(FakeJudge):
        def judge(self, claim, excerpts):
            raise ProviderError(r"ограничение сервиса PRIVATE-KEY-0123 C:\private\report.txt")

    engine = FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER])
    with pytest.raises(factcheck.FactCheckError, match="ограничение сервиса") as error:
        run_check(project, engine=engine, judge=FailedJudge())
    assert "PRIVATE-KEY-0123" not in str(error.value) and "report.txt" not in str(error.value)
    assert script.read_bytes() == original
    assert (project / REPORT_REL).read_bytes() == prior


# Точечные правки и согласованность файлов.

def test_applies_only_the_literal_fragment_jev_checks_and_preserves_metadata(project):
    script = load_artifact(project / SCRIPT_REL)
    script.body = f"Диктор: {WRONG_CLAIM}\nВторая строка цела."
    script.meta.update(status="approved", characters=["Диктор"], approved_by="author", content_sha=script.sha)
    save_artifact(script)
    engine, judge = FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER]), FakeJudge()
    result = run_check(project, engine=engine, judge=judge)

    assert result["verdict"] == "passed" and result["fixes"] == 1
    assert result["written"] == [SCRIPT_REL, REPORT_REL]
    assert judge.calls == [(CLAIM, EXCERPTS)]
    assert WRONG_CLAIM in result["answer"] and CLAIM in result["answer"]
    fixed = load_artifact(project / SCRIPT_REL)
    assert fixed.body == f"Диктор: {CLAIM}\nВторая строка цела."
    assert fixed.meta == {"kind": "script", "status": "draft", "characters": ["Диктор"]}
    assert factcheck.report_problem(project, EP) is None


def test_one_failed_assertion_prevents_all_fixes(project):
    independent_claim = "Миссия длилась восемь суток."
    script = _write_script(project, f"Диктор: {WRONG_CLAIM}\n{independent_claim}")
    original = script.read_bytes()
    engine = FakeEngine([claims_answer(WRONG_CLAIM, independent_claim)], [
        search_answer(finding(original=WRONG_CLAIM, fix={"old": "1970", "new": "1969"}),
                      finding(2, independent_claim, sources=evidence()[:4]))])
    result = run_check(project, engine=engine)
    assert result["verdict"] == "failed" and result["fixes"] == 0
    assert "Утверждение 2" in factcheck.report_problem(project, EP)
    assert script.read_bytes() == original


@pytest.mark.parametrize("old,new,problem", [
    ("1971", "1969", "1971"),
    ("1970", " ", "без точного"),
    ("1970", "1970", "совпадают"),
])
def test_invalid_proposed_replacement_never_reaches_jev(project, old, new, problem):
    script = _write_script(project, WRONG_CLAIM)
    original = script.read_bytes()
    engine = FakeEngine([FIX_CLAIMS_ANSWER], [search_answer(
        finding(original=WRONG_CLAIM, fix={"old": old, "new": new}))])
    judge = FakeJudge()
    with pytest.raises(factcheck.FactCheckError, match=problem):
        run_check(project, engine=engine, judge=judge)
    assert judge.calls == []
    assert script.read_bytes() == original


def test_ambiguous_source_fragment_is_rejected(project):
    _write_script(project, f"{WRONG_CLAIM}\n{WRONG_CLAIM}")
    with pytest.raises(factcheck.FactCheckError, match="неоднозначно"):
        run_check(project, engine=FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER]))


def test_correction_is_verified_in_every_claim_which_contains_it(project):
    second = f"{WRONG_CLAIM} Миссия длилась восемь суток."
    _write_script(project, second)
    engine = FakeEngine([claims_answer(WRONG_CLAIM, second)], [
        search_answer(finding(original=WRONG_CLAIM, fix={"old": "1970", "new": "1969"}), finding(2, second))])
    judge = FakeJudge()
    assert run_check(project, engine=engine, judge=judge)["verdict"] == "passed"
    assert judge.calls == [(CLAIM, EXCERPTS), (second.replace("1970", "1969"), EXCERPTS)]


def test_author_changes_in_v1_during_jev_are_never_overwritten(project):
    script = _write_script(project, WRONG_CLAIM)
    before = run_check(project, engine=FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER]), judge=FakeJudge(["insufficient"] * 5))
    assert before["verdict"] == "failed"
    prior = (project / REPORT_REL).read_bytes()

    class LateJudge(FakeJudge):
        def judge(self, claim, excerpts):
            art = load_artifact(script)
            art.meta["characters"] = ["Правки автора"]
            save_artifact(art)
            return super().judge(claim, excerpts)

    with pytest.raises(factcheck.FactCheckError, match="изменились"):
        run_check(project, engine=FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER]), judge=LateJudge())
    assert (project / REPORT_REL).read_bytes() == prior
    assert load_artifact(script).body == WRONG_CLAIM
    assert load_artifact(script).meta["characters"] == ["Правки автора"]


# Состояние отчёта, одобрение и панель.

def test_problem_when_check_never_ran(project):
    problem = factcheck.report_problem(project, EP)
    assert "проверки фактов не было" in problem
    assert "python " not in problem and "text_stage" not in problem
    state = factcheck.report_state(project, EP)
    assert state["exists"] is False and state["passed"] is False and state["sources"] == []


@pytest.mark.parametrize("edit", ["body", "frontmatter"])
def test_editing_the_script_invalidates_the_check(project, edit):
    run_check(project)
    script = load_artifact(project / SCRIPT_REL)
    if edit == "body":
        script.body = WRONG_CLAIM
    else:
        script.meta["characters"] = ["Другой диктор"]
    save_artifact(script)
    assert "другой версии сценария" in factcheck.report_problem(project, EP)


def test_edited_report_cannot_permit_approval(project):
    run_check(project)
    path = project / REPORT_REL
    path.write_text(path.read_text(encoding="utf-8").replace(URLS[0], "https://other.org"), encoding="utf-8")
    assert "отчёт изменён" in factcheck.report_problem(project, EP)


def test_failed_report_cannot_be_approved_by_editing_its_verdict(project):
    run_check(project, judge=FakeJudge(["insufficient"] * 5))
    path = project / REPORT_REL
    path.write_text(path.read_text(encoding="utf-8").replace("verdict: failed", "verdict: passed"), encoding="utf-8")
    assert "отчёт изменён" in factcheck.report_problem(project, EP)


def test_legacy_report_remains_visible_but_cannot_permit_approval(project, capsys):
    import factory_cli_entry as fc

    body = ("NASA — https://nasa.gov/a, ESA — (https://esa.int/b).\n"
            "Снова https://nasa.gov/a, javascript:alert(1), data:text/html,x.")
    report = Artifact(project / REPORT_REL,
                      {"verdict": "passed", "script_sha": load_artifact(project / SCRIPT_REL).sha}, body)
    report.meta["evidence_sha"] = report.sha
    save_artifact(report)
    _bible(project)

    state = factcheck.report_state(project, EP)
    assert state["exists"] and state["verdict"] == "passed" and not state["passed"]
    assert "заново" in state["problem"] and "Jev" in state["problem"]
    assert state["sources"] == ["https://nasa.gov/a", "https://esa.int/b"]

    assert fc.main(["approve", "--project", str(project), SCRIPT_REL]) == 3
    assert "Jev" in capsys.readouterr().out


def test_cartoon_never_needs_a_fact_check(cartoon):
    assert preprod.fact_check_problem(cartoon, EP) is None


def test_changing_working_directory_does_not_remove_required_check(project, monkeypatch):
    monkeypatch.chdir(project.parent)
    assert preprod.fact_check_problem(project, EP)


def test_educational_script_stage_lists_the_check_as_its_own_work(project):
    blockers, own_work = preprod.stage_problems(project, "script", EP)
    assert any("проверки фактов не было" in p for p in own_work)
    assert not any("проверки фактов" in p for p in blockers)


def test_storyboard_is_blocked_until_facts_are_checked(project):
    blockers, _ = preprod.stage_problems(project, "storyboard", EP)
    assert any("проверк" in p for p in blockers)


def test_research_comes_before_everything_for_this_genre(project):
    assert preprod.next_stage(project) == ("research", None)


def test_next_stage_waits_for_story_approval(project):
    _approve(project / "research.md", "источники")
    for rel in ("bible/idea.md", "bible/season-arc.md", "bible/style-guide.md"):
        save_artifact(Artifact(project / rel, {"status": "draft"}, "текст"))
    assert preprod.next_stage(project) == ("story", None)


def test_next_stage_prefers_factcheck_over_rewriting_the_script(project, monkeypatch):
    _approve(project / "research.md", "источники")
    monkeypatch.setattr(preprod, "artifact_state",
                        lambda pdir, path: "approved" if "script.md" not in str(path) else "draft")
    assert preprod.next_stage(project) == ("factcheck", EP)


def test_factcheck_gate_opens_after_a_passed_check(project, monkeypatch):
    monkeypatch.setattr(factcheck, "availability", lambda **_: (True, ""))
    run_check(project)
    assert preprod.stage_gate(project, "factcheck", EP) == []


def test_approve_refuses_an_unchecked_educational_script(project, capsys):
    import factory_cli_entry as fc

    _bible(project)
    assert fc.main(["approve", "--project", str(project), SCRIPT_REL]) == 3
    output = capsys.readouterr().out
    assert "факты не проверены" in output and "text_stage" in output
    assert preprod.artifact_state(project, project / SCRIPT_REL) == "draft"


def test_approve_passes_after_a_successful_check(project):
    import factory_cli_entry as fc

    _bible(project)
    run_check(project)
    assert fc.main(["approve", "--project", str(project), SCRIPT_REL]) == 0
    assert preprod.artifact_state(project, project / SCRIPT_REL) == "approved"
    assert factcheck.report_problem(project, EP) is None


def test_approve_of_a_cartoon_script_is_untouched(cartoon):
    import factory_cli_entry as fc

    _bible(cartoon)
    assert fc.main(["approve", "--project", str(cartoon), SCRIPT_REL]) == 0


def test_panel_shows_the_check_only_where_the_genre_demands_it(project, monkeypatch):
    from factory import webapp

    monkeypatch.setattr(factcheck, "availability", lambda **_: (True, ""))
    assert "factcheck" in {s["id"] for s in webapp.text_stages(project, KNOWLEDGE)}


def test_panel_says_why_the_check_is_unavailable(project, monkeypatch):
    from factory import webapp

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(factcheck, "engine_states", lambda: [{"name": "codex", "available": True}])
    row = next(s for s in webapp.text_stages(project, KNOWLEDGE) if s["id"] == "factcheck")
    assert "TYPESAFE_API_KEY" in row["blocked"]


def test_panel_block_absent_for_a_genre_that_does_not_check(cartoon, monkeypatch):
    from factory import webapp

    monkeypatch.chdir(cartoon.parent)
    assert webapp.project_overview(cartoon, KNOWLEDGE)["episodes"][0]["fact_check"] is None
    assert "factcheck" not in {s["id"] for s in webapp.text_stages(cartoon, KNOWLEDGE)}


def test_panel_block_repeats_the_gate_verbatim(project, monkeypatch):
    from factory import webapp

    monkeypatch.chdir(project.parent)
    block = webapp.project_overview(project, KNOWLEDGE)["episodes"][0]["fact_check"]
    assert block["passed"] is False
    assert block["problem"] == factcheck.report_problem(project, EP)


def test_panel_shows_result_and_judge_after_a_passed_check(project):
    from factory import webapp

    run_check(project)
    block = webapp.project_overview(project, KNOWLEDGE)["episodes"][0]["fact_check"]
    assert block["passed"] is True and block["verdict"] == "passed"
    assert block["claims"] == 1 and block["report"] == REPORT_REL
    assert block["judge"] == "jev" and block["judge_model"] == FakeJudge.model


def test_panel_hides_the_button_when_there_is_nothing_to_check(project):
    from factory import webapp

    (project / SCRIPT_REL).unlink()
    block = webapp._fact_check_block(project, EP, KNOWLEDGE)
    assert any("сначала этап script" in b for b in block["blockers"])


def test_panel_offers_the_check_when_the_script_is_written(project):
    from factory import webapp

    block = webapp._fact_check_block(project, EP, KNOWLEDGE)
    assert block["blockers"] == [] and block["passed"] is False


def test_panel_run_refuses_without_a_script(project, monkeypatch):
    from factory import webapp

    (project / SCRIPT_REL).unlink()
    monkeypatch.setattr(webapp.text_engine, "pick_engine", lambda preferred=None: FakeEngine())
    with pytest.raises(webapp.WebappError, match="сначала этап script"):
        webapp.run_text_stage(project, "factcheck", episode=EP, repo_root=REPO)


def test_v1_snapshot_covers_exactly_script_and_report(project):
    snapshot = stages.stage_versions(project, "factcheck", EP)
    assert set(snapshot) == {SCRIPT_REL, REPORT_REL}
    assert len(snapshot[SCRIPT_REL]) == 64 and snapshot[REPORT_REL] is None
