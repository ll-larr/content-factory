"""AC-20 через общий план, исполнение, локальные адаптеры и декодирование дублей."""
import json
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from factory import production, takes
from factory.manifest import Manifest
from factory.production_plan import build_plan
from factory.providers import voicestudio, wangp
from test_production_plan import accept, units, wav, write
from test_wangp import _start, _submitted, _until


EP = "ep01"
FRAME = "ep01/storyboard/portrait"
BASE = "ep01/segments/line"
VOICE = "ep01/audio/v1"
SAMPLE = "bible/voices/hero"

# Only the WanGP engine is an imitation. The actual worker imports it from
# the test installation and runs the normal validation, queue and hand-off.
ENGINE = '''
import json
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace


class Session:
    def __init__(self, root, output):
        self.root, self.output = root, output

    def get_model_schema(self, model):
        return {"metadata": {"model_type": model, "main_output": ["video"],
                "base_model_type": "infinitetalk", "fps": 24, "sliding_window": True,
                "frames_minimum": 5, "frames_steps": 4,
                "media_inputs": {"image": {"start": True, "reference": True},
                                 "video": {"control": True}, "audio": {"prompt": True}}}}

    def list_model_metadata(self, **kwargs):
        return [self.get_model_schema("talk-test")["metadata"]]

    def get_model_def(self, model):
        return {"vae_block_size": 16, "any_audio_prompt": True,
                "guide_custom_choices": {"choices": [("Image", "KI"), ("Video to video", "GUV")]}}

    def get_default_settings(self, model):
        return {"seed": 72}

    def get_model_availability(self, model):
        return {"status": "available", "available": model == "talk-test"}

    def submit_task(self, settings, callbacks):
        with (self.root / "calls.jsonl").open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(settings) + "\\n")
        filename = self.output / (settings["output_filename"] + ".mp4")
        copyfile(self.root / "source.mp4", filename)
        result = SimpleNamespace(success=True, cancelled=False, errors=[], generated_files=[str(filename)])
        return SimpleNamespace(done=True, result=lambda: result)

    def close(self):
        pass


def init(*, root, output_dir, cli_args, console_output, console_isatty):
    assert cli_args == ["--offline"]
    return Session(root, output_dir)
'''


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                   check=True, capture_output=True)


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    folder = tmp_path_factory.mktemp("wan-inputs")
    root = folder / "installation"
    (root / "shared").mkdir(parents=True)
    (root / "wgp.py").write_text('WanGP_version = "fixture-2"\n', encoding="utf-8")
    (root / "shared/api.py").write_text(ENGINE, encoding="utf-8")
    frame = folder / "frame.png"
    clip = root / "source.mp4"
    media = ("-f", "lavfi", "-i", "color=c=red:s=64x32:r=24")
    _ffmpeg(*media, "-frames:v", "1", "-threads", "1", frame)
    _ffmpeg(*media, "-frames:v", "49", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "1", clip)
    line = wav(folder / "line.wav", 1, 1500)
    return root, frame, clip, line


@pytest.mark.parametrize("mode", ["lipsync", "audio_driven"])
def test_production_sends_real_adapter_inputs_with_offset_once(tmp_path, monkeypatch, sources, mode):
    installation, frame, clip, line = sources
    previous_requests = len(_submitted(installation))
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", str(installation))
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_PYTHON", sys.executable)
    monkeypatch.delenv("CONTENT_FACTORY_LORA_DIR", raising=False)
    monkeypatch.setattr(wangp, "state_directory", lambda _name: tmp_path / "wan-state")
    monkeypatch.setattr(voicestudio, "state_directory", lambda _name: tmp_path / "voice-state")
    speech_requests = []

    def fake_http(self, method, route, payload=None):
        if method == "GET":
            assert route == "/v1/audio/voices"
            return json.dumps({"engines": [{"id": "tts-fixture", "available": True, "supports_instruct": True,
                                             "supports_cloning": True}],
                               "voices": [{"voice_id": "voice-fixture", "type": "profile", "name": "Тест",
                                           "revision": "r1", "sha256": "a" * 64}]}).encode()
        assert method == "POST" and route == "/v1/audio/speech"
        speech_requests.append(payload)
        return line.read_bytes()

    monkeypatch.setattr(voicestudio.VoiceStudioProvider, "_http", fake_http)
    worker = wangp.WanGPProvider()
    assert _start(worker)["status"] == "idle"
    try:
        selected_model, = worker.list_models()
        assert set(selected_model["roles"]) == {"video", "lipsync"}
        pair = {key: selected_model[key] for key in ("provider", "model", "version", "capabilities")}
        root = tmp_path / "project"
        directory = root / "episodes" / EP
        write(root / "project.json", {
            "schema_version": 2, "name": "Поезд", "type": "series", "theme": "Станция", "episodes": 1,
            "episode_duration_sec": 2, "language": "ru", "resolution": "64x32", "fps": 24, "num_frames": 49,
            "models": {"image": {"provider": "wangp", "model": None}, "video": pair,
                       "audio": {"lipsync": pair}},
            "voice_profiles": {"hero": {"provider": "voicestudio", "engine": "tts-fixture",
                                        "profile_id": "voice-fixture", "revision": "r1", "profile_sha": "a" * 64,
                                        "supports_direction": True}},
        })
        write(directory / "shots.json", {"episode": EP,
              "frames": [{"n": 1, "id": "portrait", "prompt": "Face at the window"}],
              "segments": [{"n": 1, "id": "line", "start_frame_id": "portrait", "prompt": "Hero waits",
                            "camera": {"id": "static"}, "sync": mode, "voice_line_id": "v1"}]})
        write(directory / "audio.json", {"voice_lines": [{"id": "v1", "speaker_id": "hero", "segment_id": "line",
                                                           "text": "Поезд задерживается.", "direction": "Тихо", "offset": 0.25}]})
        still = accept(root, FRAME, frame)
        base = accept(root, BASE, clip) if mode == "lipsync" else None
        final = "ep01/lipsync/line" if mode == "lipsync" else BASE
        manifest = Manifest(root / "manifest.json")
        run = production.start_run(root, [EP])

        def finish(item_id):
            outcome = production.execute_unit(root, EP, item_id, run["run_id"])
            assert outcome["status"] == "published", outcome
            take = outcome["take"]
            return takes.decide(manifest, item_id, take["take_id"], "accept", input_sha=take["input_sha"],
                                selection_revision=take["selection_revision"])

        assert units(build_plan(root, EP))[final]["status"] == "waiting"
        with pytest.raises(production.ProductionError):
            production.execute_unit(root, EP, final, run["run_id"])
        assert len(_submitted(installation)) == previous_requests
        finish(SAMPLE)
        voice = finish(VOICE)
        assert voice["properties"]["duration_s"] == pytest.approx(1.0)
        synced = finish(final)
        assert synced["properties"]["nb_frames"] == 49
        assert synced["properties"]["fps"] == 24
        after = build_plan(root, EP)
        assert after["assembly"]["status"] == "ready"
        assert after["voice_lines"][0]["offset"] == 0.25
        assert units(after)[VOICE]["selected"]["file"] == voice["file"]
        assert speech_requests[1] == {"model": "tts-fixture", "voice": "voice-fixture", "input": "Поезд задерживается.",
                                      "instructions": "Тихо", "response_format": "wav"}

        request, = _submitted(installation)[previous_requests:]
        assert request["force_fps"] == "24" and request["video_length"] == 49
        assert request["audio_prompt_type"] == "A"
        assert request["resolution"] == "64x32"
        if mode == "lipsync":
            assert request["video_guide"] == base["file"] and request["video_prompt_type"] == "GUV"
            assert "image_start" not in request and "image_refs" not in request
        else:
            assert request["image_refs"] == [still["file"]] and request["video_prompt_type"] == "KI"
            assert "video_guide" not in request and "ep01/lipsync/line" not in units(after)
        assert Path(request["audio_guide"]) != Path(voice["file"])
        with wave.open(request["audio_guide"], "rb") as padded, wave.open(voice["file"], "rb") as original:
            offset = round(padded.getframerate() * 0.25)
            assert padded.getnframes() == original.getnframes() + offset
            assert not any(padded.readframes(offset))
            assert padded.readframes(original.getnframes()) == original.readframes(original.getnframes())
    finally:
        worker.stop_worker()
        _until(worker.worker_status, lambda status: status["status"] == "stopped")
