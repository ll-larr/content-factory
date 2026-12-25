"""Граф v0.2 через рабочие загрузчики, манифест и приёмку готовых медиа."""
import copy
import hashlib
import json
import struct
import wave
import zlib
from pathlib import Path

import pytest

from factory.ffmpeg_tools import run_ffmpeg
from factory.manifest import Manifest
from factory.montage import build_edit_list
from factory.production_plan import build_plan, current_input_sha
from factory.shots import load_shots
from factory.takes import (begin_attempt, capture_plan_files, decide, import_take, load_episode_project,
                           publish, record_build, request_reshoot, restore_build, upgrade)


EP = "ep01"
FRAME_1 = f"{EP}/storyboard/intro"
FRAME_2 = f"{EP}/storyboard/face"
VIDEO_1 = f"{EP}/segments/opening"
VIDEO_2 = f"{EP}/segments/window"
LIPSYNC = f"{EP}/lipsync/window"
VOICE_1 = f"{EP}/audio/v2"
VOICE_2 = f"{EP}/audio/v1"
MUSIC = f"{EP}/audio/music"
SAMPLE_NARRATOR = "bible/voices/narrator"
SAMPLE_HERO = "bible/voices/hero"


def write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def png(path: Path) -> Path:
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(b"\x00\x12\x21\x33")) + chunk(b"IEND", b""))
    return path


def wav(path: Path, duration: float, amplitude: int = 0) -> Path:
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8_000, 0, "NONE", "not compressed"))
        period = struct.pack("<hh", amplitude, -amplitude)
        audio.writeframes(period * round(4_000 * duration))
    return path


def units(snapshot: dict) -> dict:
    return {unit["item_id"]: unit for unit in snapshot["units"]}


def check_order(snapshot: dict) -> None:
    seen = set()
    for unit in snapshot["units"]:
        assert unit["item_id"] not in seen
        assert set(unit["deps"]) <= seen, unit
        seen.add(unit["item_id"])


def accept(root: Path, item_id: str, file: Path, *, decision="accept", generated=False) -> dict:
    manifest = Manifest(root / "manifest.json")
    snapshot = build_plan(root, EP)
    unit = units(snapshot)[item_id]
    assert unit["input_sha"], unit
    if generated:
        request = {key: unit[key] for key in ("provider", "model", "version", "params")}
        attempt = begin_attempt(manifest, item_id, unit["kind"], unit["input_sha"],
                                {**request, "episode": EP, "plan_sha": snapshot["plan_sha"]})
        candidate = publish(manifest, item_id, attempt, file, input_sha=unit["input_sha"])
    else:
        candidate = import_take(manifest, item_id, unit["kind"], file, input_sha=unit["input_sha"], episode=EP)
    assert units(build_plan(root, EP))[item_id]["status"] == "review"
    return decide(manifest, item_id, candidate["take_id"], decision, input_sha=unit["input_sha"],
                  reason="несогласованная версия" if decision == "reject" else "",
                  selection_revision=candidate["selection_revision"])


@pytest.fixture
def episode(tmp_path):
    root = tmp_path / "production"
    directory = root / "episodes" / EP
    brief = {"name": "Поезд", "type": "series", "theme": "Две сцены", "episodes": 1,
             "episode_duration_sec": 10, "language": "ru", "schema_version": 2,
             "models": {"image": {"provider": "fixture", "model": "image-fixture"},
                        "video": {"provider": "fixture", "model": "video-fixture",
                                  "capabilities": {"supports_audio_input": True}},
                        "audio": {"lipsync": {"provider": "fixture", "model": "sync-fixture"},
                                  "music": {"provider": "fixture", "model": "music-fixture"}}},
             "voice_profiles": {"narrator": {"engine": "tts-narrator", "profile_id": "voice-arc", "revision": 1},
                                "hero": {"engine": "tts-dialogue", "profile_id": "voice-window", "revision": 1,
                                         "supports_direction": True}}}
    shots = {"episode": EP, "frames": [{"n": 1, "id": "intro", "prompt": "Empty platform"},
                                       {"n": 2, "id": "face", "prompt": "Person looking out the window"}],
             "segments": [{"n": 1, "id": "opening", "start_frame_id": "intro", "prompt": "Rain falls"},
                          {"n": 2, "id": "window", "start_frame_id": "face", "prompt": "Person waits",
                           "sync": "lipsync", "voice_line_id": "v1"}]}
    audio = {"voice_lines": [{"id": "v2", "speaker_id": "narrator", "segment_id": "opening",
                              "text": "На платформе холодно"},
                             {"id": "v1", "speaker_id": "hero", "segment_id": "window", "offset": 0.6,
                              "text": "Поезд уже пришёл", "direction": "Сдержанно"}],
             "music_cues": [{"id": "music", "segment_id": "opening", "duration": 10, "prompt": "Ambient pads"}]}
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)
    write(directory / "audio.json", audio)
    return root, directory, brief, shots, audio


@pytest.mark.parametrize("mode", ["lipsync", "audio_driven"])
def test_control_episode_reuses_unaffected_takes(episode, tmp_path, make_clip, mode):
    root, directory, brief, shots, audio = episode
    shots["segments"][1]["sync"] = mode
    if mode == "audio_driven":
        shots["segments"][1]["fps"] = 8
    write(directory / "shots.json", shots)
    final = LIPSYNC if mode == "lipsync" else VIDEO_2
    source_png = png(tmp_path / "frame.png")
    source_mp4 = make_clip(tmp_path / "video.mp4", 5)
    sample = wav(tmp_path / "sample.wav", 1, 207)
    dialogue = wav(tmp_path / "dialogue.wav", 1.7, 353)
    dialogue_new = wav(tmp_path / "dialogue-new.wav", 1.9, 357)
    music = wav(tmp_path / "music.wav", 10)

    initial = build_plan(root, EP)
    check_order(initial)
    assert units(initial)[VOICE_2]["status"] == "waiting"
    assert units(initial)[SAMPLE_HERO]["status"] == "ready"
    assert initial["assembly"]["status"] == "waiting"
    accept(root, FRAME_1, source_png)
    face = accept(root, FRAME_2, source_png)
    accept(root, VIDEO_1, source_mp4)
    accepted_base = accept(root, VIDEO_2, source_mp4) if mode == "lipsync" else None
    accept(root, SAMPLE_NARRATOR, sample)
    accept(root, SAMPLE_HERO, sample)
    accept(root, VOICE_1, sample)
    accept(root, MUSIC, music)
    assert units(build_plan(root, EP))[final]["status"] == "waiting"
    voice = accept(root, VOICE_2, dialogue)
    ready = build_plan(root, EP)
    assert initial["plan_sha"] == ready["plan_sha"]
    params = units(ready)[final]["params"]
    assert params["audio"] == voice["file"]
    assert params["audio_offset"] == 0.6
    if mode == "lipsync":
        assert params["video"] == accepted_base["file"]
        assert VOICE_2 not in units(ready)[VIDEO_2]["deps"]
    else:
        assert params["start_frame"] == face["file"]
        assert LIPSYNC not in units(ready)
    accept(root, final, source_mp4, generated=True)
    complete = build_plan(root, EP)
    baseline = units(complete)
    assert complete["assembly"]["status"] == "ready"

    def save_build(snapshot, signature):
        manifest = Manifest(root / "manifest.json")
        project = load_episode_project(root, EP, manifest)
        sheet = build_edit_list(project, root, EP, load_shots(directory / "shots.json", root),
                                manifest, production_plan=snapshot)
        return record_build(manifest, EP, project, snapshot, sheet, source_mp4,
                            plan_files=capture_plan_files(root, EP), signature=signature)

    old = save_build(complete, "old")
    audio["voice_lines"][1]["text"] = "Поезд задерживается"
    write(directory / "audio.json", audio)
    edit = build_plan(root, EP)
    check_order(edit)
    assert edit["assembly"]["status"] == "waiting"
    assert all(edit[key]["status"] == "waiting" for key in ("timing", "subtitles", "mix"))
    assert {u["item_id"] for u in edit["units"] if u["status"] == "ready"} == {VOICE_2}
    assert {u["item_id"] for u in edit["units"] if u["status"] == "waiting"} == {final}
    assert units(edit)[VOICE_2]["params"]["input"] == "Поезд задерживается"
    assert units(edit)[VOICE_2]["params"]["instructions"] == "Сдержанно"
    assert units(edit)[VOICE_2]["params"]["model"] == "tts-dialogue"
    assert units(edit)[VOICE_2]["params"]["voice"] == "voice-window"
    assert units(edit)[VOICE_2]["params"]["response_format"] == "wav"
    accept(root, VOICE_2, dialogue_new, decision="reject")
    assert Path(voice["file"]).read_bytes() == dialogue.read_bytes()
    accepted_voice = accept(root, VOICE_2, dialogue_new)
    ready = build_plan(root, EP)
    assert {u["item_id"] for u in ready["units"] if u["status"] == "ready"} == {final}
    assert units(ready)[final]["params"]["audio"] == accepted_voice["file"]
    assert units(ready)[final]["input_sha"] != baseline[final]["input_sha"]
    accept(root, final, source_mp4, generated=True)
    rebuilt = build_plan(root, EP)
    assert rebuilt["assembly"]["status"] == "ready"
    independent = [VOICE_1, MUSIC, FRAME_1, FRAME_2, VIDEO_1, SAMPLE_HERO, SAMPLE_NARRATOR]
    if mode == "lipsync":
        independent.append(VIDEO_2)
    for item_id in independent:
        assert units(rebuilt)[item_id]["input_sha"] == baseline[item_id]["input_sha"]
        assert units(rebuilt)[item_id]["selected"]["sha256"] == baseline[item_id]["selected"]["sha256"]
        assert units(rebuilt)[item_id]["selected"]["take_id"] == baseline[item_id]["selected"]["take_id"]

    new = save_build(rebuilt, "new")
    restore_build(root, EP, old["build_id"])
    restored = build_plan(root, EP)
    assert restored["assembly"]["input_sha"] == complete["assembly"]["input_sha"]
    assert units(restored)[VOICE_2]["selected"]["take_id"] == voice["take_id"]
    restore_build(root, EP, new["build_id"])
    assert build_plan(root, EP)["assembly"]["input_sha"] == rebuilt["assembly"]["input_sha"]

    if mode == "lipsync":
        shots["segments"][1]["sync"] = "none"
        shots["segments"][1].pop("voice_line_id")
        write(directory / "shots.json", shots)
        write(directory / "audio.json", audio)
        disabled = build_plan(root, EP)
        assert disabled["segments"][1]["video_item_id"] == VIDEO_2
        assert LIPSYNC not in units(disabled)
        assert units(disabled)[VIDEO_2]["current"]
    else:
        model = brief["models"]["video"]
        brief["models"]["video"] = {**model, "model": "without-audio-fixture", "capabilities": {}}
        write(root / "project.json", brief)
        incompatible = build_plan(root, EP)
        assert incompatible["segments"][1]["sync"] == "audio_driven"
        assert LIPSYNC not in units(incompatible)
        assert units(incompatible)[VIDEO_2]["status"] == "blocked"
        assert "аудиовход" in " ".join(units(incompatible)[VIDEO_2]["problems"])
        assert units(incompatible)[VOICE_2]["selected"]["take_id"] == accepted_voice["take_id"]
        brief["models"]["video"] = model

    # Выбор актёра меняет только привязанные реплики. Положение сцен и уровни
    # громкости входят в сведение, имя служит подписью, а бюджет — смете.
    brief["character_profiles"] = {"hero": {"name": "Новое имя"}}
    brief["mix"] = {"volumes": {"voice": 0.6}}
    brief["budget_usd"] = 0
    write(root / "project.json", brief)
    for scene in shots["segments"]:
        scene["n"] = 3 - scene["n"]
    for frame in shots["frames"]:
        frame["n"] = 3 - frame["n"]
    write(directory / "shots.json", shots)
    reordered = build_plan(root, EP)
    assert reordered["segments"][0]["id"] == "window"
    assert next(row for row in reordered["voice_lines"] if row["id"] == "v1")["segment"] == 1
    assert reordered["assembly"]["input_sha"] != rebuilt["assembly"]["input_sha"]
    assert all(unit["current"] for unit in reordered["units"])
    for item_id in independent + [VOICE_2]:
        assert units(reordered)[item_id]["selected"]["take_id"] == units(rebuilt)[item_id]["selected"]["take_id"]
    request_reshoot(Manifest(root / "manifest.json"), FRAME_2, reason="сравнить кадры")
    reshoot = build_plan(root, EP)
    assert units(reshoot)[FRAME_2]["status"] == "ready"
    assert units(reshoot)[FRAME_2]["current"]
    assert reshoot["assembly"]["input_sha"] == reordered["assembly"]["input_sha"]

    brief["voice_profiles"]["hero"]["revision"] = 2
    write(root / "project.json", brief)
    revised = units(build_plan(root, EP))
    assert revised[SAMPLE_HERO]["status"] == "ready"
    assert revised[VOICE_2]["status"] == "waiting"
    assert revised[VOICE_1]["current"]
    assert revised[FRAME_2]["current"]


@pytest.mark.parametrize("mode", ["lipsync", "audio_driven"])
def test_sync_refuses_overflow_and_two_lines(episode, tmp_path, make_clip, mode):
    root, directory, brief, shots, audio = episode
    shots["segments"][1]["sync"] = mode
    write(directory / "shots.json", shots)
    face = png(tmp_path / "frame.png")
    short = wav(tmp_path / "sample.wav", 1)
    late = wav(tmp_path / "late.wav", 4.7)
    accept(root, FRAME_2, face)
    if mode == "lipsync":
        accept(root, VIDEO_2, make_clip(tmp_path / "video.mp4", 5))
    accept(root, SAMPLE_HERO, short)
    take = accept(root, VOICE_2, late)
    target = LIPSYNC if mode == "lipsync" else VIDEO_2
    blocked = units(build_plan(root, EP))[target]
    assert blocked["status"] == "blocked"
    assert blocked["input_sha"] is None
    assert "на 0.3 с" in " ".join(blocked["problems"])

    audio["voice_lines"][1]["offset"] = 0.2
    write(directory / "audio.json", audio)
    planned = units(build_plan(root, EP))
    assert planned[target]["status"] == "ready"
    assert planned[target]["params"]["audio_offset"] == 0.2
    assert planned[target]["media_constraints"]["min_duration_s"] == pytest.approx(4.9)
    assert planned[VOICE_2]["selected"]["take_id"] == take["take_id"]

    audio["voice_lines"].append({"id": "v3", "speaker_id": "hero", "text": "Ещё слова",
                                  "segment_id": "window", "lipsync": True})
    write(directory / "audio.json", audio)
    conflict = units(build_plan(root, EP))[target]
    assert conflict["status"] == "blocked"
    assert "Разделите сцену" in " ".join(conflict["problems"])


@pytest.mark.parametrize("motion,phrase", [
    ({"id": "static"}, "Hold the camera fixed"),
    ({"id": "push_in", "focus": "the window", "end_composition": "close-up"}, "toward the window"),
    ({"id": "pan", "direction": "right", "tempo": "slow", "end_composition": "tracks"}, "Pan the camera right"),
    ({"id": "orbit", "direction": "clockwise", "focus": "the actor"}, "clockwise around the actor"),
    ({"id": "parallax", "foreground": "door frame", "background": "roof"}, "foreground (door frame)"),
])
def test_camera_text_has_one_executor_and_separate_actor_action(episode, motion, phrase):
    root, directory, brief, shots, audio = episode
    shot = shots["segments"][0]
    shot.update(camera=motion, action="Raincoat swings left", refs=[])
    write(directory / "shots.json", shots)
    planned = units(build_plan(root, EP))[VIDEO_1]
    assert planned["status"] == "waiting"
    prompt = planned["params"]["prompt"]
    assert "Character action: Raincoat swings left" in prompt
    assert phrase in prompt
    assert prompt.count("Camera:") == 1
    shot["prompt"] += ". Camera pans to the right."
    write(directory / "shots.json", shots)
    conflict = units(build_plan(root, EP))[VIDEO_1]
    assert conflict["status"] == "blocked"
    assert "пересекается с camera.id" in " ".join(conflict["problems"])


def test_stills_camera_changes_only_assembly(episode, tmp_path):
    root, directory, brief, shots, _ = episode
    brief["models"]["video"] = {"provider": "wangp", "model": None}
    write(root / "project.json", brief)
    shots["segments"] = []
    shots["frames"] = [shots["frames"][0]]
    write(directory / "shots.json", shots)
    write(directory / "audio.json", {})
    empty = build_plan(root, EP)
    assert not any(unit["role"] == "video" for unit in empty["units"])
    accept(root, FRAME_1, png(tmp_path / "frame.png"))
    old = build_plan(root, EP)
    assert old["mode"] == "stills" and old["segments"][0]["camera"] is None
    assert old["assembly"]["status"] == "ready"
    assert not any(unit["role"] == "video" for unit in old["units"])
    assert units(old)[FRAME_1]["params"]["prompt"] == "Empty platform"
    for camera, zoom in (({"id": "static"}, 1), ({"id": "push_in", "zoom": 1.15}, 1.15)):
        shots["frames"][0]["camera"] = camera
        write(directory / "shots.json", shots)
        altered = build_plan(root, EP)
        assert altered["segments"][0]["camera"]["zoom"] == zoom
        assert altered["assembly"]["input_sha"] != old["assembly"]["input_sha"]
        assert units(altered)[FRAME_1]["current"]
    shots["frames"][0]["camera"] = {"id": "pan", "direction": "left"}
    write(directory / "shots.json", shots)
    incompatible = build_plan(root, EP)
    assert incompatible["assembly"]["status"] == "blocked"
    assert units(incompatible)[FRAME_1]["current"]


def test_role_pair_scopes_model_capabilities(episode):
    root, directory, brief, shots, _ = episode
    shots["segments"][1]["sync"] = "audio_driven"
    write(directory / "shots.json", shots)
    brief["models"]["video"] = {"provider": "wangp", "model": None}
    write(root / "project.json", brief)
    unset = units(build_plan(root, EP))[VIDEO_1]
    assert unset["provider"] == "wangp" and unset["model"] is None

    brief["models"]["video"] = {"provider": "wangp", "model": "vidu_q2_turbo", "version": "local-1",
                                "capabilities": {"supports_audio_input": True}}
    write(root / "project.json", brief)
    local = units(build_plan(root, EP))[VIDEO_2]
    assert local["status"] == "waiting", local
    assert (local["provider"], local["model"], local["version"]) == ("wangp", "vidu_q2_turbo", "local-1")
    brief["models"]["video"] = {"provider": "runware", "model": "vidu_q2_turbo"}
    write(root / "project.json", brief)
    cloud = units(build_plan(root, EP))[VIDEO_2]
    assert cloud["status"] == "waiting"
    assert "аудиовход" in " ".join(cloud["generation_problems"])


@pytest.mark.parametrize("character_id", ["Спящий в ванной", "sleeping-guest"])
def test_multicomponent_character_name_resolves_to_a_frame_input(episode, tmp_path, character_id):
    from factory.artifact import Artifact, save_artifact

    root, directory, brief, shots, _ = episode
    name = "Спящий в ванной"
    if character_id != name:
        brief["character_profiles"] = {character_id: {"name": "Гость", "aliases": [name]}}
    brief["style"] = "Muted watercolour"
    write(root / "project.json", brief)
    save_artifact(Artifact(path=root / "bible" / "characters" / f"{character_id}.md",
                           meta={"kind": "character", "status": "approved"},
                           body="<!-- canonical:appearance -->Guest in a green coat<!-- /canonical:appearance -->"))
    shots["segments"] = []
    shots["frames"][0]["prompt"] = "Close-up of {{char: Спящий в ванной }}"
    shots["frames"][0]["action"] = "{{ char : Спящий в ванной }} reaches for a towel"
    shots["frames"][1]["prompt"] = "{{unknown: Спящий в ванной }}"
    write(directory / "shots.json", shots)
    write(directory / "audio.json", {})

    portrait_id = f"bible/characters/{character_id}"
    waiting = units(build_plan(root, EP))[FRAME_1]
    assert waiting["status"] == "waiting" and waiting["deps"] == [portrait_id]
    portrait = accept(root, portrait_id, png(tmp_path / "guest.png"))

    resolved = units(build_plan(root, EP))
    frame = resolved[FRAME_1]
    assert frame["status"] == "ready" and frame["input_sha"]
    assert frame["params"]["refs"] == [portrait["file"]]
    assert frame["params"]["prompt"].count("Guest in a green coat") == 2
    assert "{{" not in frame["params"]["prompt"]
    assert resolved[FRAME_2]["status"] == "blocked"
    assert "плейсхолдеры" in " ".join(resolved[FRAME_2]["problems"])


def test_character_ref_has_no_dependency_on_its_own_portrait_and_loras_are_local_to_scene(
        episode, tmp_path, monkeypatch):
    root, directory, brief, shots, _ = episode
    catalog = tmp_path / "adapters"
    catalog.mkdir()
    monkeypatch.setenv("CONTENT_FACTORY_LORA_DIR", str(catalog))

    def adapter(name, stages, *, required=True, present=True):
        data = name.encode("ascii")
        if present:
            (catalog / f"{name}.safetensors").write_bytes(data)
        return {"id": name, "file": f"{name}.safetensors", "version": "rev-1",
                "sha256": hashlib.sha256(data).hexdigest(), "stages": stages,
                "models": ["image-fixture"], "strength": 0.7, "trigger": "hero-token",
                "required": required}

    author = adapter("a", ["image"])
    second = adapter("b", ["image"])
    portrait = adapter("portrait", ["portrait"])
    optional = adapter("optional", ["image"], required=False, present=False)
    brief["models"]["image"]["capabilities"] = {"supports_lora": True, "max_loras": 2}
    brief["character_profiles"] = {
        "hero": {"name": "Тёзка", "appearance": "Tall actor", "loras": [portrait, author, optional]},
        "guest": {"name": "Тёзка", "appearance": "Short actor", "loras": [second]},
    }
    brief["style"] = "Muted watercolour"
    write(root / "project.json", brief)
    (directory / "script.md").write_text("---\ncharacters: [hero, guest]\n---\n\nДвое ждут поезда.\n",
                                         encoding="utf-8")
    (directory / "shots.json").unlink()
    portrait_id, guest_id = "bible/characters/hero", "bible/characters/guest"
    early = build_plan(root, EP)
    check_order(early)
    assert set(units(early)) == {portrait_id, guest_id}
    first = units(early)[portrait_id]
    assert first["status"] == "ready" and first["deps"] == [] and first["params"]["refs"] == []
    assert first["params"]["lora"] == [{key: value for key, value in portrait.items()
                                         if key in ("id", "file", "version", "sha256", "strength", "trigger")}]
    still = png(tmp_path / "face.png")
    hero_ref = accept(root, portrait_id, still)
    guest_ref = accept(root, guest_id, still)

    shots["segments"] = []
    shots["frames"][0].update(characters=["hero"], prompt="hero-token portrait {{char:hero}}")
    shots["frames"][1]["characters"] = ["guest", "hero"]
    write(directory / "shots.json", shots)
    write(directory / "audio.json", {})
    cast = build_plan(root, EP)
    check_order(cast)
    alone = units(cast)[FRAME_1]
    assert alone["deps"] == [portrait_id]
    assert alone["params"]["refs"] == [hero_ref["file"]]
    assert "Tall actor" in alone["params"]["prompt"] and alone["params"]["prompt"].count("hero-token") == 1
    assert [row["id"] for row in alone["params"]["lora"]] == ["a"]
    assert [row["id"] for row in alone["lora_omitted"]] == ["optional"]
    assert units(cast)[FRAME_2]["status"] == "blocked"
    assert "конфликт обязательных LoRA" in " ".join(units(cast)[FRAME_2]["problems"])

    scope_sha = units(cast)[FRAME_2]["lora_scope_sha"]
    shots["frames"][1]["lora_exception"] = {"stage": "image", "confirmed": True, "omit": ["a"],
                                           "scope_sha": scope_sha}
    write(directory / "shots.json", shots)
    shared = units(build_plan(root, EP))
    assert shared[FRAME_1]["input_sha"] == alone["input_sha"]
    assert shared[FRAME_2]["status"] == "ready"
    assert shared[FRAME_2]["params"]["refs"] == [guest_ref["file"], hero_ref["file"]]
    assert [row["id"] for row in shared[FRAME_2]["params"]["lora"]] == ["b"]
    accept(root, FRAME_1, still)
    accept(root, FRAME_2, still)
    brief["character_profiles"]["hero"]["name"] = "Другое имя"
    write(root / "project.json", brief)
    assert all(unit["current"] for unit in build_plan(root, EP)["units"])
    (catalog / "a.safetensors").write_bytes(b"new weights under the same name")
    modified = units(build_plan(root, EP))
    assert modified[FRAME_1]["status"] == "blocked"
    assert "подтвердите новую версию" in " ".join(modified[FRAME_1]["problems"])
    assert modified[FRAME_2]["current"] and modified[portrait_id]["current"]

    author["version"] = "rev-2"
    author["sha256"] = hashlib.sha256((catalog / "a.safetensors").read_bytes()).hexdigest()
    write(root / "project.json", brief)
    revised = units(build_plan(root, EP))
    assert revised[FRAME_2]["status"] == "blocked"
    assert "прежней версии сцены" in " ".join(revised[FRAME_2]["problems"])
    assert revised[FRAME_2]["lora_scope_sha"] != scope_sha
    assert revised[portrait_id]["current"]


def test_voice_queue_follows_first_scene_and_existing_profiles_survive_reordering(episode):
    root, directory, brief, shots, audio = episode
    brief["voice_profiles"] = {}
    brief.update(autonomy="full", bypass_permission=True,
                 voice_queue=[{"engine": "tts-local", "profile_id": "voice-Z", "revision": 1},
                              {"engine": "tts-local", "profile_id": "voice-A", "revision": 1}])
    audio["voice_lines"][0]["speaker_id"] = "Z"
    audio["voice_lines"][1].update(speaker_id="A", direction=None)
    audio["voice_lines"].reverse()
    write(root / "project.json", brief)
    write(directory / "audio.json", audio)
    plan = build_plan(root, EP)
    assert [(row["speaker_id"], row["profile"]["profile_id"]) for row in plan["voice_assignments"]] == [
        ("Z", "voice-Z"), ("A", "voice-A")]
    brief["voice_profiles"] = {row["speaker_id"]: row["profile"] for row in plan["voice_assignments"]}
    for scene in shots["segments"]:
        scene["n"] = 3 - scene["n"]
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)
    after = build_plan(root, EP)
    assert after["voice_assignments"] == []
    assert units(after)[VOICE_1]["params"]["voice"] == "voice-Z"
    assert units(after)[VOICE_2]["params"]["voice"] == "voice-A"


def test_legacy_migration_requires_confirming_unverified_input(episode, tmp_path):
    root, directory, brief, shots, audio = episode
    brief.pop("schema_version")
    write(root / "project.json", brief)
    shots["segments"] = []
    write(directory / "shots.json", shots)
    write(directory / "audio.json", {})
    still = png(tmp_path / "original.png")
    media = directory / "storyboard" / "001.png"
    media.parent.mkdir()
    media.write_bytes(still.read_bytes())
    manifest = Manifest(root / "manifest.json")
    manifest.add(f"{EP}/storyboard/001", "frame")
    manifest.set_status(f"{EP}/storyboard/001", "generating")
    manifest.set_status(f"{EP}/storyboard/001", "generated", file=str(media))
    manifest.set_status(f"{EP}/storyboard/001", "done")
    manifest.save()
    upgrade(manifest)
    migrated = units(build_plan(root, EP))[FRAME_1]
    assert migrated["selected"]["legacy"]
    assert not migrated["current"]
    assert current_input_sha(root, EP, FRAME_1) == migrated["input_sha"]


def test_bad_voice_configuration_does_not_block_independent_lines(episode):
    root, directory, brief, _, audio = episode
    brief["voice_profiles"]["hero"]["profile_id"] = "alloy"
    write(root / "project.json", brief)
    snapshot = build_plan(root, EP)
    assert units(snapshot)[VOICE_2]["status"] == "blocked"
    assert "псевдонима" in " ".join(units(snapshot)[VOICE_2]["problems"])
    assert units(snapshot)[SAMPLE_NARRATOR]["status"] == "ready"
    assert units(snapshot)[MUSIC]["status"] == "ready"

    malformed = copy.deepcopy(audio)
    malformed["voice_lines"][1]["lipsync"] = "false"
    write(directory / "audio.json", malformed)
    invalid = build_plan(root, EP)
    assert invalid["assembly"]["status"] == "blocked"
    assert "lipsync must be true or false" in " ".join(invalid["problems"])


def test_waiting_video_reports_missing_audio_input_support_to_paid_preflight(episode):
    root, directory, brief, shots, _ = episode
    shots["segments"][1]["sync"] = "audio_driven"
    brief["models"]["video"] = {"provider": "wangp", "model": None}
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)

    snapshot = build_plan(root, EP)
    waiting = units(snapshot)[VIDEO_2]
    assert waiting["status"] == "waiting"
    assert "аудиовход" in " ".join(waiting["generation_problems"])
    assert waiting["media_dependencies"]["start_frame"] == [FRAME_2]
    assert not units(snapshot)[MUSIC]["generation_problems"]


def test_can_import_audio_driven_video_without_executor(episode, tmp_path, make_clip):
    root, directory, brief, shots, _ = episode
    brief["models"]["video"] = {"provider": "wangp", "model": None}
    shots["segments"][1].update(sync="audio_driven", fps=8, num_frames=40)
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)
    accept(root, FRAME_2, png(tmp_path / "frame.png"))
    sample = wav(tmp_path / "sample.wav", 1)
    accept(root, SAMPLE_HERO, sample)
    accept(root, VOICE_2, sample)

    blocked = units(build_plan(root, EP))[VIDEO_2]
    assert blocked["status"] == "blocked"
    assert blocked["input_sha"]
    assert blocked["media_dependencies"] == {"start_frame": [FRAME_2], "audio": [VOICE_2]}
    selected = accept(root, VIDEO_2, make_clip(tmp_path / "own-video.mp4", 5))
    ready = units(build_plan(root, EP))[VIDEO_2]
    assert ready["status"] == "current"
    assert ready["selected"]["take_id"] == selected["take_id"]


def test_imported_voice_without_configured_executor_depends_on_text_and_delivery(episode, tmp_path):
    root, directory, brief, shots, audio = episode
    brief["voice_profiles"] = {}
    shots["segments"][1].pop("sync")
    shots["segments"][1].pop("voice_line_id")
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)
    waveform = wav(tmp_path / "voice.wav", 1)
    accepted = accept(root, VOICE_2, waveform)
    assert units(build_plan(root, EP))[VOICE_2]["current"]

    audio["voice_lines"][1]["direction"] = "Громче"
    write(directory / "audio.json", audio)
    altered = units(build_plan(root, EP))[VOICE_2]
    assert not altered["current"] and altered["input_sha"] != accepted["input_sha"]
    candidate = import_take(Manifest(root / "manifest.json"), VOICE_2, "audio_unit", waveform,
                            input_sha=altered["input_sha"], episode=EP)
    audio["voice_lines"][1]["text"] = "Поезда ещё нет"
    write(directory / "audio.json", audio)
    stale = units(build_plan(root, EP))[VOICE_2]
    assert stale["candidate_ids"] == []
    assert stale["input_sha"] != candidate["input_sha"]


def _clip_with_audio(path: Path) -> Path:
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=red:s=64x36:r=8:d=5", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(path)])
    return path


def test_excluded_audio_does_not_order_media_past_end_of_episode(episode, tmp_path, make_clip):
    root, directory, _, shots, audio = episode
    shots["segments"][1].pop("sync")
    shots["segments"][1].pop("voice_line_id")
    audio["voice_lines"] = [
        {"id": "v1", "speaker_id": "narrator", "segment_id": "window", "text": "Всё",
         "allow_cross_cut": True},
    ]
    audio["music_cues"].append(
        {"id": "in-original", "segment_id": "window", "duration": 8, "prompt": "More pads"})
    write(directory / "shots.json", shots)
    write(directory / "audio.json", audio)
    frame = png(tmp_path / "frame.png")
    accept(root, FRAME_1, frame)
    accept(root, FRAME_2, frame)
    accept(root, VIDEO_1, make_clip(tmp_path / "first.mp4", 5))
    final = accept(root, VIDEO_2, _clip_with_audio(tmp_path / "second.mp4"))
    shots["segments"][1]["sound"] = {"mode": "original", "confirmed": True, "take_id": final["take_id"],
                                     "subtitles": "off"}
    write(directory / "shots.json", shots)

    plan = units(build_plan(root, EP))
    assert not plan[VOICE_2]["required"]
    assert not plan[SAMPLE_NARRATOR]["required"]
    assert not plan[f"{EP}/audio/in-original"]["required"]
    assert plan[MUSIC]["required"]  # начало длинной дорожки звучит в первой сцене


def test_direct_audio_confirmation_must_match_subtitle_policy_and_video_duration(episode, tmp_path):
    root, directory, brief, shots, _ = episode
    brief.update(genre="educational", visual_mode="video")
    write(root / "project.json", brief)
    shots["frames"] = shots["frames"][:1]
    shots["segments"] = shots["segments"][:1]
    write(directory / "shots.json", shots)
    write(directory / "audio.json", {})
    accept(root, FRAME_1, png(tmp_path / "frame.png"))
    take = accept(root, VIDEO_1, _clip_with_audio(tmp_path / "video.mp4"))
    sound = {"mode": "original", "confirmed": True, "take_id": take["take_id"], "subtitles": "off"}
    shots["segments"][0]["sound"] = sound
    write(directory / "shots.json", shots)

    muted = build_plan(root, EP)
    assert muted["subtitles"]["status"] == muted["assembly"]["status"] == "blocked"
    assert "тайминг субтитров" in " ".join(muted["assembly"]["problems"])

    sound.update(subtitles="confirmed", captions=[{"text": "На платформе холодно", "offset": 4.9, "duration": 0.4}])
    write(directory / "shots.json", shots)
    invalid = build_plan(root, EP)
    assert "границы" in " ".join(invalid["subtitles"]["problems"])
    sound["captions"][0]["offset"] = 0.5
    write(directory / "shots.json", shots)
    confirmed = build_plan(root, EP)
    assert confirmed["assembly"]["status"] == "ready"
    assert units(confirmed)[VIDEO_1]["selected"]["take_id"] == take["take_id"]


def test_direct_sync_conflict_cannot_silence_a_legacy_request(episode):
    root, directory, _, shots, audio = episode
    shots["segments"][1]["sync"] = "none"
    shots["segments"][1].pop("voice_line_id")
    audio["voice_lines"][1]["lipsync"] = True
    write(directory / "shots.json", shots)
    write(directory / "audio.json", audio)

    snapshot = build_plan(root, EP)
    assert "конфликт" in " ".join(units(snapshot)[VIDEO_2]["problems"])
    assert units(snapshot)[VIDEO_1]["status"] == "waiting"


def test_disabled_sync_ignores_a_stored_link_without_legacy_flag(episode):
    root, directory, _, shots, _ = episode
    shots["segments"][1]["sync"] = "none"
    write(directory / "shots.json", shots)

    snapshot = build_plan(root, EP)
    assert snapshot["segments"][1]["video_item_id"] == VIDEO_2
    assert LIPSYNC not in units(snapshot)
    assert units(snapshot)[VIDEO_2]["status"] == "waiting"
    assert "voice_line_id" in " ".join(units(snapshot)[VIDEO_2]["warnings"])


def test_queue_respects_voice_from_character_card_in_another_episode(episode):
    root, directory, brief, _, audio = episode
    brief.update(autonomy="full", bypass_permission=True,
                 voice_queue=[{"engine": "tts-local", "profile_id": "already-used", "revision": 1},
                              {"engine": "tts-local", "profile_id": "next-voice", "revision": 1}])
    cards = root / "bible" / "characters"
    cards.mkdir(parents=True)
    (cards / "other-hero.md").write_text(
        "---\nid: other-hero\nvoice_profile:\n  engine: tts-local\n  profile_id: already-used\n"
        "  revision: 1\n---\n\nКарточка героя из другой серии.\n", encoding="utf-8")
    audio["voice_lines"][1].update(speaker_id="new-hero", direction=None)
    write(root / "project.json", brief)
    write(directory / "audio.json", audio)

    snapshot = build_plan(root, EP)
    assert snapshot["voice_assignments"] == [
        {"speaker_id": "new-hero", "profile": brief["voice_queue"][1]}]


def test_engine_version_change_reopens_only_relevant_voice_sample(episode, tmp_path):
    root, _, brief, _, _ = episode
    brief["voice_profiles"]["hero"]["engine_version"] = "1.0"
    write(root / "project.json", brief)
    sample = wav(tmp_path / "voice.wav", 1)
    accept(root, SAMPLE_NARRATOR, sample)
    accept(root, SAMPLE_HERO, sample)
    accept(root, VOICE_2, sample)
    before = units(build_plan(root, EP))
    assert before[VOICE_2]["profile_binding"]["engine_version"] == "1.0"
    assert before[SAMPLE_HERO]["version"] == "1.0"

    brief["voice_profiles"]["hero"]["engine_version"] = "1.1"
    write(root / "project.json", brief)
    after = units(build_plan(root, EP))
    assert after[SAMPLE_HERO]["status"] == "ready"
    assert after[SAMPLE_HERO]["version"] == "1.1"
    assert after[VOICE_2]["status"] == "waiting"
    assert after[SAMPLE_NARRATOR]["current"]
    assert after[FRAME_2]["input_sha"] == before[FRAME_2]["input_sha"]


def test_ambience_changes_generation_only_for_models_that_take_the_parameter(episode):
    root, directory, brief, _, audio = episode
    audio["sfx"] = [{"id": "wind", "segment_id": "opening", "duration": 4,
                     "prompt": "Wind through the windows", "ambience": False}]
    write(directory / "audio.json", audio)
    item_id = f"{EP}/audio/wind"
    for model, supported in (({"provider": "fixture", "model": "sfx-fixture"}, False),
                             ({"provider": "wavespeed", "model": "mirelo_sfx_16"}, True)):
        brief["models"]["audio"]["sfx"] = model
        write(root / "project.json", brief)
        audio["sfx"][0]["ambience"] = False
        write(directory / "audio.json", audio)
        effect = units(build_plan(root, EP))[item_id]
        audio["sfx"][0]["ambience"] = True
        write(directory / "audio.json", audio)
        loop = units(build_plan(root, EP))[item_id]
        assert ("ambience" in effect["params"]) == supported
        assert (effect["input_sha"] != loop["input_sha"]) == supported
        if supported:
            assert effect["params"]["ambience"] is False
            assert loop["params"]["ambience"] is True
    audio["sfx"][0]["ambience"] = "false"
    write(directory / "audio.json", audio)
    assert "ambience must be true or false" in " ".join(build_plan(root, EP)["problems"])


def test_video_references_current_portrait_instead_of_legacy_mirror(episode, tmp_path):
    root, directory, brief, shots, _ = episode
    portrait_id = "bible/characters/hero"
    brief["models"]["video"]["capabilities"]["supports_refs"] = True
    brief["character_profiles"] = {"hero": {"appearance": "Tall actor"}}
    brief["style"] = "Watercolour"
    shots["segments"][0]["refs"] = ["bible/characters/hero-ref.png"]
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)

    pending = units(build_plan(root, EP))
    assert pending[portrait_id]["required"]
    assert pending[VIDEO_1]["status"] == "waiting"
    assert pending[VIDEO_1]["media_dependencies"]["refs"] == [portrait_id]
    reference = png(tmp_path / "reference.png")
    selected = accept(root, portrait_id, reference)
    accept(root, FRAME_1, reference)
    planned = units(build_plan(root, EP))[VIDEO_1]
    assert planned["params"]["refs"] == [selected["file"]]
    assert planned["status"] == "ready"


@pytest.mark.parametrize("legacy", ["The camera slowly rotates. Pan the camera right.", "The camera slowly pans."])
def test_structured_camera_rejects_another_explicit_command(episode, legacy):
    root, directory, _, shots, _ = episode
    shots["segments"][0].update(camera={"id": "static"}, prompt=legacy)
    write(directory / "shots.json", shots)
    blocked = units(build_plan(root, EP))[VIDEO_1]
    assert blocked["status"] == "blocked"
    assert "пересекается с camera.id" in " ".join(blocked["problems"])


def test_shared_lora_does_not_conflict_with_an_optional_adapter(episode, tmp_path, monkeypatch):
    root, directory, brief, shots, _ = episode
    loras = tmp_path / "loras"
    loras.mkdir()
    monkeypatch.setenv("CONTENT_FACTORY_LORA_DIR", str(loras))
    for name in ("shared", "extra"):
        (loras / f"{name}.safetensors").write_text(name, encoding="utf-8")

    def binding(name, *, required=True):
        return {"id": name, "file": f"{name}.safetensors", "required": required, "version": "fixture",
                "sha256": hashlib.sha256(name.encode()).hexdigest(), "stage": "image",
                "models": ["image-fixture"], "strength": 0.6}

    shared = binding("shared")
    brief.update(style="Watercolour", character_profiles={
        "hero": {"appearance": "Tall actor", "loras": [shared, binding("extra", required=False)]},
        "guest": {"appearance": "Short actor", "loras": [{**shared, "id": "shared-alias"}]},
    })
    brief["models"]["image"]["capabilities"] = {"supports_lora": True, "max_loras": 2}
    shots["frames"][0]["characters"] = ["hero", "guest"]
    write(root / "project.json", brief)
    write(directory / "shots.json", shots)

    planned = units(build_plan(root, EP))[FRAME_1]
    assert planned["status"] == "waiting"
    assert planned["params"]["lora"] == [{key: value for key, value in shared.items()
                                         if key in ("id", "file", "version", "sha256", "strength")}]
    assert planned["lora_omitted"] == [{"id": "extra", "reason": "общий кадр по референсам"}]
