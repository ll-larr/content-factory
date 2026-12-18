"""Контракт проверенного плана, принятых дублей и монтажного листа."""
import json

import pytest

from factory import montage
from factory.manifest import Manifest
from factory.project import load_project


@pytest.fixture
def episode(tmp_path):
    raw = {"name": "Тест", "schema_version": 2, "type": "animated_series",
           "theme": "Монтаж", "audience": "9-12", "episodes": 1,
           "episode_duration_sec": 5, "models": {"image": None, "video": None}}
    path = tmp_path / "project.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    project = load_project(path)
    manifest = Manifest(tmp_path / "manifest.json")
    shots = {"segments": [{"n": 1, "id": "scene", "sync": "lipsync"}]}
    snapshot = {"schema_version": 2, "plan_sha": "plan", "mode": "video", "problems": [],
                "assembly": {"status": "ready", "input_sha": "assembly"},
                "voice_lines": [], "music_cues": [], "sfx": [],
                "segments": [{"n": 1, "id": "scene", "sync": "lipsync",
                              "video_item_id": "ep01/lipsync/scene",
                              "sound": {"mode": "project"}}],
                "units": []}
    for kind, file in [("segments", "base.mp4"), ("lipsync", "synced.mp4"),
                       ("storyboard", "still.png")]:
        media = tmp_path / file
        media.write_bytes(b"stub")
        snapshot["units"].append({
            "item_id": f"ep01/{kind}/scene", "status": "current", "current": True,
            "required": kind != "storyboard", "problems": [],
            "selected": {"take_id": kind, "file": str(media), "sha256": kind},
        })

    def build(fmt="16x9"):
        return montage.build_edit_list(project, tmp_path, "ep01", shots, manifest, fmt=fmt,
                                       production_plan=snapshot)

    return project, manifest, shots, snapshot, build


def test_snapshot_selects_current_lipsync_and_returns_to_base(episode):
    _, manifest, shots, snapshot, build = episode
    sync = snapshot["units"][1]
    sync.update(status="review")  # Текущий принятый дубль доступен при новом кандидате.
    assert montage.review_problems(manifest, "ep01", shots, {}, production_plan=snapshot) == {}
    assert build()["segments"][0]["file"] == "synced.mp4"

    snapshot["segments"][0].update(sync="none", video_item_id="ep01/segments/scene")
    sync.update(required=False, current=False)
    placed = build()["segments"][0]
    assert placed["file"] == "base.mp4"
    assert placed["takeId"] == "segments"


def test_snapshot_refuses_a_selected_file_with_stale_inputs(episode):
    _, manifest, shots, snapshot, build = episode
    snapshot["units"][1].update(current=False, status="ready")
    assert "ep01/lipsync/scene" in montage.review_problems(
        manifest, "ep01", shots, {}, production_plan=snapshot)
    with pytest.raises(montage.MontageError, match="ep01/lipsync/scene"):
        build()


def test_explicit_static_uses_selected_still_and_has_no_video_effect(episode):
    _, _, _, snapshot, build = episode
    snapshot.update(mode="stills")
    snapshot["segments"][0].update(video_item_id="ep01/storyboard/scene", camera={"id": "static"})
    result = build()
    assert result["segments"] == []
    assert result["stills"][0]["file"] == "still.png"
    assert result["stills"][0]["camera"] == {"id": "static", "zoom": 1.0}


@pytest.mark.parametrize("motion", ["pan", "orbit", "parallax"])
def test_unavailable_still_motion_refuses_assembly(episode, motion):
    _, _, _, snapshot, build = episode
    snapshot.update(mode="stills")
    snapshot["segments"][0].update(video_item_id="ep01/storyboard/scene", camera={"id": motion})
    with pytest.raises(montage.MontageError, match="требует видеоряда"):
        build()


def test_original_sound_checks_captions_for_the_selected_format(episode):
    project, _, _, snapshot, build = episode
    sound = {"mode": "original", "volume": 1.0, "subtitles": "off"}
    snapshot["segments"][0]["sound"] = sound
    assert build("9x16")["segments"][0]["sound"]["captions"] == []

    project.genre = "educational"
    with pytest.raises(montage.MontageError, match="тайминг субтитров"):
        build("16x9")
    captions = [{"text": "Реплика из самого видео", "offset": 0.5, "duration": 2.0}]
    sound.update(subtitles="confirmed", captions=captions)
    assert build("16x9")["segments"][0]["sound"]["captions"] == captions
