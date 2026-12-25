import json

import pytest

from factory import production_web as author
from factory.production_plan import build_plan
from test_production_plan import EP, SAMPLE_HERO, VOICE_2, accept, episode, units, wav, write


MODEL = "qwen3_tts_customvoice"
VERSION = "13.141"


def _profile(**fields):
    return {"provider": "wangp", "engine": MODEL, "profile_id": "ryan", "revision": VERSION,
            "engine_version": VERSION, "supports_direction": True, **fields}


@pytest.fixture
def voice_project(episode):
    root, directory, brief, shots, audio = episode
    brief["models"]["audio"]["tts"] = {"provider": "wangp", "model": MODEL, "version": VERSION,
                                       "capabilities": {"voices": ["ryan", "serena"], "supports_direction": True}}
    write(root / "project.json", brief)
    return episode


def _save(root, scope, changes, speaker=None):
    view = author.read_action(root, EP, "edits", {})
    return author.write_action(root, EP, "edit", {"scope": scope, "id": speaker, "changes": changes,
                                                 "revision": view["revision"]})


def test_saved_wangp_preset_drives_sample_and_dialogue(voice_project, tmp_path):
    root, *_ = voice_project
    profile = _profile(sample_text="Добрый вечер.")
    saved = _save(root, "voice_profile", profile, "hero")
    assert saved["voice_profiles"]["hero"] == profile
    plan = units(build_plan(root, EP))
    sample, line = plan[SAMPLE_HERO], plan[VOICE_2]
    assert sample["provider"] == line["provider"] == "wangp"
    assert sample["version"] == line["version"] == VERSION
    assert sample["status"] == "ready" and line["status"] == "waiting"
    assert sample["params"] == {"model": MODEL, "voice": "ryan", "input": "Добрый вечер.", "response_format": "wav"}
    assert line["params"] == {"model": MODEL, "voice": "ryan", "input": "Поезд уже пришёл",
                              "instructions": "Сдержанно", "response_format": "wav"}
    assert SAMPLE_HERO in line["deps"]
    assert sample["profile_binding"] == line["profile_binding"] == {"revision": VERSION, "engine_version": VERSION}

    take = accept(root, SAMPLE_HERO, wav(tmp_path / "sample.wav", 1))
    confirmed = units(build_plan(root, EP))
    assert confirmed[SAMPLE_HERO]["status"] == "current" and confirmed[SAMPLE_HERO]["selected"]["take_id"] == take["take_id"]
    assert confirmed[VOICE_2]["status"] == "ready"


@pytest.mark.parametrize(("fields", "reason"), [
    ({"engine": "stable_audio3_small"}, "Движок"),
    ({"profile_id": "alloy"}, "точный ID"),
    ({"engine_version": "13.140"}, "текущей версии"),
    ({"revision": "13.140"}, "текущей версии"),
    ({"supports_direction": False}, "Поддержка ремарки"),
    ({"profile_sha": "1" * 64}, "Ревизию пресета"),
    ({"provider": "wavespeed"}, "локальный профиль"),
])
def test_author_rejects_profile_values_not_confirmed_by_selected_model(voice_project, fields, reason):
    root, *_ = voice_project
    original = (root / "project.json").read_bytes()
    with pytest.raises(author.AuthorError, match=reason):
        _save(root, "voice_profile", _profile(**fields), "hero")
    assert (root / "project.json").read_bytes() == original


def test_changing_tts_version_requires_an_explicit_profile_and_new_sample(voice_project, tmp_path):
    root, *_ = voice_project
    _save(root, "voice_profile", _profile(sample_text="Запускаем поезд"), "hero")
    initial = units(build_plan(root, EP))
    old_sample = accept(root, SAMPLE_HERO, wav(tmp_path / "sample.wav", 1))
    path = root / "project.json"
    raw = json.loads(path.read_bytes())
    raw["models"]["audio"]["tts"]["version"] = "13.142"
    write(path, raw)
    stale = units(build_plan(root, EP))
    assert stale[SAMPLE_HERO]["selected"]["take_id"] == old_sample["take_id"]
    assert "текущей версии" in stale[VOICE_2]["generation_problems"][0]
    assert stale[VOICE_2]["status"] == "blocked" and stale[VOICE_2]["version"] == VERSION
    assert stale[VOICE_2]["params"]["voice"] == "ryan"

    confirmed = _profile(engine_version="13.142", revision="13.142", sample_text="Запускаем поезд")
    _save(root, "voice_profile", confirmed, "hero")
    current = units(build_plan(root, EP))
    assert current[SAMPLE_HERO]["input_sha"] != initial[SAMPLE_HERO]["input_sha"]
    assert current[SAMPLE_HERO]["status"] == "ready" and current[VOICE_2]["status"] == "waiting"
    assert not current[VOICE_2]["generation_problems"]


def test_voice_queue_distinguishes_providers_and_does_not_assign_stale_wangp(voice_project):
    root, _, brief, _, _ = voice_project
    brief["voice_profiles"].pop("hero")
    brief.update(autonomy="full", bypass_permission=True)
    path = root / "project.json"
    write(path, brief)

    same_ids = {"engine": MODEL, "profile_id": "ryan", "revision": 1}
    profiles = [_profile(), same_ids]
    saved = _save(root, "voice_queue", {"profiles": profiles})
    assert saved["voice_queue"] == profiles
    assert build_plan(root, EP)["voice_assignments"] == [{"speaker_id": "hero", "profile": profiles[0]}]
    with pytest.raises(author.AuthorError, match="повторяется"):
        _save(root, "voice_queue", {"profiles": [same_ids, {**same_ids, "provider": "voicestudio"}]})

    raw = json.loads(path.read_bytes())
    raw["models"]["audio"]["tts"]["model"] = "another-tts"
    write(path, raw)
    snapshot = build_plan(root, EP)
    assert not snapshot["voice_assignments"]
    assert any("позиция 1" in warning and "отличается" in warning for warning in snapshot["warnings"])
    with pytest.raises(author.AuthorError, match="Движок"):
        _save(root, "voice_queue", {"profiles": profiles})


def test_v2_rejects_legacy_voice_from_line_for_wangp(voice_project):
    root, directory, brief, _, audio = voice_project
    brief["voice_profiles"].pop("hero")
    audio["voice_lines"][1]["voice"] = "serena"
    write(root / "project.json", brief)
    write(directory / "audio.json", audio)
    plan = units(build_plan(root, EP))
    assert SAMPLE_HERO not in plan
    assert plan[VOICE_2]["status"] == "blocked" and "сохранённый голос" in plan[VOICE_2]["problems"][0]
    assert "voice" not in plan[VOICE_2]["params"] and "instructions" in plan[VOICE_2]["params"]
