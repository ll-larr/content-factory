"""Автоприёмка опубликованных дублей через обычный манифест и полный прогон."""
import json

import pytest

from factory import preprod, production, run_pipeline, takes
from factory.artifact import body_sha
from factory.manifest import Manifest
from factory.production_plan import build_plan
from test_production_plan import png, units, write
from test_production_run import Stub
from test_takes import _brief


EP = "ep01"
FRAME = f"{EP}/storyboard/one"
OTHER = f"{EP}/storyboard/two"


def approve(path, text, fields=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nstatus: approved\ncontent_sha: {body_sha(text)}\n{fields}---\n{text}", encoding="utf-8")


@pytest.fixture
def pending_project(tmp_path, monkeypatch):
    root = tmp_path / "factory"
    episode = root / "episodes" / EP
    brief = _brief(genre="live_action", episodes=1, schema_version=2, autonomy="full", bypass_permission=True,
                   models={"image": {"provider": "wangp", "model": "local-image"},
                           "video": {"provider": "wangp", "model": "local-video"}}, style="Fog")
    write(root / "project.json", brief)
    write(episode / "shots.json", {"episode": EP, "frames": [{"n": 1, "id": "one", "prompt": "Fog"},
                                                            {"n": 2, "id": "two", "prompt": "Platform"}]})
    write(episode / "audio.json", {})
    for rel in ("bible/idea.md", "bible/season-arc.md", f"episodes/{EP}/script.md"):
        approve(root / rel, "Станция")
    approve(root / "bible/style-guide.md", "<!-- canonical:style -->Fog<!-- /canonical:style -->")
    (root / "bible" / "craft-notes.md").write_text("Сдержанный темп", encoding="utf-8")
    manifest = Manifest(root / "manifest.json")
    takes.upgrade(manifest)
    image = png(tmp_path / "frame.png")
    adapter = Stub(image)
    monkeypatch.setattr(production, "get_provider", lambda *args: adapter)
    return root, manifest, image, adapter


def generate(root, run_id, item_id=FRAME, episode=EP):
    result = production.execute_unit(root, episode, item_id, run_id)
    assert result["status"] == "published", result
    return result["take"]


def checkpoint(root, item_id=FRAME):
    run_id = production.start_run(root, EP)["run_id"]
    take = generate(root, run_id, item_id)
    production.finish_run(root, run_id)
    return run_id, take


@pytest.mark.parametrize("interrupted", [False, True])
def test_pending_batches_continue_to_render_without_new_submissions(pending_project, monkeypatch, interrupted):
    root, manifest, _, adapter = pending_project
    stage_run = production.start_run(root, EP, mode="full" if interrupted else "checkpoints")
    staged = {item: generate(root, stage_run["run_id"], item) for item in (FRAME, OTHER)}
    if interrupted:
        run = stage_run
    else:
        production.finish_run(root, stage_run["run_id"])
        run = production.start_run(root, EP, mode="full")
    adapter.calls.clear()
    rendered = []

    def render(project, run_id, script, args):
        assert script == "render.py" and run_id == run["run_id"]
        rendered.append(build_plan(project, EP)["assembly"]["status"])

    monkeypatch.setattr(run_pipeline, "_invoke", render)
    monkeypatch.setattr(preprod, "production_render_current", lambda *args: bool(rendered))
    result = run_pipeline.drive(root, run["run_id"])

    assert result["status"] == "finished", result
    assert rendered == ["ready"]
    assert adapter.calls == []
    for item, pending in staged.items():
        selected = takes.selected_item(Manifest(manifest.path), item, episode=EP)
        assert selected["take_id"] == pending["take_id"]
        assert selected["reviews"][-1]["actor"] == "auto"
        assert selected["reviews"][-1]["run_id"] == run["run_id"]
        assert selected["reviews"][-1]["mode"] == "full"


def test_uses_latest_eligible_without_replacing_current_selection(pending_project):
    root, manifest, image, _ = pending_project
    _, first = checkpoint(root)
    takes.request_reshoot(Manifest(manifest.path), FRAME)
    _, newest_eligible = checkpoint(root)
    takes.request_reshoot(Manifest(manifest.path), FRAME)
    source_run, cancelled = checkpoint(root)
    production.cancel_attempt(root, EP, FRAME, cancelled["attempt_id"])
    takes.request_reshoot(Manifest(manifest.path), FRAME)
    _, rejected = checkpoint(root)
    takes.decide(Manifest(manifest.path), FRAME, rejected["take_id"], "reject", input_sha=rejected["input_sha"],
                 reason="отклонено", episode=EP)

    _, selected = checkpoint(root, OTHER)
    selected = takes.decide(Manifest(manifest.path), OTHER, selected["take_id"], "accept",
                            input_sha=selected["input_sha"], episode=EP)
    alternative = takes.import_take(Manifest(manifest.path), OTHER, "frame", image,
                                    input_sha=selected["input_sha"], episode=EP)
    run_id = production.start_run(root, EP, mode="full")["run_id"]

    assert production.accept_pending(root, EP, run_id) == ([FRAME], {})
    manifest = Manifest(manifest.path)
    assert takes.selected_item(manifest, FRAME, episode=EP)["take_id"] == newest_eligible["take_id"]
    assert takes.selected_item(manifest, OTHER, episode=EP)["take_id"] == selected["take_id"]
    assert {take["take_id"] for take in takes.list_candidates(manifest, FRAME)} == {
        first["take_id"], cancelled["take_id"]}
    assert [take["take_id"] for take in takes.list_candidates(manifest, OTHER)] == [alternative["take_id"]]
    assert production.get_run(root, source_run)["reservations"][0]["status"] == "published"
    assert production.accept_pending(root, EP, run_id) == ([], {})


def test_imported_take_can_be_accepted_with_matching_inputs(pending_project):
    root, manifest, image, _ = pending_project
    target = units(build_plan(root, EP))[FRAME]
    pending = takes.import_take(manifest, FRAME, "frame", image, input_sha=target["input_sha"], episode=EP)
    run_id = production.start_run(root, EP, mode="full")["run_id"]

    assert production.accept_pending(root, EP, run_id) == ([FRAME], {})
    assert takes.selected_item(Manifest(manifest.path), FRAME, episode=EP)["take_id"] == pending["take_id"]


def test_shared_portrait_from_another_episode_is_not_accepted(pending_project):
    root, manifest, _, _ = pending_project
    other_episode = "ep02"
    portrait = "bible/characters/hero"
    brief = json.loads((root / "project.json").read_bytes())
    write(root / "project.json", {**brief, "episodes": 2})
    approve(root / f"{portrait}.md", "<!-- canonical:appearance -->Blue hat<!-- /canonical:appearance -->",
            "name: Герой\n")
    for episode in (EP, other_episode):
        directory = root / "episodes" / episode
        approve(directory / "script.md", "Станция", "characters: [hero]\n")
        write(directory / "shots.json", {"episode": episode, "frames": [
            {"n": 1, "id": "one", "prompt": "Fog {{char:hero}}", "characters": ["hero"]}]})
        write(directory / "audio.json", {})
    source_run = production.start_run(root, other_episode)["run_id"]
    candidate = generate(root, source_run, portrait, other_episode)
    production.finish_run(root, source_run)
    run_id = production.start_run(root, EP, mode="full")["run_id"]

    assert units(build_plan(root, EP))[portrait]["candidate_ids"] == [candidate["take_id"]]
    accepted, problems = production.accept_pending(root, EP, run_id)
    assert not accepted and "не относится" in problems[portrait]
    assert takes.selected_item(Manifest(manifest.path), portrait, episode=EP) is None


def test_plain_full_leaves_candidate_and_changed_plan_cannot_accept(pending_project):
    root, manifest, _, _ = pending_project
    checkpoint(root)
    ordinary = production.start_run(root, EP, mode="full", bypass_permission=False)
    result = run_pipeline.drive(root, ordinary["run_id"])
    assert result["status"] == "stopped" and "приёмки" in result["reason"]
    bypass = production.start_run(root, EP, mode="full")
    shots = root / "episodes" / EP / "shots.json"
    shots.write_text(shots.read_text(encoding="utf-8").replace('"Fog"', '"Rain"'), encoding="utf-8")

    with pytest.raises(production.ProductionConflict, match="авторские входы|версия плана"):
        production.accept_pending(root, EP, bypass["run_id"])
    assert takes.selected_item(Manifest(manifest.path), FRAME, episode=EP) is None
