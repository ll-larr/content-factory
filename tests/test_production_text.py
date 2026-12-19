"""Текстовые входы, запись версий и публичный журнал v0.2 на заглушках."""

import json
import sys

import pytest
import text_stage

from factory import production
from factory.manifest import Manifest, ManifestConflict
from factory.tasks import TaskRunner
from factory.text import factcheck, stages
from test_factcheck import FIX_CLAIMS_ANSWER, FIX_ANSWER, SCRIPT, FakeEngine, FakeJudge
from test_production_integration import EP, REPO, project, write
from test_takes import _brief


def test_text_result_cannot_overwrite_author_edit_while_engine_works(project, monkeypatch, capsys):
    script = project / "episodes" / EP / "script.md"
    manual = "---\nkind: script\ncharacters: [added-by-author]\n---\n\nТекст автора.\n"
    run = production.start_run(project, EP, mode="full", bypass_permission=False)

    class LateReply:
        label = "Текстовая заглушка"

        def complete(self, system, user, **kwargs):
            script.write_text(manual, encoding="utf-8")
            return (f"=== FILE: episodes/{EP}/script.md ===\n---\nkind: script\ncharacters: []\n---\n"
                    "Ответ модели.\n=== END FILE ===")

    monkeypatch.setattr(text_stage, "pick_engine", lambda name: LateReply())
    args = ["--project", str(project), "--episode", EP, "--stage", "script", "--run-id", run["run_id"]]
    assert text_stage.main(args) == 1
    assert script.read_text(encoding="utf-8") == manual
    assert "изменились" in capsys.readouterr().out
    assert not production.get_run(project, run["run_id"]).get("text_events")


def test_removed_plan_ids_cannot_be_reused_in_a_later_revision(project):
    path = project / "episodes" / EP / "shots.json"
    rel = path.relative_to(project).as_posix()

    def submit(*rows):
        shots = {"episode": EP, "frames": [{"n": number, "id": key, "prompt": prompt}
                                           for number, (key, prompt) in enumerate(rows, 1)]}
        return stages.write_files("storyboard", project, {rel: json.dumps(shots)}, episode=EP)

    submit(("reused", "Old scene"), ("other", "Independent scene"))
    submit(("other", "Revised independent scene"))
    before = path.read_bytes()
    with pytest.raises(stages.StageError, match="повторно использовать удалённый ID"):
        submit(("other", "Independent scene"), ("reused", "Unrelated scene"))
    assert path.read_bytes() == before
    assert Manifest(project / "manifest.json").data["plan_ids"][rel]["frames"] == ["other", "reused"]


def test_stages_do_not_send_nested_settings_or_write_foreign_frontmatter(project, monkeypatch):
    marker = "PRIVATE-VOICE-SECRET-042"
    path = r"C:\private\installed-voices"
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_KEY", marker)
    brief = json.loads((project / "project.json").read_bytes())
    brief["audience"] = {"key": marker, "endpoint": path}
    write(project / "project.json", brief)
    script = project / "episodes" / EP / "script.md"
    script.write_text(f"---\nkind: script\nvoice_profile: {{ key: {marker} }}\n"
                      f"machine: {path}\ncharacters: []\n---\n\nГерой вошёл.\n", encoding="utf-8")
    preview = stages.build_prompt("script", project, REPO, episode=EP)
    assert "Герой вошёл." in preview.user
    assert marker not in preview.user and "voice_profile" not in preview.user and path not in preview.user
    prior = script.read_bytes()
    assert marker.encode() in prior  # Существующие локальные поля хранятся в проекте.
    stages.write_files("script", project, {f"episodes/{EP}/script.md":
                       "---\ncharacters: []\nsource_ref: private.wav\nloras: [new]\n---\n\nНовый сценарий."}, episode=EP)
    after = script.read_text(encoding="utf-8")
    assert "Новый сценарий." in after
    assert "source_ref" not in after and "loras:" not in after


def test_public_task_journal_keeps_status_but_masks_machine_data(monkeypatch):
    secret = "TEST-CONTROL-VALUE-491"
    machine = r"C:\private\voice-service"
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_KEY", secret)
    runner = TaskRunner(heartbeat_seconds=0)
    started = runner.start([sys.executable, "-c", "import sys; print('Готово'); print(sys.argv[1:])", secret, machine])
    assert "cmd" not in started
    runner._reader.join(timeout=10)
    result = runner.current()
    assert result["status"] == "done" and "Готово" in result["lines"]
    shown = json.dumps(result, ensure_ascii=False)
    assert secret not in shown and "private" not in shown


@pytest.fixture
def fact_project(tmp_path, monkeypatch):
    monkeypatch.setattr(factcheck, "availability", lambda **_: (True, ""))
    root = tmp_path / "production"
    write(root / "project.json", _brief(schema_version=2, autonomy="full", genre="educational", type="series"))
    series = root / "episodes" / EP
    series.mkdir(parents=True)
    (series / "script.md").write_text(SCRIPT.replace("1969", "1970"), encoding="utf-8")
    return root


def test_factcheck_detects_late_frontmatter_edits_even_when_text_is_identical(fact_project):
    series = fact_project / "episodes" / EP
    script = series / "script.md"
    manual = script.read_text(encoding="utf-8").replace("characters: []", "characters: [new-hero]")
    run = production.start_run(fact_project, EP, mode="full")

    class LateFacts(FakeEngine):
        def complete_with_web_search(self, system, user, **kwargs):
            answer = super().complete_with_web_search(system, user, **kwargs)
            script.write_text(manual, encoding="utf-8")
            return answer

    with pytest.raises(factcheck.FactCheckError, match="изменились"):
        factcheck.run(fact_project, REPO, EP, engine=LateFacts([FIX_CLAIMS_ANSWER], [FIX_ANSWER]),
                      judge=FakeJudge(), run_id=run["run_id"])
    assert script.read_text(encoding="utf-8") == manual
    assert not (series / "fact-check.md").exists()


def test_factcheck_writes_fixed_script_and_stamped_report_atomically(fact_project, monkeypatch):
    series = fact_project / "episodes" / EP
    script = series / "script.md"
    original = script.read_bytes()
    run = production.start_run(fact_project, EP, mode="full")
    stage_file = Manifest.stage_file

    def failed_report(live, path, *args, **kwargs):
        if path.name == "fact-check.md":
            raise ManifestConflict("конфликт отчёта")
        return stage_file(live, path, *args, **kwargs)

    def check():
        return factcheck.run(fact_project, REPO, EP, engine=FakeEngine([FIX_CLAIMS_ANSWER], [FIX_ANSWER]),
                             judge=FakeJudge(), run_id=run["run_id"])

    with monkeypatch.context() as patch:
        patch.setattr(Manifest, "stage_file", failed_report)
        with pytest.raises(factcheck.FactCheckError, match="конфликт отчёта"):
            check()
    assert script.read_bytes() == original
    assert not (series / "fact-check.md").exists()
    assert check()["verdict"] == "passed"
    assert factcheck.report_problem(fact_project, EP) is None
    text = script.read_text(encoding="utf-8")
    assert "1969" in text
    assert len(production.get_run(fact_project, run["run_id"])["text_events"]) == 1
    script.write_text(text.replace("characters: []", "characters: [new-hero]"), encoding="utf-8")
    assert "другой версии" in factcheck.report_problem(fact_project, EP)
