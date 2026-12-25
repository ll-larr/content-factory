"""История медиа, конкурентная запись и обратная совместимость на локальных файлах."""
import hashlib
import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

import review
from factory import takes
from factory.ffmpeg_tools import run_ffmpeg
from factory.manifest import Manifest, ManifestConflict
from factory.production_plan import build_plan, current_input_sha
from factory.project import load_project

ITEM = "ep01/segments/001"
FRAME = "ep01/storyboard/intro"


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _brief(**settings):
    return {"name": "Тест", "type": "animated_series", "theme": "Сцена", "language": "ru",
            "episodes": 2, "episode_duration_sec": 5, "audience": "all",
            "models": {"image": "nano_banana_flash", "video": "kling3_0"}, **settings}


def _recorded(manifest):
    return Manifest(manifest.path).data["units"]


def test_ac06_bad_or_rejected_result_keeps_previous_file_and_copy_can_retry(tmp_path, make_clip, monkeypatch):
    manifest = Manifest(tmp_path / "project" / "manifest.json")
    first = make_clip(tmp_path / "first.mp4", 1)
    second = make_clip(tmp_path / "second.mp4", 1.5)
    candidate = takes.import_take(manifest, ITEM, "segment", first, input_sha="one")
    chosen = takes.decide(manifest, ITEM, candidate["take_id"], "accept", input_sha="one")
    previous_sha = _digest(chosen["file"])

    takes.request_reshoot(manifest, ITEM, reason="Новая мимика")
    attempt = takes.begin_attempt(manifest, ITEM, "segment", "one", {
        "provider": "stub", "model": "video", "version": "rev1", "estimate": 2.5,
        "media_constraints": {"min_duration_s": 1.4, "max_duration_s": 1.6},
    })
    takes.record_attempt(manifest, ITEM, attempt, status="running", external_id="job-1",
                         credits_spent=2.5)
    cropped = tmp_path / "cropped.mp4"
    cropped.write_bytes(second.read_bytes()[:second.stat().st_size // 2])
    with pytest.raises(takes.TakeError, match="не опубликован"):
        takes.publish(manifest, ITEM, attempt, cropped, input_sha="one")
    assert takes.list_candidates(Manifest(manifest.path), ITEM) == []
    assert takes.active_attempt(Manifest(manifest.path), ITEM)["status"] == "copy_failed"

    copy = takes.shutil.copyfile

    def short_copy(source, destination):
        if Path(destination).name == "media.mp4":
            Path(destination).write_bytes(Path(source).read_bytes()[:31])
        else:
            copy(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(takes.shutil, "copyfile", short_copy)
        with pytest.raises(takes.TakeError, match="копия не совпадает"):
            takes.publish(manifest, ITEM, attempt, second, input_sha="one")
    with pytest.raises(takes.TakeConflict, match="незавершённая попытка"):
        takes.begin_attempt(Manifest(manifest.path), ITEM, "segment", "one", {})

    with pytest.raises(takes.TakeError, match="длительность"):
        takes.publish(manifest, ITEM, attempt, first, input_sha="one")
    reopened = Manifest(manifest.path)
    assert _digest(takes.selected_item(reopened, ITEM)["file"]) == previous_sha
    result = takes.publish(reopened, ITEM, attempt, second, input_sha="one")
    assert result["properties"]["fps"] == 8
    assert result["properties"]["nb_frames"] == 12
    assert takes.publish(reopened, ITEM, attempt, second, input_sha="one") == result

    takes.decide(reopened, ITEM, result["take_id"], "reject", input_sha="one", reason="мимика")
    saved = Manifest(manifest.path)
    assert takes.selected_item(saved, ITEM)["take_id"] == chosen["take_id"]
    assert _digest(takes.selected_item(saved, ITEM)["file"]) == previous_sha
    history = takes.item_history(saved, ITEM)
    assert len(history["attempts"]) == 2  # импорт и один заказ с повторным копированием
    assert history["attempts"][-1]["external_id"] == "job-1"
    assert len(history["attempts"][-1]["errors"]) == 3
    assert history["takes"][-1]["reviews"][-1]["reason"] == "мимика"
    assert _digest(result["file"]) == _digest(second)
    assert saved.credits_total() == 2.5


def _reserve(path, gate, results):
    manifest = Manifest(path)
    gate.wait(timeout=15)
    try:
        results.put(("reserved", takes.begin_attempt(manifest, ITEM, "segment", "same", {})))
    except ManifestConflict:
        results.put(("conflict", None))


def test_ac15_two_processes_reserve_one_attempt(tmp_path):
    path = tmp_path / "manifest.json"
    ctx = multiprocessing.get_context("spawn")
    gate, results = ctx.Barrier(2), ctx.Queue()
    peers = [ctx.Process(target=_reserve, args=(path, gate, results)) for _ in range(2)]
    for peer in peers:
        peer.start()
    try:
        outcomes = [results.get(timeout=20) for _ in peers]
        assert sorted(state for state, _ in outcomes) == ["conflict", "reserved"]
    finally:
        for peer in peers:
            peer.join(5)
            if peer.is_alive():
                peer.terminate()
                peer.join(5)
    assert all(peer.exitcode == 0 for peer in peers)
    assert len(_recorded(Manifest(path))[ITEM]["attempts"]) == 1


def test_ac15_edited_input_blocks_new_order_and_late_result_cannot_replace(tmp_path, make_jpeg):
    root = tmp_path / "project"
    _json(root / "project.json", _brief(schema_version=2))
    shots = root / "episodes/ep01/shots.json"
    _json(shots, {"episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "original"}]})
    source = make_jpeg(tmp_path / "image.jpg")
    manifest = Manifest(root / "manifest.json")

    first_plan = build_plan(root, "ep01")
    old_input = current_input_sha(root, "ep01", FRAME)
    assert old_input
    first = takes.import_take(manifest, FRAME, "frame", source, input_sha=old_input)
    takes.decide(manifest, FRAME, first["take_id"], "accept", input_sha=old_input)
    takes.request_reshoot(manifest, FRAME)
    attempt = takes.begin_attempt(manifest, FRAME, "frame", old_input,
                                  {"model": "stub", "plan_sha": first_plan["plan_sha"]})
    takes.record_attempt(manifest, FRAME, attempt, status="running", credits_spent=3)
    _json(shots, {"episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "edited"}]})
    new_input = current_input_sha(root, "ep01", FRAME)
    assert new_input and new_input != old_input
    late = takes.publish(manifest, FRAME, attempt, source, input_sha=old_input)

    with pytest.raises(takes.TakeConflict, match="входы"):
        takes.decide(manifest, FRAME, late["take_id"], "done", input_sha=old_input)
    with pytest.raises(takes.TakeConflict, match="входы"):
        takes.begin_attempt(manifest, FRAME, "frame", old_input, {})
    with pytest.raises(takes.TakeConflict, match="плана"):
        takes.begin_attempt(manifest, FRAME, "frame", new_input, {"plan_sha": first_plan["plan_sha"]})
    assert takes.selected_item(manifest, FRAME)["take_id"] == first["take_id"]
    assert build_plan(root, "ep01")["assembly"]["status"] != "ready"
    assert Manifest(manifest.path).credits_total() == 3


def test_ac15_two_reviewers_cannot_overwrite_the_first_choice(tmp_path, make_clip):
    manifest = Manifest(tmp_path / "project" / "manifest.json")
    source = make_clip(tmp_path / "a.mp4", 1)
    candidate_ids = [takes.import_take(manifest, ITEM, "segment", source, input_sha="same")["take_id"]
                     for _ in range(2)]
    gate = Barrier(2)

    def vote(take_id):
        reviewer = Manifest(manifest.path)
        gate.wait(10)
        try:
            return takes.decide(reviewer, ITEM, take_id, "accept", input_sha="same")["take_id"]
        except takes.TakeConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        votes = list(pool.map(vote, candidate_ids))
    assert votes.count(None) == 1
    accepted = takes.selected_item(Manifest(manifest.path), ITEM)
    assert votes.count(accepted["take_id"]) == 1
    assert accepted["selection_revision"] == 1
    assert len(takes.list_candidates(Manifest(manifest.path), ITEM)) == 1


def test_reverting_inputs_reuses_an_accepted_take_without_another_attempt(tmp_path, make_jpeg):
    root = tmp_path / "project"
    _json(root / "project.json", _brief(schema_version=2, models={
        "image": {"provider": "fixture", "model": "still"}, "video": {"provider": "fixture", "model": "motion"}}))
    shots = root / "episodes/ep01/shots.json"
    _json(root / "episodes/ep01/audio.json", {})
    manifest = Manifest(root / "manifest.json")
    source = make_jpeg(tmp_path / "intro.jpg")

    def set_prompt(prompt):
        _json(shots, {"episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": prompt}]})
        return current_input_sha(root, "ep01", FRAME)

    for prompt in ("a", "b"):
        input_sha = set_prompt(prompt)
        candidate = takes.import_take(manifest, FRAME, "frame", source, input_sha=input_sha)
        accepted = takes.decide(manifest, FRAME, candidate["take_id"], "accept", input_sha=input_sha)
        if prompt == "a":
            take_a = accepted

    input_sha = set_prompt("a")
    plan = build_plan(root, "ep01")
    unit, = plan["units"]
    assert unit["current"] and unit["selected"]["take_id"] == take_a["take_id"]
    assert plan["assembly"]["status"] == "ready"
    with pytest.raises(takes.TakeConflict, match="дубль уже есть"):
        takes.begin_attempt(manifest, FRAME, "frame", input_sha, {})
    assert len(takes.item_history(manifest, FRAME)["attempts"]) == 2
    candidate = takes.import_take(manifest, FRAME, "frame", source, input_sha=input_sha)
    takes.request_reshoot(manifest, FRAME, input_sha=input_sha, reason="Нужна ещё одна композиция")
    unit, = build_plan(root, "ep01")["units"]
    assert unit["status"] == "ready", unit["problems"]
    assert unit["candidate_ids"] == [candidate["take_id"]]
    attempt_id = takes.begin_attempt(manifest, FRAME, "frame", input_sha, {})
    assert takes._attempt(manifest, FRAME, attempt_id)[1]["reshoot"]["reason"] == "Нужна ещё одна композиция"


def test_batch_review_revalidates_inputs_after_each_tentative_choice(tmp_path, make_jpeg):
    root = tmp_path / "project"
    portrait = "bible/characters/ann"
    _json(root / "project.json", _brief(schema_version=2, style="ink",
                                       character_profiles={"ann": {"appearance": "warm coat"}}))
    _json(root / "episodes/ep01/shots.json", {
        "episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "a", "characters": ["ann"]}]})
    _json(root / "episodes/ep01/audio.json", {})
    manifest = Manifest(root / "manifest.json")
    blue = make_jpeg(tmp_path / "blue.jpg")
    red = tmp_path / "red.jpg"
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=red:s=64x36:d=1", "-frames:v", "1", str(red)])
    portrait_sha = current_input_sha(root, "ep01", portrait)
    first = takes.import_take(manifest, portrait, "character_ref", blue, input_sha=portrait_sha)
    takes.decide(manifest, portrait, first["take_id"], "accept", input_sha=portrait_sha)
    frame_sha = current_input_sha(root, "ep01", FRAME)
    frame = takes.import_take(manifest, FRAME, "frame", blue, input_sha=frame_sha)
    second = takes.import_take(manifest, portrait, "character_ref", red, input_sha=portrait_sha)
    with pytest.raises(takes.TakeConflict, match="входы"):
        takes.decide_many(manifest, [{"item_id": item_id, "take_id": take["take_id"],
                                      "decision": "accept", "input_sha": take["input_sha"]}
                                     for item_id, take in ((portrait, second), (FRAME, frame))])
    fresh = Manifest(manifest.path)
    assert takes.selected_item(fresh, portrait)["take_id"] == first["take_id"]
    assert takes.selected_item(fresh, FRAME) is None
    assert takes.list_candidates(fresh, FRAME)[0]["take_id"] == frame["take_id"]


@pytest.mark.parametrize(("suffix", "codec"), [(".jpg", "mjpeg"), (".png", "png"), (".webp", "webp")])
def test_inspect_media_decodes_stills_with_supported_suffixes(tmp_path, make_still, suffix, codec):
    path = make_still(tmp_path / ("media" + suffix))
    frame = takes.inspect_media(path, "frame")
    assert (frame["width"], frame["height"], frame["video_codec"]) == (512, 288, codec)
    assert frame["nb_frames"] == 1


def test_inspect_media_rejects_a_mismatched_image_suffix(tmp_path, make_still):
    jpeg = make_still(tmp_path / "media.jpg")
    renamed = jpeg.rename(jpeg.with_suffix(".png"))
    with pytest.raises(takes.TakeError):
        takes.inspect_media(renamed, "frame")


def test_image_admission_rejects_animated_png(tmp_path):
    from factory.providers.wangp_request import RequestError, check_result

    path = tmp_path / "animation.png"
    run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=64x36", "-frames:v", "2", "-threads", "1",
                "-f", "apng", str(path)])
    with pytest.raises(RequestError):
        check_result(path, {"extension": ".png"})
    with pytest.raises(takes.TakeError):
        takes.inspect_media(path, "frame")


def test_decode_rejects_two_video_streams(tmp_path, make_clip):
    source = make_clip(tmp_path / "source.mp4", 1)
    multi = tmp_path / "multiple.mp4"
    run_ffmpeg(["-i", str(source), "-map", "0:v:0", "-map", "0:v:0", "-c", "copy", str(multi)])
    with pytest.raises(takes.TakeError, match="поток"):
        takes.inspect_media(multi, "segment")


def test_migration_pins_legacy_numeric_links_before_reordering(tmp_path):
    root = tmp_path / "legacy"
    _json(root / "project.json", _brief())
    shots = root / "episodes/ep01/shots.json"
    audio = shots.with_name("audio.json")
    _json(shots, {"episode": "ep01", "frames": [{"n": 1, "prompt": "a"}, {"n": 2, "prompt": "b"}],
                  "segments": [{"n": 1, "start_frame": 2, "prompt": "scene b"},
                               {"n": 2, "start_frame": 1, "end_frame": 2, "prompt": "scene a"}]})
    _json(audio, {"voice_lines": [{"id": "v1", "speaker": "narrator", "voice": "Kore",
                                   "segment": 1, "text": "Сцена Б"}]})
    originals = {path.name: path.read_bytes() for path in (shots, audio)}
    manifest = Manifest(root / "manifest.json")
    takes.activate_project_v2(manifest)

    migrated = json.loads(shots.read_bytes())
    assert [row["id"] for row in migrated["frames"]] == ["001", "002"]
    assert [row["id"] for row in migrated["segments"]] == ["001", "002"]
    assert migrated["segments"][0]["start_frame_id"] == "002"
    assert migrated["segments"][1]["end_frame_id"] == "002"
    assert json.loads(audio.read_bytes())["voice_lines"][0]["segment_id"] == "001"
    for name, metadata in manifest.data["legacy_plans"]["ep01"].items():
        assert (root / metadata["file"]).read_bytes() == originals[name]
    persisted = manifest.path.read_bytes()
    takes.activate_project_v2(manifest)
    assert manifest.path.read_bytes() == persisted


def test_legacy_stale_save_cannot_erase_history(tmp_path):
    path = tmp_path / "manifest.json"
    legacy = Manifest(path)
    legacy.add("old", "frame")
    legacy.save()
    stale = Manifest(path)
    stale.add("other", "frame")
    takes.begin_attempt(Manifest(path), ITEM, "segment", "same", {})
    with pytest.raises(ManifestConflict, match="изменён"):
        stale.save()
    assert takes.active_attempt(Manifest(path), ITEM)


def test_ac13_read_only_legacy_and_idempotent_migration(tmp_path, make_clip, make_jpeg, capsys):
    root = tmp_path / "legacy"
    ep = root / "episodes/ep01"
    brief = root / "project.json"
    _json(brief, _brief(budget_usd=80, models={"image": "old-image", "video": "old-video",
                                            "audio": {"tts": "gemini-2.5-flash-tts"}},
                       character_profiles={"ann-a": {"name": "Анна"}, "ann-b": {"name": "Анна"}}))
    _json(ep / "shots.json", {"episode": "ep01", "frames": [{"id": "intro", "n": 1, "prompt": "a"}]})
    _json(ep / "audio.json", {"voice_lines": [{"id": "v1", "speaker": "Анна", "voice": "Kore",
                                              "segment": 1, "offset": 0, "text": "Свет"}],
                             "sfx": [], "music_cues": []})
    voice = ep / "audio/v1.mp3"
    voice.parent.mkdir()
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=0.25", str(voice)])
    final = make_clip(ep / "final/ep01.mp4", 1)
    profile = make_jpeg(root / "bible/characters/Анна.jpg")
    old_frame = make_jpeg(ep / "storyboard/001.jpg")
    manifest = Manifest(root / "manifest.json")
    for item_id, kind, file in [("ep01/audio/v1", "audio_unit", voice),
                                ("bible/characters/Анна", "character_ref", profile),
                                ("ep01/storyboard/001", "frame", old_frame)]:
        manifest.add(item_id, kind)
        manifest.get(item_id).update(status="done", file=str(file), credits_spent=1.5)
    manifest.save()
    baseline = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    assert review.main(["--project", str(root), "list"]) == 0
    assert "v1.mp3" in capsys.readouterr().out
    assert not takes.is_versioned(manifest)
    assert load_project(brief).image_model == "old-image"
    assert load_project(brief).audio_model("tts") == "gemini-2.5-flash-tts"
    assert takes.selected_item(manifest, "ep01/audio/v1")["file"] == str(voice)
    assert takes.list_builds(root, "ep01") == []
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == baseline

    takes.upgrade(manifest)
    moved = takes.selected_item(manifest, "ep01/audio/v1")
    assert moved["legacy"] and moved["input_sha"] is None
    assert moved["file"] != str(voice) and _digest(moved["file"]) == _digest(voice)
    assert takes.selected_item(manifest, FRAME)["input_sha"] is None
    assert takes.selected_item(manifest, "bible/characters/ann-a") is None
    assert takes.selected_item(manifest, "bible/characters/ann-b") is None
    assert manifest.data["migration_conflicts"]["bible/characters/Анна"] == [
        "bible/characters/ann-a", "bible/characters/ann-b"]
    assert manifest.credits_total() == 4.5
    for path in (brief, voice, old_frame, profile, final, ep / "audio.json", ep / "shots.json"):
        assert path.read_bytes() == baseline[path]
    legacy_build, = takes.list_builds(root, "ep01")
    assert legacy_build["legacy"] and not legacy_build["restorable"]
    assert _digest(root / legacy_build["file"]) == _digest(final)

    first_migration = manifest.path.read_bytes()
    takes.upgrade(Manifest(manifest.path))
    assert manifest.path.read_bytes() == first_migration
    assert len(takes.list_builds(root, "ep01")) == 1
    takes.bind_legacy(manifest, "bible/characters/Анна", "bible/characters/ann-b")
    assert takes.selected_item(manifest, "bible/characters/ann-a") is None
    assert _digest(takes.selected_item(manifest, "bible/characters/ann-b")["file"]) == _digest(profile)
    assert manifest.credits_total() == 4.5


def test_interrupted_file_only_commit_restores_previous_files(tmp_path, monkeypatch):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    first.write_bytes(b"first-old")
    second.write_bytes(b"second-old")
    manifest = Manifest(tmp_path / "manifest.json")
    manifest.save()
    before_manifest = manifest.path.read_bytes()
    from factory import manifest as storage

    replace_file = storage.os.replace

    def interrupt(source, dest):
        if Path(dest) == second and Path(source).suffix == ".after":
            raise OSError("simulated interruption")
        replace_file(source, dest)

    monkeypatch.setattr(storage.os, "replace", interrupt)
    with pytest.raises(OSError, match="simulated interruption"), manifest.edit() as latest:
        latest.stage_file(first, b"first-new")
        latest.stage_file(second, b"second-new")
    assert first.read_bytes() == b"first-old"
    assert second.read_bytes() == b"second-old"
    assert manifest.path.read_bytes() == before_manifest
    assert list(tmp_path.glob(".*.transaction")) == []


def _kill_during_publication(path, first, second):
    replace_file = os.replace

    def interrupt(source, dest):
        if Path(dest) == second and Path(source).suffix == ".after":
            os._exit(51)
        replace_file(source, dest)

    os.replace = interrupt
    with Manifest(path).edit() as live:
        live.stage_file(first, b"new-first")
        live.stage_file(second, b"new-second")


def test_reopen_after_terminated_writer_rolls_back_the_previous_files(tmp_path):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    first.write_bytes(b"first-old")
    second.write_bytes(b"second-old")
    path = tmp_path / "manifest.json"
    Manifest(path).save()
    previous = path.read_bytes()
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=_kill_during_publication, args=(path, first, second))
    child.start()
    child.join(15)
    if child.is_alive():
        child.terminate()
        child.join(5)
    assert child.exitcode == 51
    assert first.read_bytes() == b"new-first"
    assert Manifest(path).data == json.loads(previous)
    assert path.read_bytes() == previous
    assert first.read_bytes() == b"first-old" and second.read_bytes() == b"second-old"
    assert list(tmp_path.glob(".*.transaction")) == []


def test_regular_full_requires_author_for_a_new_voice_binding_or_a_manual_choice():
    automatic = {"input_sha": "binding-v1", "reviews": [{"actor": "auto", "run_id": "old-run"}]}
    manual = {"input_sha": "binding-v1", "reviews": [{"actor": "user"}]}
    assert not takes.needs_manual_review("voice_sample", automatic, "binding-v1")
    assert takes.needs_manual_review("voice_sample", automatic, "binding-v2")
    assert takes.needs_manual_review("character_ref", None, "appearance-v1")
    assert takes.needs_manual_review("segment", manual, "binding-v1")
