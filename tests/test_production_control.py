"""Единые авторские операции панели и CLI на локальных копиях проекта."""
import base64
import json
from pathlib import Path

import pytest

import production_control
from factory import production_web as author, takes, webapp
from factory.ffmpeg_tools import run_ffmpeg
from factory.manifest import Manifest, ManifestConflict
from factory.production_plan import build_plan, current_input_sha
from factory.providers import wangp
from serve import IMPORT_MAX_BYTES, POST_MAX_BYTES
from test_takes import _brief, _digest, _json

EP = "ep01"
FRAME = "ep01/storyboard/intro"
VOICE = "ep01/audio/v1"


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    models = {"image": {"provider": "wangp", "model": "model-image"},
              "video": {"provider": "wangp", "model": "model-video"}}
    _json(root / "project.json", _brief(schema_version=2, budget_usd=17, models=models,
                                       voice_profiles={"narrator": {"engine": "tts", "profile_id": "old-id",
                                                                    "revision": 1}}))
    _json(root / "episodes/ep01/shots.json",
          {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "wide view"}]})
    _json(root / "episodes/ep01/audio.json", {"voice_lines": [
        {"id": "v1", "segment_id": "intro", "speaker_id": "narrator", "text": "Свет уже горит"}]})
    return root


def _request(root, action, *, read=False, **values):
    handler = author.get if read else author.post
    return handler(root.parent, action, {"project": root.name, "episode": EP, **values})


def _edit(root, scope, key, form_revision, **changes):
    return _request(root, "edit", revision=form_revision, scope=scope, id=key, changes=changes)


def test_author_edit_revision_cli_and_profile_change_with_no_runtime(project, capsys):
    root = project
    snapshot = _request(root, "edits", read=True)
    assert snapshot["voice_lines"][0]["text"] == "Свет уже горит"
    before = build_plan(root, EP)
    changed = _edit(root, "voice_line", "v1", snapshot["revision"],
                    text="Свет ещё не включили", offset=0.1, direction="тихо", allow_cross_cut=True)
    assert changed["revision"] != snapshot["revision"]
    assert changed["voice_lines"][0]["offset"] == 0.1
    assert changed["voice_lines"][0]["text"] == "Свет ещё не включили"
    with pytest.raises(ManifestConflict, match="план изменился"):
        _edit(root, "voice_line", "v1", snapshot["revision"], text="Потерянная правка")
    with pytest.raises(author.AuthorError, match="недоступны поля"):
        _edit(root, "voice_line", "v1", changed["revision"], budget_usd=0, provider="wavespeed")
    payload = {"scope": "voice_profile", "id": "narrator", "revision": changed["revision"],
               "changes": {"engine": "tts", "profile_id": "new-id", "revision": 3,
                           "supports_direction": True}}
    assert production_control.main(["--project", str(root), "--episode", EP, "edit",
                                    "--payload", json.dumps(payload)]) == 0
    terminal = json.loads(capsys.readouterr().out)
    assert terminal["voice_profiles"]["narrator"]["profile_id"] == "new-id"
    after = build_plan(root, EP)
    assert next(unit for unit in before["units"] if unit["item_id"] == FRAME)["input_sha"] == next(
        unit for unit in after["units"] if unit["item_id"] == FRAME)["input_sha"]
    sample = next(unit for unit in after["units"] if unit["item_id"] == "bible/voices/narrator")
    assert sample["params"]["voice"] == "new-id" and sample["status"] == "ready"
    assert json.loads((root / "project.json").read_bytes())["budget_usd"] == 17


def test_max_upload_leaves_room_for_the_json_fields():
    encoded_bytes = 4 * ((author.MAX_UPLOAD_BYTES + 2) // 3)
    assert encoded_bytes + POST_MAX_BYTES <= IMPORT_MAX_BYTES


def test_import_specific_unit_history_reviews_and_path_scope(project, tmp_path, make_jpeg):
    root = project
    source = make_jpeg(tmp_path / "source.jpg")
    sha = current_input_sha(root, EP, FRAME)
    encoded = base64.b64encode(source.read_bytes()).decode()
    with pytest.raises(author.AuthorError, match="файла"):
        _request(root, "import", item_id=FRAME, input_sha=sha, name="../../source.jpg", data=encoded)
    with pytest.raises(author.AuthorError, match="недоступны поля"):
        _request(root, "import", item_id=FRAME, input_sha=sha, name="source.jpg", data=encoded,
                 source=str(source))
    with pytest.raises(author.AuthorError, match="не относится"):
        _request(root, "history", read=True, item_id="ep02/storyboard/intro")
    with pytest.raises(author.AuthorError, match="имя проекта"):
        author.get(root.parent, "edits", {"project": "..", "episode": EP})
    with pytest.raises(author.AuthorError, match="имя серии"):
        author.get(root.parent, "edits", {"project": root.name, "episode": "../ep01"})

    one = _request(root, "import", item_id=FRAME, input_sha=sha, name="source.jpg", data=encoded)
    assert not Path(one["file"]).is_absolute() and _digest(root / one["file"]) == _digest(source)
    two = _request(root, "import", item_id=FRAME, input_sha=sha, name="other.jpg", data=encoded)
    history = _request(root, "history", read=True, item_id=FRAME)
    assert {row["take_id"] for row in history["candidates"]} == {one["take_id"], two["take_id"]}
    _request(root, "decide", item_id=FRAME, take_id=one["take_id"], input_sha=sha,
             selection_revision=one["selection_revision"], decision="accept-notes", reason="мягкий свет")
    with pytest.raises(ManifestConflict, match="выбор дубля изменился"):
        _request(root, "decide", item_id=FRAME, take_id=two["take_id"], input_sha=sha,
                 selection_revision=two["selection_revision"], decision="accept")
    latest = _request(root, "history", read=True, item_id=FRAME)
    assert latest["selected"]["take_id"] == one["take_id"]
    assert latest["selected"]["status"] == "accepted_with_notes"
    assert latest["selected"]["reviews"][-1]["reason"] == "мягкий свет"
    _request(root, "reshoot", item_id=FRAME, input_sha=sha,
             selection_revision=latest["selected"]["selection_revision"], reason="сравнить цвет")
    assert _request(root, "history", read=True, item_id=FRAME)["selected"]["take_id"] == one["take_id"]


def test_interrupted_upload_resumes_using_the_projects_copy(project, tmp_path, make_jpeg, monkeypatch):
    source = make_jpeg(tmp_path / "interrupted.jpg")
    digest = _digest(source)
    encoded = base64.b64encode(source.read_bytes()).decode()
    fingerprint = current_input_sha(project, EP, FRAME)
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        patch.setattr(takes, "publish", interrupt)
        with pytest.raises(KeyboardInterrupt):
            _request(project, "import", item_id=FRAME, input_sha=fingerprint,
                     name=source.name, data=encoded, selection_revision=0)
    source.unlink()
    attempts = _request(project, "history", read=True, item_id=FRAME)["attempts"]
    attempt, = attempts
    assert attempt["status"] == "queued"
    resumed = _request(project, "repeat-copy", item_id=FRAME, attempt_id=attempt["attempt_id"])
    assert resumed["status"] == "published" and resumed["take"]["source"] == "interrupted.jpg"
    assert _digest(project / resumed["take"]["file"]) == digest
    assert not list((project / ".production-imports").iterdir())
    again = _request(project, "repeat-copy", item_id=FRAME, attempt_id=attempt["attempt_id"])
    assert again["take"]["take_id"] == resumed["take"]["take_id"]
    _request(project, "decide", item_id=FRAME, take_id=resumed["take"]["take_id"], decision="accept",
             input_sha=fingerprint, selection_revision=0)
    with pytest.raises(ManifestConflict, match="выбор дубля изменился"):
        _request(project, "import", item_id=FRAME, input_sha=fingerprint,
                 name="stale.jpg", data=encoded, selection_revision=0)
    assert len(_request(project, "history", read=True, item_id=FRAME)["attempts"]) == 1


def test_background_sound_requires_current_take_and_explicit_confirmation(project, tmp_path, make_jpeg):
    root = project
    shots = root / "episodes/ep01/shots.json"
    _json(root / "episodes/ep01/audio.json", {})
    _json(shots, {**json.loads(shots.read_bytes()), "segments": [
        {"id": "scene", "n": 1, "prompt": "corridor", "sync": "none",
         "start_frame_id": "intro", "fps": 8, "duration": 1}]})
    segment = "ep01/segments/scene"
    video = tmp_path / "with-audio.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=red:s=64x36:r=8:d=1", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(video)])
    manifest = Manifest(root / "manifest.json")

    def accept(item_id, kind, file):
        sha = current_input_sha(root, EP, item_id)
        created = takes.import_take(manifest, item_id, kind, file, input_sha=sha)
        return takes.decide(manifest, item_id, created["take_id"], "accept", input_sha=sha)

    accept(FRAME, "frame", make_jpeg(tmp_path / "frame.jpg"))
    selected = accept(segment, "segment", video)
    form = _request(root, "edits", read=True)
    base = {"mode": "background", "volume": 0.2, "replace": ["sfx"], "take_id": selected["take_id"]}
    original = shots.read_bytes()
    with pytest.raises(author.AuthorError, match="подтвердите"):
        _edit(root, "segment", "scene", form["revision"], sound={**base, "confirmed": False})
    with pytest.raises(author.AuthorError, match="оригинал не выбран"):
        _edit(root, "segment", "scene", form["revision"], sound={**base, "confirmed": True, "take_id": "wrong"})
    assert shots.read_bytes() == original
    _edit(root, "segment", "scene", form["revision"], sound={**base, "confirmed": True})
    assert build_plan(root, EP)["segments"][0]["sound"]["mode"] == "background"
    accept(segment, "segment", video)
    assert build_plan(root, EP)["segments"][0]["sound"]["mode"] == "project"


def test_author_can_switch_legacy_sync_and_confirm_original_of_the_base_in_one_edit(
        project, tmp_path, make_jpeg):
    from test_production_plan import _clip_with_audio, accept, wav

    root = project
    directory = root / "episodes" / EP
    shots = directory / "shots.json"
    audio = directory / "audio.json"
    _json(shots, {**json.loads(shots.read_bytes()), "segments": [
        {"id": "scene", "n": 1, "prompt": "corridor", "start_frame_id": "intro"}]})
    _json(audio, {"voice_lines": [{"id": "v1", "segment_id": "scene", "speaker_id": "narrator",
                                  "text": "Свет уже горит", "lipsync": True}]})
    footage = _clip_with_audio(tmp_path / "corridor.mp4")
    accept(root, FRAME, make_jpeg(tmp_path / "intro.jpg"))
    base = accept(root, f"{EP}/segments/scene", footage)
    sample = wav(tmp_path / "speech.wav", 1)
    accept(root, "bible/voices/narrator", sample)
    voice = accept(root, VOICE, sample)
    lips = accept(root, f"{EP}/lipsync/scene", footage)
    form = _request(root, "edits", read=True)
    assert build_plan(root, EP)["segments"][0]["sync"] == "lipsync"
    sound = {"mode": "original", "confirmed": True, "subtitles": "off", "take_id": base["take_id"]}
    with pytest.raises(author.AuthorError, match="оригинал не выбран"):
        _edit(root, "segment", "scene", form["revision"], sync="none",
              sound={**sound, "take_id": lips["take_id"]})
    assert json.loads(audio.read_bytes())["voice_lines"][0]["lipsync"] is True

    _edit(root, "segment", "scene", form["revision"], sync="none", sound=sound)
    snapshot = build_plan(root, EP)
    segment = snapshot["segments"][0]
    assert segment["video_item_id"] == f"{EP}/segments/scene"
    assert segment["sound"]["take_id"] == base["take_id"]
    assert segment["sound"]["mode"] == "original"
    assert snapshot["assembly"]["status"] == "ready"
    assert next(unit for unit in snapshot["units"] if unit["item_id"] == VOICE)["selected"]["take_id"] == voice["take_id"]
    assert json.loads(audio.read_bytes())["voice_lines"][0].get("lipsync") is not True


def test_explicit_migrate_activates_local_roles_and_preserves_old_final(project, monkeypatch):
    root = project
    old = _brief(models={"image": "nano_banana_flash", "video": "kling3_0",
                         "audio": {"tts": "gemini-2.5-flash-tts"}}, autonomy="full")
    brief = root / "project.json"
    _json(brief, old)
    original = brief.read_bytes()
    ep = root / "episodes/ep01"
    _json(ep / "audio.json", {"voice_lines": [{"id": "v1", "segment": 1, "speaker": "narrator",
                                              "voice": "Kore", "offset": 0, "text": "Теперь свет"}]})
    final = ep / "final/ep01.mp4"
    final.parent.mkdir()
    final.write_bytes(b"old-final")
    voice = ep / "audio/v1.mp3"
    voice.parent.mkdir()
    voice.write_bytes(b"old-gemini-audio")
    manifest = Manifest(root / "manifest.json")
    manifest.add(VOICE, "voice")
    manifest.get(VOICE).update(status="done", file=str(voice))
    manifest.save()
    before = manifest.path.read_bytes()
    assert _request(root, "edits", read=True)["versioned"] is False
    assert manifest.path.read_bytes() == before and brief.read_bytes() == original
    assert final.read_bytes() == b"old-final"
    migrated = _request(root, "migrate")
    assert migrated["versioned"] and migrated["builds"][0]["legacy"]
    assert (root / "migration/project-v1.json").read_bytes() == original
    assert manifest.path.is_file() and final.read_bytes() == b"old-final" and voice.read_bytes() == b"old-gemini-audio"
    raw = json.loads(brief.read_bytes())
    assert raw["schema_version"] == 2 and raw["models"] == old["models"]
    assert raw["bypass_permission"] is False
    assert _request(root, "history", read=True, item_id=VOICE)["selected"]["legacy"]

    monkeypatch.setattr(webapp, "_installed_wangp", lambda: [
        {"id": "local-test", "model": "local-test", "roles": ["image"], "provider": "wangp", "version": "1",
         "capabilities": {}}])
    assert any(option["provider"] == "wangp" for row in webapp.model_roles(root)
               for option in row["candidates"])
    snapshot = _request(root, "edits", read=True)
    _edit(root, "voice_profile", "narrator", snapshot["revision"],
          engine="tts", profile_id="saved-01", revision=1)
    assert any(unit["kind"] == "voice_sample" for unit in build_plan(root, EP)["units"])


def test_wangp_catalog_separates_local_availability_from_project_compatibility(project, monkeypatch):
    monkeypatch.setattr(webapp, "_installed_wangp", lambda: [
        {"model": "missing", "roles": ["image"], "available": False},
        {"model": "incompatible", "roles": ["video"], "available": True,
         "capabilities": {"allowed_durations": [999]}},
    ])
    rows = {option["model"]: option for role in webapp.model_roles(project)
            for option in role["candidates"] if option["provider"] == "wangp"}
    assert rows["missing"]["local_available"] is False and rows["missing"]["selectable"] is False
    assert rows["incompatible"]["local_available"] is True and rows["incompatible"]["selectable"] is False
    assert "local_available" not in rows["model-image"]


def test_worker_actions_and_lora_selection_are_explicit(project, monkeypatch):
    root = project
    calls = []
    monkeypatch.setattr(wangp, "worker_status", lambda: {"status": "stopped"})
    monkeypatch.setattr(wangp, "start_worker", lambda: calls.append("start") or {"status": "idle"})
    monkeypatch.setattr(wangp, "stop_worker", lambda: calls.append("stop") or {"status": "stopped"})
    sha = "a" * 64
    monkeypatch.setattr(wangp, "list_loras", lambda model: [
        {"id": "costume", "file": "costume.safetensors", "sha256": sha, "version": sha,
         "models": [f"wangp/{model}"]}])
    assert _request(root, "worker", read=True)["status"] == "stopped" and not calls
    row, = _request(root, "loras", read=True, model="model-image")["loras"]
    form = _request(root, "edits", read=True)
    with pytest.raises(author.AuthorError, match="каталоге адаптеров"):
        _edit(root, "character", "actor", form["revision"], name="Герой",
              loras=[{**row, "file": "../outside.safetensors", "stages": ["image"]}])
    _edit(root, "character", "actor", form["revision"], name="Герой", appearance="Синий плащ",
          loras=[{**row, "stages": ["image"], "strength": 0.8, "required": True}])
    assert not calls
    assert _request(root, "worker", operation="start")["status"] == "idle"
    assert _request(root, "worker", operation="stop")["status"] == "stopped"
    assert calls == ["start", "stop"]


def test_author_lora_exception_is_bound_to_the_actual_scene_version(project, tmp_path, monkeypatch):
    root = project
    adapters = tmp_path / "adapters"
    adapters.mkdir()
    monkeypatch.setenv("CONTENT_FACTORY_LORA_DIR", str(adapters))
    raw = json.loads((root / "project.json").read_bytes())
    raw["style"] = "Black ink illustration"
    raw["models"]["image"]["capabilities"] = {"supports_lora": True, "max_loras": 2}
    cast = {}
    for character in ("ann", "ben"):
        asset = adapters / f"{character}.safetensors"
        asset.write_bytes(character.encode())
        cast[character] = {"name": character, "appearance": f"appearance {character}", "loras": [
            {"id": character, "file": asset.name, "sha256": _digest(asset), "version": "1",
             "stages": ["image"], "models": ["wangp/model-image"], "required": True}]}
    raw["character_profiles"] = cast
    _json(root / "project.json", raw)
    _json(root / "episodes/ep01/shots.json", {"episode": EP, "frames": [
        {"id": "intro", "n": 1, "prompt": "wide view", "characters": ["ann", "ben"]}]})

    form = _request(root, "edits", read=True)
    exception = {"confirmed": True, "stage": "image", "omit": ["ann"], "scope_sha": "forged"}
    changed = _edit(root, "frame", "intro", form["revision"], lora_exception=exception)
    unit = next(unit for unit in build_plan(root, EP)["units"] if unit["item_id"] == FRAME)
    assert changed["frames"][0]["lora_exception"]["scope_sha"] == unit["lora_scope_sha"] != "forged"
    assert unit["lora_omitted"][0]["id"] == "ann"
    assert "подтверждено" in unit["lora_omitted"][0]["reason"]

    moved = _edit(root, "frame", "intro", changed["revision"], prompt="another shot")
    revised = next(unit for unit in build_plan(root, EP)["units"] if unit["item_id"] == FRAME)
    assert moved["frames"][0]["lora_exception"]["scope_sha"] != revised["lora_scope_sha"]
    assert any("прежней версии" in reason for reason in revised["problems"])


def test_legacy_ambiguous_choice_is_visible_and_confirmation_is_atomic(project, make_jpeg):
    root = project
    raw = json.loads((root / "project.json").read_bytes())
    raw["style"] = "Black ink illustration"
    raw["character_profiles"] = {key: {"name": "Анна", "appearance": key} for key in ("ann-a", "ann-b")}
    _json(root / "project.json", raw)
    _json(root / "episodes/ep01/shots.json", {"episode": EP, "frames": [
        {"id": "intro", "n": 1, "prompt": "wide view", "characters": ["ann-a", "ann-b"]}]})
    source = make_jpeg(root / "bible/characters/Анна.jpg")
    old, target = "bible/characters/Анна", "bible/characters/ann-b"
    manifest = Manifest(root / "manifest.json")
    manifest.add(old, "character_ref")
    manifest.get(old).update(status="done", file=str(source))
    manifest.save()
    _request(root, "migrate")

    history = _request(root, "history", read=True, item_id=old)
    disputed = history["selected"]
    assert _digest(root / disputed["file"]) == _digest(source)
    assert target in _request(root, "edits", read=True)["migration_conflicts"][old]
    args = {"item_id": old, "target_id": target, "take_id": disputed["take_id"],
            "selection_revision": disputed["selection_revision"]}
    with pytest.raises(ManifestConflict, match="входы"):
        _request(root, "confirm-legacy", input_sha="stale", **args)
    assert old in Manifest(manifest.path).data["migration_conflicts"]

    fingerprint = current_input_sha(root, EP, target)
    confirmed = _request(root, "confirm-legacy", input_sha=fingerprint, **args)
    fresh = Manifest(manifest.path)
    assert confirmed["input_sha"] == fingerprint and _digest(root / confirmed["file"]) == _digest(source)
    assert takes.selected_item(fresh, "bible/characters/ann-a") is None
    assert takes.selected_item(fresh, target)["take_id"] == disputed["take_id"]
