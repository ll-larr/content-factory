"""Сквозная проверка обеих композиций Remotion с декодированием звука.

Нужны ffmpeg, ffprobe, Node, установленные зависимости монтажа и локальный
Chrome/Chromium. Путь к браузеру можно задать CF_TEST_BROWSER. Команды рендера
передают браузер явно и используют синтетические файлы контрольного выпуска.
"""
from array import array
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess

import pytest

import render
from factory.artifact import body_sha
from factory import montage, takes
from factory.manifest import Manifest


pytestmark = pytest.mark.montage_e2e

ROOT = Path(__file__).resolve().parents[1]
REMOTION = ROOT / "montage" / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
FPS = 12
SAMPLE_RATE = 24000
VOICE_START = 2.5
VOICE_END = 3.25


@dataclass
class ControlEpisode:
    project: Path
    episode: Path
    sources: Path
    manifest: Manifest
    brief: dict
    shots: dict
    audio: dict
    base: dict
    video: dict


def _browser() -> str | None:
    options = (
        os.environ.get("CF_TEST_BROWSER"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    )
    return next((path for path in options if path and Path(path).is_file()), None)


def _process(args: list[str], cwd: Path = ROOT) -> bytes:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, timeout=100)
    assert proc.returncode == 0, (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    return proc.stdout


def _ffmpeg(*args: str) -> bytes:
    return _process(["ffmpeg", "-nostdin", "-v", "error", *args])


def _json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _candidate(manifest: Manifest, item_id: str, file: Path) -> dict:
    from factory.production_plan import build_plan

    plan = build_plan(manifest.path.parent, "ep01")
    unit = next(unit for unit in plan["units"] if unit["item_id"] == item_id)
    assert unit["input_sha"], unit["problems"]
    return takes.import_take(manifest, item_id, unit["kind"], file, input_sha=unit["input_sha"])


def _accept(manifest: Manifest, item_id: str, file: Path) -> dict:
    take = _candidate(manifest, item_id, file)
    return takes.decide(manifest, item_id, take["take_id"], "done", input_sha=take["input_sha"])


def _wav(path: Path, frequency: int, duration: float) -> None:
    _ffmpeg("-f", "lavfi", "-i", f"sine={frequency}:{SAMPLE_RATE}:d={duration}",
            "-c:a", "pcm_s16le", str(path))


def _video(path: Path, color: str, *, audio: bool = True, audio_seconds: float = 2) -> None:
    av = ["-f", "lavfi", "-i", f"color=c={color}:s=320x180:r={FPS}:d=2"]
    if audio:
        av += ["-f", "lavfi", "-i", f"sine=440:{SAMPLE_RATE}:d={audio_seconds}", "-c:a", "aac"]
    _ffmpeg(*av, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path))


@pytest.fixture
def control_episode(tmp_path, monkeypatch, request):
    if not REMOTION.is_file() or not all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "node")):
        pytest.skip("нужны локальные ffmpeg, ffprobe, Node и зависимости монтажа")
    browser = _browser()
    if not browser:
        pytest.skip("укажите локальный Chrome/Chromium в CF_TEST_BROWSER")

    def offline(*args, **kwargs):
        pytest.fail("Неожиданное сетевое обращение при сборке локальных файлов")

    def render_local(cmd, cwd=ROOT / "montage"):
        assert cmd[:2] == ["remotion", "render"]
        scale = "0.25" if cmd[2] == "Episode9x16" else "0.5"
        _process(["node", str(REMOTION), *cmd[1:], f"--browser-executable={browser}",
                  f"--scale={scale}", "--concurrency=2", "--offthreadvideo-threads=2", "--log=error"],
                 cwd=Path(cwd).resolve())
        return 0

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(render, "run_node", render_local)
    monkeypatch.chdir(ROOT)
    project = tmp_path / "project"
    episode = project / "episodes" / "ep01"
    episode.mkdir(parents=True)
    sources = tmp_path / "sources"
    sources.mkdir()
    sync_mode = getattr(request, "param", "lipsync")
    raw = {
        "schema_version": 2, "name": "Тоны", "type": "animated_series", "language": "ru",
        "theme": "Контроль звука", "audience": "9-12", "episodes": 1,
        "episode_duration_sec": 6, "segment_seconds": 2, "fps": FPS,
        "autonomy": "full", "bypass_permission": True,
        "models": {"image": {"provider": "fixture", "model": "image"},
                   "video": {"provider": "fixture", "model": "video",
                             "capabilities": {"supports_audio_input": True}},
                   "audio": {"music": {"provider": "fixture", "model": "music"},
                             "lipsync": {"provider": "fixture", "model": "lipsync"}}},
        "voice_profiles": {speaker: {"engine": "fixture-tts", "profile_id": f"profile-{speaker}",
                                     "revision": 1} for speaker in ("narrator", "hero")},
        "mix": {"target_lufs": None, "volumes": {"music": 0.25},
                "duck": {"gain": 0.5, "attack_ms": 0, "release_ms": 0}},
    }
    _json(project / "project.json", raw)
    body = "Сценарий контрольного выпуска"
    (episode / "script.md").write_text(f"---\nkind: script\nstatus: approved\ncontent_sha: {body_sha(body)}\n---\n{body}",
                                       encoding="utf-8")
    shots = {"episode": "ep01", "frames": [{"n": 1, "id": "board", "prompt": "План"}],
             "segments": [{"n": n, "id": f"scene-{n}", "start_frame": 1,
                           "prompt": f"План {n}", "sync": "none"} for n in (1, 2, 3)]}
    second = shots["segments"][1]
    second.update(sync=sync_mode, voice_line_id="v1")
    _json(episode / "shots.json", shots)
    plan = {
        "voice_lines": [{"id": "v2", "segment_id": "scene-1", "offset": 0.5,
                         "speaker_id": "narrator", "text": "Первая сцена"},
                        {"id": "v1", "segment_id": "scene-2", "offset": 0.5,
                         "speaker_id": "hero", "text": "Вторая сцена"}],
        "music_cues": [{"id": "m1", "segment_id": "scene-1", "offset": 0.0,
                        "prompt": "Подложка", "duration": 6, "envelope": [[0, 0.25], [6, 1]]}],
        "sfx": [],
    }
    _json(episode / "audio.json", plan)

    board = sources / "board.png"
    _ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x180", "-frames:v", "1", str(board))
    base = sources / "base.mp4"
    sync = sources / "sync.mp4"
    _video(base, "red")
    _video(sync, "blue", audio_seconds=3)
    voice = sources / "voice.wav"
    narrator = sources / "narrator.wav"
    _wav(voice, 880, 0.75)
    _wav(narrator, 1100, 0.75)
    music = sources / "music.wav"
    _ffmpeg("-f", "lavfi", "-i", f"sine=220:{SAMPLE_RATE}:d=4", "-f", "lavfi", "-i",
            f"sine=660:{SAMPLE_RATE}:d=2", "-filter_complex", "concat=n=2:v=0:a=1",
            "-c:a", "pcm_s16le", str(music))

    manifest = Manifest(project / "manifest.json")
    _accept(manifest, "ep01/storyboard/board", board)
    _accept(manifest, "bible/voices/narrator", narrator)
    _accept(manifest, "bible/voices/hero", voice)
    _accept(manifest, "ep01/audio/v2", narrator)
    _accept(manifest, "ep01/audio/v1", voice)
    _accept(manifest, "ep01/audio/m1", music)
    _accept(manifest, "ep01/segments/scene-1", base)
    _accept(manifest, "ep01/segments/scene-3", base)
    base_take = _accept(manifest, "ep01/segments/scene-2", sync if sync_mode == "audio_driven" else base)
    video_take = (_accept(manifest, "ep01/lipsync/scene-2", sync)
                  if sync_mode == "lipsync" else base_take)
    return ControlEpisode(project, episode, sources, manifest, raw, shots, plan, base_take, video_take)


def _samples(path: Path) -> array:
    decoded = _ffmpeg("-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
                      "-f", "f32le", "-")
    return array("f", decoded)


def _tone(samples: array, frequency: int, start: float, length: float = 0.1) -> float:
    window = samples[round(start * SAMPLE_RATE):round((start + length) * SAMPLE_RATE)]
    assert window
    step = math.tau * frequency / SAMPLE_RATE
    real = sum(sample * math.cos(i * step) for i, sample in enumerate(window))
    imag = sum(sample * math.sin(i * step) for i, sample in enumerate(window))
    return 2 * math.hypot(real, imag) / len(window)


def _quiet(samples: array, frequency: int, start: float, reference: float) -> None:
    assert _tone(samples, frequency, start) < reference / 100  # −40 dB амплитуды


def _args(project: Path, fmt: str) -> list[str]:
    return ["--project", str(project), "--episode", "ep01", "--format", fmt]


def _dry(control: ControlEpisode, fmt: str, capsys) -> dict:
    capsys.readouterr()
    assert render.main([*_args(control.project, fmt), "--dry-run"]) == 0
    return json.loads(capsys.readouterr().out)


def _mix(control: ControlEpisode, fmt: str, *, audio_only=False) -> array:
    flags = ["--audio-only"] if audio_only else []
    assert render.main([*_args(control.project, fmt), *flags]) == 0
    if audio_only:
        return _samples(control.episode / "audio" / "mix.m4a")
    record = takes.active_build(control.project, "ep01")
    props = record["properties"]
    assert (props["width"] * 9 == props["height"] * 16 if fmt == "16x9"
            else props["width"] * 16 == props["height"] * 9)
    return _samples(montage.final_path(control.episode, fmt))


def _attempts(control: ControlEpisode) -> dict:
    return {key: len(unit["attempts"])
            for key, unit in Manifest(control.manifest.path).data["units"].items()}


def _retake_and_restore(control: ControlEpisode, fmt: str, archive: dict, capsys) -> None:
    from factory.production_plan import build_plan

    project, episode, manifest = control.project, control.episode, control.manifest
    original = _dry(control, fmt, capsys)
    video_id = original["segments"][1]["itemId"]
    original_voice = next(track for track in original["voice"] if track["id"] == "v1")
    unaffected = ["ep01/segments/scene-1", "ep01/audio/v2", "ep01/audio/m1"]
    if "/lipsync/" in video_id:
        unaffected.append("ep01/segments/scene-2")
    before = {item: takes.selected_item(Manifest(manifest.path), item)["sha256"] for item in unaffected}

    line = control.audio["voice_lines"][1]
    former_text = line["text"]
    line["text"] = "Изменённая вторая сцена"
    _json(episode / "audio.json", control.audio)
    assert render.main([*_args(project, fmt), "--dry-run"]) == 3
    assert "ep01/audio/v1" in capsys.readouterr().out
    plan = build_plan(project, "ep01")
    work = {unit["item_id"] for unit in plan["units"] if unit["required"] and not unit["current"]}
    assert work == {"ep01/audio/v1", video_id}

    voice = control.sources / "replacement.wav"
    _wav(voice, 990, 0.75)
    candidate = _candidate(manifest, "ep01/audio/v1", voice)
    takes.decide(manifest, "ep01/audio/v1", candidate["take_id"], "rejected",
                 input_sha=candidate["input_sha"], reason="Пробный дубль")
    assert takes.selected_item(manifest, "ep01/audio/v1")["take_id"] == original_voice["takeId"]
    assert takes.active_build(project, "ep01")["sha256"] == archive["sha256"]

    new_voice = _accept(manifest, "ep01/audio/v1", voice)
    plan = build_plan(project, "ep01")
    work = {unit["item_id"] for unit in plan["units"] if unit["required"] and not unit["current"]}
    assert work == {video_id}
    unit = next(unit for unit in plan["units"] if unit["item_id"] == video_id)
    assert unit["params"]["audio"] == new_voice["file"]
    assert unit["params"]["audio_offset"] == 0.5
    if original["segments"][1]["sync"] == "audio_driven":
        assert not any(unit["kind"] == "lipsync" for unit in plan["units"])

    replacement = control.sources / "replacement.mp4"
    _video(replacement, "green")
    new_take = _accept(manifest, video_id, replacement)
    sheet = _dry(control, fmt, capsys)
    assert sheet["segments"][1]["takeId"] == new_take["take_id"]
    assert sheet["segments"][1]["sound"]["mode"] == "project"
    assert sheet["voice"][1]["takeId"] == new_voice["take_id"]
    revised = _mix(control, fmt)
    voice_level = _tone(revised, 990, 2.7)
    assert voice_level > 0.1
    _quiet(revised, 880, 2.7, voice_level)
    _quiet(revised, 440, 2.7, voice_level)
    assert {item: takes.selected_item(manifest, item)["sha256"] for item in unaffected} == before
    updated = takes.active_build(project, "ep01")
    assert updated["build_id"] != archive["build_id"]

    attempts = _attempts(control)
    for build, text, voice_take_id in [(archive, former_text, original_voice["takeId"]),
                                       (updated, line["text"], new_voice["take_id"])]:
        takes.restore_build(project, "ep01", build["build_id"])
        assert montage.render_is_current(project, "ep01", {}, Manifest(manifest.path), {})
        restored_voice = next(track for track in _dry(control, fmt, capsys)["voice"] if track["id"] == "v1")
        assert restored_voice["text"] == text
        assert restored_voice["takeId"] == voice_take_id
        assert hashlib.sha256(montage.final_path(episode, fmt).read_bytes()).hexdigest() == build["sha256"]
    assert _attempts(control) == attempts


def test_local_control_episode_in_both_formats(control_episode, capsys):
    control = control_episode
    project, episode, manifest = control.project, control.episode, control.manifest
    shots, lip = control.shots, control.video
    selected_file = Path(lip["file"])
    original_reference = _tone(_samples(selected_file), 440, 0.7)
    voice_ref = _tone(_samples(control.sources / "voice.wav"), 880, 0.2)
    second = shots["segments"][1]
    before_attempts = _attempts(control)

    for fmt in ("16x9", "9x16"):
        second.pop("sound", None)
        _json(episode / "shots.json", shots)
        assert _dry(control, fmt, capsys)["segments"][1]["takeId"] == lip["take_id"]
        mp4 = _mix(control, fmt)
        project_voice = _tone(mp4, 880, 2.7)
        assert project_voice == pytest.approx(voice_ref, rel=0.15)
        _quiet(mp4, 440, 2.7, project_voice)

        # Находим начало и конец тона с точностью окон в 10 мс.
        times = [i / 100 for i in range(210, 390)
                 if _tone(mp4, 880, i / 100, length=0.01) > project_voice * 0.5]
        assert min(times) == pytest.approx(VOICE_START, abs=1 / FPS)
        assert max(times) + 0.01 == pytest.approx(VOICE_END, abs=1 / FPS)

        second["sound"] = {"mode": "original", "take_id": lip["take_id"],
                           "confirmed": True, "subtitles": "off"}
        _json(episode / "shots.json", shots)
        assert _dry(control, fmt, capsys)["voice"][1]["mix"] is False
        original = _mix(control, fmt)
        assert _tone(original, 440, 2.7) == pytest.approx(original_reference, rel=0.15)
        _quiet(original, 880, 2.7, project_voice)
        _quiet(original, 220, 2.7, project_voice)
        _quiet(original, 440, 0.8, project_voice)
        assert _tone(original, 1100, 0.8) > 0.09
        assert _tone(original, 220, 1.5) == pytest.approx(_tone(mp4, 220, 1.5), rel=0.1)
        assert _tone(original, 660, 4.5) == pytest.approx(_tone(mp4, 660, 4.5), rel=0.1)
        assert _tone(original, 660, 4.5) > 0.02
        _quiet(original, 220, 4.5, project_voice)

        second["sound"] = {"mode": "background", "take_id": lip["take_id"],
                           "confirmed": True, "volume": 0.4, "replace": ["music"]}
        _json(episode / "shots.json", shots)
        background = _mix(control, fmt)
        assert _tone(background, 880, 2.7) == pytest.approx(project_voice, rel=0.1)
        assert _tone(background, 440, 2.7) == pytest.approx(original_reference * 0.4 * 0.5, rel=0.2)
        assert _tone(background, 440, 3.5) == pytest.approx(original_reference * 0.4, rel=0.15)
        _quiet(background, 220, 2.7, project_voice)
        if fmt == "9x16":
            preview = _mix(control, fmt, audio_only=True)
            for hz in (440, 880):
                assert _tone(preview, hz, 2.7) == pytest.approx(_tone(background, hz, 2.7), rel=0.1)

    assert _attempts(control) == before_attempts
    archived = takes.active_build(project, "ep01")

    second["sound"]["confirmed"] = False
    _json(episode / "shots.json", shots)
    assert _dry(control, "9x16", capsys)["segments"][1]["sound"]["mode"] == "project"
    second["sound"]["confirmed"] = True

    # Отключение липсинка оставляет оба дубля и выбирает базовый MP4.
    second["sync"] = "none"
    _json(episode / "shots.json", shots)
    switched = _dry(control, "9x16", capsys)["segments"][1]
    assert switched["takeId"] == control.base["take_id"]
    assert switched["sound"]["mode"] == "project"
    assert selected_file.is_file()

    silent = control.sources / "silent.mp4"
    _video(silent, "red", audio=False)
    silent_take = _accept(manifest, "ep01/segments/scene-2", silent)
    second["sound"]["take_id"] = silent_take["take_id"]
    _json(episode / "shots.json", shots)
    assert _dry(control, "9x16", capsys)["segments"][1]["sound"]["mode"] == "project"

    control.brief["mix"]["volumes"]["music"] = 0.1
    _json(project / "project.json", control.brief)
    takes.restore_build(project, "ep01", archived["build_id"])
    assert montage.render_is_current(project, "ep01", {}, Manifest(manifest.path), {})
    assert _dry(control, "9x16", capsys)["segments"][1]["takeId"] == lip["take_id"]
    _retake_and_restore(control, "9x16", archived, capsys)


@pytest.mark.parametrize("control_episode", ["audio_driven"], indirect=True)
def test_audio_driven_local_control_episode(control_episode, capsys):
    reference = _tone(_samples(control_episode.sources / "voice.wav"), 880, 0.2)
    for fmt in ("9x16", "16x9"):
        sheet = _dry(control_episode, fmt, capsys)
        assert sheet["segments"][1]["sync"] == "audio_driven"
        assert sheet["segments"][1]["itemId"] == "ep01/segments/scene-2"
        initial = _mix(control_episode, fmt)
        voice_level = _tone(initial, 880, 2.7)
        assert voice_level == pytest.approx(reference, rel=0.15)
        _quiet(initial, 440, 2.7, voice_level)
        times = [frame / 100 for frame in range(210, 390)
                 if _tone(initial, 880, frame / 100, length=0.01) > voice_level * 0.5]
        assert min(times) == pytest.approx(VOICE_START, abs=1 / FPS)
        assert max(times) + 0.01 == pytest.approx(VOICE_END, abs=1 / FPS)
    archived = takes.active_build(control_episode.project, "ep01")
    assert archived["format"] == "16x9"
    _retake_and_restore(control_episode, "16x9", archived, capsys)
