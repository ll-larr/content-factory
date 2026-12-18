"""Сборка, возврат к предыдущему выпуску и проверка снимков через обычный CLI."""
import json
import os
import shutil
from pathlib import Path

import pytest

import render
import review
from factory import montage, production, takes
from factory.artifact import body_sha
from factory.ffmpeg_tools import run_ffmpeg
from factory.manifest import Manifest
from factory.production_plan import build_plan, current_input_sha
from factory.production_web import read_action, write_action
from test_takes import FRAME, _brief, _digest, _json

VOICE = "ep01/audio/v1"


def _approved_script(path, text):
    path.write_text(f"---\nkind: script\nstatus: approved\napproved_by: author\ncontent_sha: {body_sha(text)}\n---\n{text}",
                    encoding="utf-8")


@pytest.fixture
def episode(tmp_path, make_jpeg, make_clip, monkeypatch):
    root = tmp_path / "project"
    brief = root / "project.json"
    _json(brief, _brief(schema_version=2, mix={"target_lufs": None, "volumes": {"voice": 0.5}},
                       budget_usd=12, models={"image": "nano_banana_flash", "video": "kling3_0",
                                             "audio": {"tts": "gemini-2.5-flash-tts"}}))
    ep = root / "episodes/ep01"
    _json(ep / "shots.json", {"episode": "ep01", "frames": [{"n": 1, "id": "intro", "prompt": "a"}]})
    script = ep / "script.md"
    shots = ep / "shots.json"
    audio = ep / "audio.json"
    manifest = Manifest(root / "manifest.json")
    first_image = make_jpeg(tmp_path / "intro.jpg")
    first_video = make_clip(tmp_path / "release-a.mp4", 1)
    second_video = make_clip(tmp_path / "release-b.mp4", 1.5)

    def plans(text, frequency):
        _approved_script(script, text)
        _json(audio, {"voice_lines": [{"id": "v1", "speaker_id": "narrator", "voice": "Kore",
                                       "segment_id": "intro", "offset": 0, "text": text}]})
        wav = tmp_path / f"voice-{frequency}.wav"
        run_ffmpeg(["-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=0.3", str(wav)])
        return wav

    def accept(item_id, kind, source, *, spent=None):
        input_sha = current_input_sha(root, "ep01", item_id)
        assert input_sha, build_plan(root, "ep01")["problems"]
        if spent is not None:
            attempt_id = takes.begin_attempt(manifest, item_id, kind, input_sha, {"model": "stub"})
            takes.record_attempt(manifest, item_id, attempt_id, credits_spent=spent)
            candidate = takes.publish(manifest, item_id, attempt_id, source, input_sha=input_sha)
        else:
            candidate = takes.import_take(manifest, item_id, kind, source, input_sha=input_sha)
        return takes.decide(manifest, item_id, candidate["take_id"], "accept", input_sha=input_sha)

    def render_run(video, *args, status=0, on_render=None):
        commands = []

        def fake_renderer(cmd):
            commands.append(cmd)
            props = Path(next(flag.split("=", 1)[1] for flag in cmd if flag.startswith("--props=")))
            edit = json.loads(props.read_bytes())
            assert edit["stills"][0]["takeId"] == still["take_id"]
            Path(cmd[3]).write_bytes(video.read_bytes())
            if on_render:
                on_render()
            return status

        monkeypatch.setattr(render, "run_node", fake_renderer)
        code = render.main(["--project", str(root), "--episode", "ep01", *args])
        return code, commands

    monkeypatch.setattr(render.environment, "problems", lambda *_: [])
    wav_a = plans("Поезд пришёл", 440)
    still = accept(FRAME, "frame", first_image)
    voice_a = accept(VOICE, "audio_unit", wav_a, spent=1.5)
    return {"root": root, "brief": brief, "ep": ep, "audio": audio, "shots": shots,
            "script": script, "manifest": manifest, "plans": plans, "accept": accept,
            "voice_a": voice_a, "still": still, "video_a": first_video,"video_b": second_video,
            "render": render_run}


def test_restore_episode_plan_takes_settings_and_final_after_moving_project(episode, tmp_path):
    root, ep = episode["root"], episode["ep"]
    first_plans = {name: (ep / name).read_bytes() for name in ("shots.json", "audio.json", "script.md")}
    voice_a = episode["voice_a"]
    assert episode["render"](episode["video_a"])[0] == 0
    build_a = takes.active_build(root, "ep01")
    final = ep / "final/ep01.mp4"
    first_final = _digest(final)
    assert first_final == _digest(episode["video_a"])

    wav_b = episode["plans"]("Поезд задерживается", 880)
    voice_b = episode["accept"](VOICE, "audio_unit", wav_b, spent=2.5)
    brief = json.loads(episode["brief"].read_bytes())
    brief["mix"]["volumes"]["voice"] = 0.8
    brief.update(budget_usd=30, bypass_permission=True)
    _json(episode["brief"], brief)
    card = root / "bible/characters/other.md"
    card.parent.mkdir(parents=True)
    card.write_text("Карточка общей серии", encoding="utf-8")
    second_episode = root / "episodes/ep02/shots.json"
    _json(second_episode, {"episode": "ep02", "frames": [{"n": 1, "prompt": "other"}]})

    assert episode["render"](episode["video_b"], status=7)[0] == 1
    assert _digest(final) == first_final
    assert takes.active_build(root, "ep01")["build_id"] == build_a["build_id"]
    assert episode["render"](episode["video_b"])[0] == 0
    build_b = takes.active_build(root, "ep01")
    second_final = _digest(final)
    assert second_final != first_final

    take_hashes = {Path(path).relative_to(root): _digest(path)
                   for path in (voice_a["file"], voice_b["file"], episode["still"]["file"])}
    moved = root.rename(tmp_path / "new-folder")
    moved_ep = moved / "episodes/ep01"
    assert review.main(["--project", str(moved), "restore", "ep01", build_a["build_id"]]) == 0
    assert {name: (moved_ep / name).read_bytes() for name in first_plans} == first_plans
    assert _digest(moved_ep / "final/ep01.mp4") == first_final
    saved = Manifest(moved / "manifest.json")
    assert takes.selected_item(saved, VOICE)["take_id"] == voice_a["take_id"]
    assert Path(takes.selected_item(saved, VOICE)["file"]).is_relative_to(moved)
    assert saved.credits_total() == 4
    project = takes.load_episode_project(moved, "ep01")
    assert montage.mix_settings(project)["volumes"]["voice"] == 0.5
    assert project.raw["budget_usd"] == 30 and project.raw["bypass_permission"]
    assert montage.mix_settings(takes.load_episode_project(moved, "ep02"))["volumes"]["voice"] == 0.8
    assert (moved / card.relative_to(root)).read_text(encoding="utf-8") == "Карточка общей серии"
    assert json.loads((moved / second_episode.relative_to(root)).read_bytes())["episode"] == "ep02"
    assert build_plan(moved, "ep01")["assembly"]["status"] == "ready"
    assert all(_digest(moved / path) == digest for path, digest in take_hashes.items())
    final = moved_ep / "final/ep01.mp4"
    for path in [final, *(moved / path for path in take_hashes)]:
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    assert montage.render_is_current(moved, "ep01", {}, saved, build_plan(moved, "ep01"))
    previous = final.read_bytes()
    stat = final.stat()
    final.write_bytes(previous[:-1] + bytes([previous[-1] ^ 1]))
    os.utime(final, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert not montage.render_is_current(moved, "ep01", {}, saved, build_plan(moved, "ep01"))

    restored = takes.restore_build(moved, "ep01", build_b["build_id"])
    assert restored["active"] and _digest(moved_ep / "final/ep01.mp4") == second_final
    assert takes.selected_item(Manifest(moved / "manifest.json"), VOICE)["take_id"] == voice_b["take_id"]
    assert Manifest(moved / "manifest.json").credits_total() == 4
    assert all(_digest(moved / path) == digest for path, digest in take_hashes.items())
    assert [build["active"] for build in takes.list_builds(moved, "ep01")] == [True, False]


def test_restore_rejects_changed_archive_inputs_without_changing_live_files(episode):
    root, ep = episode["root"], episode["ep"]
    assert episode["render"](episode["video_a"])[0] == 0
    build_a = takes.active_build(root, "ep01")
    voice_b = episode["accept"](VOICE, "audio_unit", episode["plans"]("Новая реплика", 880))
    assert episode["render"](episode["video_b"], "--format", "9x16")[0] == 0
    build_b = takes.active_build(root, "ep01")
    data = json.loads((root / build_a["snapshot"]["file"]).read_bytes())
    archive_audio = root / data["files"]["audio.json"]["file"]
    original = archive_audio.read_bytes()
    archive_audio.write_bytes(original + b" ")
    before = (ep / "audio.json").read_bytes()
    with pytest.raises((OSError, takes.TakeError), match="сумма"):
        takes.restore_build(root, "ep01", build_a["build_id"])
    archive_audio.write_bytes(original)
    Path(episode["voice_a"]["file"]).unlink()
    with pytest.raises(takes.TakeError, match="сумма"):
        takes.restore_build(root, "ep01", build_a["build_id"])
    assert (ep / "audio.json").read_bytes() == before
    assert takes.active_build(root, "ep01")["build_id"] == build_b["build_id"]
    assert takes.selected_item(Manifest(episode["manifest"].path), VOICE)["take_id"] == voice_b["take_id"]


def test_edited_plan_during_render_preserves_previous_final_and_dry_run(episode):
    assert episode["render"](episode["video_a"])[0] == 0
    root, ep = episode["root"], episode["ep"]
    original_file_hash = _digest(ep / "final/ep01.mp4")
    manifest_sha = _digest(episode["manifest"].path)
    assert episode["render"](episode["video_b"], "--dry-run") == (0, [])
    assert _digest(episode["manifest"].path) == manifest_sha

    def edit_after_renderer_started():
        state = json.loads((ep / "audio.json").read_bytes())
        state["voice_lines"][0]["text"] = "Новая версия"
        _json(ep / "audio.json", state)

    result, calls = episode["render"](episode["video_b"], on_render=edit_after_renderer_started)
    assert result == 1 and len(calls) == 1
    assert len(takes.list_builds(root, "ep01")) == 1
    assert _digest(ep / "final/ep01.mp4") == original_file_hash


def test_direct_versioned_render_obeys_approval_and_run_scope(episode, capsys):
    root = episode["root"]
    episode["script"].write_text("---\nstatus: draft\n---\nПробный сценарий", encoding="utf-8")
    assert episode["render"](episode["video_a"], "--dry-run") == (0, [])
    assert episode["render"](episode["video_a"]) == (1, [])
    assert "сначала утвердите сценарий" in capsys.readouterr().out
    _approved_script(episode["script"], "Поезд пришёл")
    media_run = production.start_run(root, "ep01", stage="storyboard_generate")
    assert episode["render"](episode["video_a"], "--run-id", media_run["run_id"]) == (1, [])
    render_run = production.start_run(root, "ep01", stage="render")
    run_id = render_run["run_id"]
    assert episode["render"](episode["video_a"], "--run-id", run_id)[0] == 0
    assert takes.active_build(root, "ep01")["run_id"] == run_id
    assert takes.active_build(root, "ep01")["mode"] == "checkpoints"
    production.finish_run(root, run_id)
    assert episode["render"](episode["video_a"], "--run-id", run_id) == (1, [])


def test_audio_preview_discards_a_mix_from_an_old_plan(episode, tmp_path, make_tone):
    output = make_tone(tmp_path / "preview.aac", 0.3)
    mix = episode["ep"] / "audio" / "mix.m4a"
    mix.parent.mkdir()
    mix.write_bytes(b"previous-preview")

    def change_plan():
        brief = json.loads(episode["brief"].read_bytes())
        brief["mix"]["volumes"]["voice"] = 0.8
        _json(episode["brief"], brief)

    status, calls = episode["render"](output, "--audio-only", on_render=change_plan)
    assert status == 1 and len(calls) == 1
    assert mix.read_bytes() == b"previous-preview"
    assert takes.list_builds(episode["root"], "ep01") == []


def test_restore_shared_voice_sample_for_one_episode_only(episode):
    root = episode["root"]
    sample = "bible/voices/narrator"
    brief = json.loads(episode["brief"].read_bytes())
    brief["voice_profiles"] = {"narrator": {"engine": "tts", "profile_id": "voice-a", "revision": "1"}}
    _json(episode["brief"], brief)
    wave_a = episode["plans"]("Первая запись", 440)
    sample_a = episode["accept"](sample, "voice_sample", wave_a)
    voice_a = episode["accept"](VOICE, "audio_unit", wave_a)
    assert episode["render"](episode["video_a"])[0] == 0
    build_a = takes.active_build(root, "ep01")

    brief["voice_profiles"]["narrator"]["profile_id"] = "voice-b"
    _json(episode["brief"], brief)
    wave_b = episode["plans"]("Вторая запись", 880)
    sample_b = episode["accept"](sample, "voice_sample", wave_b)
    voice_b = episode["accept"](VOICE, "audio_unit", wave_b)
    assert episode["render"](episode["video_b"])[0] == 0
    build_b = takes.active_build(root, "ep01")
    _json(root / "episodes/ep02/shots.json", {
        "episode": "ep02", "frames": [{"n": 1, "id": "intro", "prompt": "b"}]})
    _json(root / "episodes/ep02/audio.json", {"voice_lines": [{"id": "v1", "speaker_id": "narrator",
                                                             "segment_id": "intro", "text": "Вторая серия"}]})

    takes.restore_build(root, "ep01", build_a["build_id"])
    manifest = Manifest(root / "manifest.json")
    assert takes.selected_item(manifest, sample, episode="ep01")["take_id"] == sample_a["take_id"]
    assert takes.selected_item(manifest, sample, episode="ep02")["take_id"] == sample_b["take_id"]
    assert takes.selected_item(manifest, sample)["take_id"] == sample_b["take_id"]
    assert takes.selected_item(manifest, VOICE)["take_id"] == voice_a["take_id"]
    ep01 = build_plan(root, "ep01")
    ep02 = build_plan(root, "ep02")
    assert ep01["assembly"]["status"] == "ready", ep01
    assert next(unit for unit in ep02["units"] if unit["item_id"] == sample)["current"]

    takes.restore_build(root, "ep01", build_b["build_id"])
    manifest = Manifest(root / "manifest.json")
    assert takes.selected_item(manifest, sample, episode="ep01")["take_id"] == sample_b["take_id"]
    assert takes.selected_item(manifest, VOICE)["take_id"] == voice_b["take_id"]
    assert build_plan(root, "ep01")["assembly"]["status"] == "ready"
    assert all(Path(take["file"]).exists() for take in (sample_a, sample_b, voice_a, voice_b))


def test_restore_shared_choice_invalidates_an_older_review_menu(episode):
    root = episode["root"]
    manifest = episode["manifest"]
    sample = "bible/voices/narrator"
    brief = json.loads(episode["brief"].read_bytes())
    brief["voice_profiles"] = {"narrator": {"engine": "tts", "profile_id": "voice-a", "revision": "1"}}
    _json(episode["brief"], brief)
    wave_a = episode["plans"]("Первая запись", 440)
    sample_a = episode["accept"](sample, "voice_sample", wave_a)
    episode["accept"](VOICE, "audio_unit", wave_a)
    assert episode["render"](episode["video_a"])[0] == 0
    build_a = takes.active_build(root, "ep01")

    wave_b = episode["plans"]("Вторая запись", 880)
    sample_b = episode["accept"](sample, "voice_sample", wave_b)
    candidate = takes.import_take(manifest, sample, "voice_sample", wave_a, episode="ep01",
                                  input_sha=sample_b["input_sha"])
    other_revision = takes.selected_item(manifest, sample, episode="ep02")["selection_revision"]
    takes.restore_build(root, "ep01", build_a["build_id"])
    with pytest.raises(takes.TakeConflict, match="выбор дубля изменился"):
        takes.decide(manifest, sample, candidate["take_id"], "accept", episode="ep01",
                     input_sha=candidate["input_sha"], selection_revision=candidate["selection_revision"])
    reopened = Manifest(manifest.path)
    assert takes.selected_item(reopened, sample, episode="ep01")["take_id"] == sample_a["take_id"]
    assert takes.selected_item(reopened, sample)["take_id"] == sample_b["take_id"]
    assert takes.selected_item(reopened, sample, episode="ep02")["selection_revision"] == other_revision


def test_restore_pins_shared_markdown_without_overwriting_other_episode(episode):
    root = episode["root"]
    sample = "bible/voices/narrator"
    card = root / "bible/characters/narrator.md"
    card.parent.mkdir(parents=True)

    def profile(profile_id):
        card.write_text(f"---\nvoice_profile:\n  engine: tts\n  profile_id: {profile_id}\n  revision: '1'\n---\n",
                        encoding="utf-8")

    profile("voice-a")
    wave_a = episode["plans"]("Первая запись", 440)
    sample_a = episode["accept"](sample, "voice_sample", wave_a)
    voice_a = episode["accept"](VOICE, "audio_unit", wave_a)
    assert episode["render"](episode["video_a"])[0] == 0
    build_a = takes.active_build(root, "ep01")

    profile("voice-b")
    wave_b = episode["plans"]("Вторая запись", 880)
    sample_b = episode["accept"](sample, "voice_sample", wave_b)
    voice_b = episode["accept"](VOICE, "audio_unit", wave_b)
    assert episode["render"](episode["video_b"])[0] == 0
    build_b = takes.active_build(root, "ep01")
    _json(root / "episodes/ep02/shots.json", {
        "episode": "ep02", "frames": [{"n": 1, "id": "intro", "prompt": "b"}]})
    _json(root / "episodes/ep02/audio.json", {"voice_lines": [{"id": "v1", "speaker_id": "narrator",
                                                             "segment_id": "intro", "text": "Вторая серия"}]})

    for build, voice in ((build_a, voice_a), (build_b, voice_b)):
        takes.restore_build(root, "ep01", build["build_id"])
        assert "voice-b" in card.read_text(encoding="utf-8")
        if build is build_a:
            revision = read_action(root, "ep01", "edits", {})["revision"]
            write_action(root, "ep01", "edit", {"scope": "character", "id": "narrator",
                                                "revision": revision, "changes": {"name": "Диктор"}})
        plan = build_plan(root, "ep01")
        assert plan["assembly"]["status"] == "ready", plan["problems"]
        assert next(unit for unit in plan["units"] if unit["item_id"] == VOICE)["selected"]["take_id"] == voice["take_id"]
        other = next(unit for unit in build_plan(root, "ep02")["units"] if unit["item_id"] == sample)
        assert other["current"] and other["selected"]["take_id"] == sample_b["take_id"]
    assert Path(sample_a["file"]).is_file()
