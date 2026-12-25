from __future__ import annotations

import pytest

from factory.providers import wangp_request
from factory.providers.base import ProviderError
from factory.providers.local_state import file_digest, read_record, write_record
from test_wangp import FAKE_API, FAKE_WGP, _prepared, _start, _submitted, _until, worker


TTS = "qwen3_tts_customvoice"
MUSIC = "stable_audio3_small"
SFX = "stable_audio3_small_sfx"

FAKE_AUDIO_API = '''
import wave


MODELS = {
    "qwen3_tts_customvoice": ("qwen3_tts_customvoice", "audio"),
    "qwen3_tts_base": ("qwen3_tts_base", "audio"),
    "qwen3_tts_voicedesign": ("qwen3_tts_voicedesign", "audio"),
    "stable_audio3_small": ("stable_audio3_small", "audio"),
    "stable_audio3_small_sfx": ("stable_audio3_small", "audio"),
    "stable_audio3_medium": ("stable_audio3_medium", "audio"),
    "clip-no-start": ("unconditional", "video"),
    "clip": ("start-supported", "video"),
    "infinitetalk": ("infinitetalk", "video"),
    "status-flag-only": ("paint", "image"),
    "status-conflict": ("paint", "image"),
}


class AudioSession(SessionWithLoraDir):
    def get_model_schema(self, model):
        base, output = MODELS[model]
        media = {"image": {"start": model == "clip", "reference": model == "infinitetalk"},
                 "video": {"control": model == "infinitetalk"},
                 "audio": {"prompt": model == "infinitetalk"}}
        return {"metadata": {"model_type": model, "base_model_type": base,
                             "main_output": [output], "media_inputs": media, "fps": None}}

    def get_model_def(self, model):
        if model == "qwen3_tts_customvoice":
            return {"audio_only": True, "model_modes": {"choices": [("Serena", "serena"), ("Ryan", "ryan")]},
                    "duration_slider": {"min": 1, "max": 600}, "version": "fixture-qwen3"}
        if model in ("stable_audio3_small", "stable_audio3_small_sfx", "stable_audio3_medium"):
            return {"audio_only": True, "stable_audio3_model_id": "small-sfx" if model.endswith("_sfx") else "small-music",
                    "audio_prompt_type_sources": {"selection": ["", "AE", "AI", "AC"]},
                    "duration_slider": {"min": 1, "max": 120}, "enabled_audio_lora": True}
        if model == "infinitetalk":
            return {"any_audio_prompt": True, "guide_custom_choices": {"selection": ["KI", "GUV"]}}
        return {"fps": 24, "frames_minimum": 5, "frames_steps": 4,
                "frames_selection_maximum": 125}

    def get_model_availability(self, model):
        if model == "status-flag-only":
            return {"available": True}
        if model == "status-conflict":
            return {"status": "missing", "available": True}
        if model == "stable_audio3_small_sfx" and (self.root / "sfx-missing").exists():
            return {"status": "partial", "available": False,
                    "missing_files": ["D:/models/model.safetensors", "D:/models/tokenizer.json",
                                      "D:/models/config.json", "D:/models/codec.safetensors"]}
        return {"status": "available", "available": True}

    def list_model_metadata(self, *, main_output, include_availability):
        assert include_availability and "audio" in main_output
        return [{**self.get_model_schema(model)["metadata"], "availability": self.get_model_availability(model)}
                for model in MODELS]

    def get_default_settings(self, model):
        return {"prompt": "example speech", "alt_prompt": "example instruction", "model_mode": "serena",
                "seed": 1, "num_inference_steps": 8, "sample_solver": "pingpong", "guidance_scale": 1.0,
                "negative_prompt": "distortion", "duration_seconds": 30, "temperature": 0.9, "top_k": 50}

    def submit_task(self, settings, callbacks):
        with (self.root / "calls.jsonl").open("a", encoding="utf-8") as exchange:
            exchange.write(json.dumps(settings) + "\\n")
        prompt = settings["prompt"]
        target = self.output / (settings["output_filename"] + "(2).wav")
        if prompt == "foreign":
            target = self.root / target.name
        seconds = 0.5 if settings["model_type"].startswith("qwen3") or prompt == "too short" else settings["duration_seconds"]
        with wave.open(str(target), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            output.writeframes(b"\\x00\\x02" * round(8000 * seconds))
        if prompt == "truncated":
            target.write_bytes(target.read_bytes()[:100])
        files = [str(target)] if prompt != "duplicate" else [str(target), str(target)]
        result = SimpleNamespace(success=True, cancelled=False, errors=[], generated_files=files)
        return SimpleNamespace(done=True, result=lambda: result)


_image_init = init


def init(*, root, output_dir, cli_args, console_output, console_isatty):
    import wgp

    image = _image_init(root=root, output_dir=output_dir, cli_args=cli_args,
                        console_output=console_output, console_isatty=console_isatty)
    return AudioSession(image.root, image.output, image.library)
'''

FAKE_AUDIO_RUNTIME = '''
server_config = {"audio_stand_alone_output_codec": "wav"}


class Handler:
    @staticmethod
    def query_model_files(compute_list, base, definition):
        return {"sourceFolderList": [""], "fileList": [[base + ".asset"]]}


class WanHandler(Handler):
    __module__ = "models.wan.wan_handler"


def get_model_handler(model):
    return WanHandler if model == "clip" else Handler
'''

FAKE_ASSETS = '''
from pathlib import Path


def download_def_missing_files(assets):
    return [name for group in assets["fileList"] for name in group if not Path(name).is_file()]
'''


@pytest.fixture
def audio_worker(worker):
    provider, root, _ = worker
    (root / "shared" / "api.py").write_text(FAKE_API + FAKE_AUDIO_API, encoding="utf-8")
    (root / "wgp.py").write_text(FAKE_WGP + FAKE_AUDIO_RUNTIME, encoding="utf-8")
    utilities = root / "shared" / "utils"
    utilities.mkdir()
    (utilities / "download.py").write_text(FAKE_ASSETS, encoding="utf-8")
    for model in (TTS, MUSIC, "start-supported"):
        (root / (model + ".asset")).write_text("fixture asset", encoding="utf-8")
    assert _start(provider)["status"] == "idle"
    return provider, root


def _unit(role, model, **params):
    return {"item_id": "ep01/audio/cue", "kind": "audio_unit", "model": model, "role": role, "params": params}


def test_model_catalog_uses_audio_mode_availability_and_start_frame(audio_worker):
    provider, root = audio_worker
    rows = {row["model"]: row for row in provider.list_models()}
    assert rows[TTS]["roles"] == ["tts"]
    assert rows[TTS]["capabilities"]["voices"] == ["serena", "ryan"]
    assert rows[TTS]["capabilities"]["supports_direction"] is True
    assert rows[TTS]["capabilities"]["supports_lora"] is False
    assert rows[MUSIC]["roles"] == ["music"] and rows[MUSIC]["available"]
    assert rows[SFX]["roles"] == ["sfx"] and rows[SFX]["available"]
    assert rows[TTS]["availability_status"] == "available"
    for model in ("qwen3_tts_base", "qwen3_tts_voicedesign", "stable_audio3_medium", "clip-no-start"):
        assert model not in rows
    assert rows["infinitetalk"]["roles"] == ["video", "lipsync"]
    assert not rows["status-flag-only"]["available"]
    assert rows["status-flag-only"]["availability_status"] == "unknown"
    assert not rows["status-conflict"]["available"]
    assert rows["status-conflict"]["availability_status"] == "missing"
    (root / "sfx-missing").touch()
    row = next(row for row in provider.list_models() if row["model"] == SFX)
    assert not row["available"] and row["availability_status"] == "partial"
    assert "4 из проверенных файлов" in row["reason"] and "model.safetensors" in row["reason"]
    assert "D:/models" not in row["reason"] and "codec.safetensors" not in row["reason"]
    (root / (TTS + ".asset")).unlink()
    row = next(row for row in provider.list_models() if row["model"] == TTS)
    assert not row["available"] and row["availability_status"] == "partial"
    problems = provider.preflight_unit(_unit("tts", TTS, input="Привет", voice="ryan"), {})
    assert "неполный комплект" in problems[0] and (TTS + ".asset") in problems[0]
    (root / (MUSIC + ".asset")).unlink()
    problems = provider.preflight_unit(_unit("music", MUSIC, prompt="Оркестр", duration=2), {})
    assert "неполный комплект" in problems[0] and (MUSIC + ".asset") in problems[0]
    assert not _submitted(root)


def test_clip_catalog_and_preflight_share_frame_grid(audio_worker):
    provider, root = audio_worker
    clip = next(row for row in provider.list_models() if row["model"] == "clip")
    assert clip["available"]
    for key, value in {"fps": 24, "frames_minimum": 5, "frames_steps": 4, "frames_offset": 1,
                       "frames_selection_maximum": 125}.items():
        assert clip["capabilities"][key] == value
    unit = _unit("video", "clip", prompt="Камера поднимается", resolution="640x384", duration=5, num_frames=120)
    pending = {"start_frame": ["ep01/storyboard/f1"]}
    assert "121" in provider.preflight_unit(unit, pending)[0]
    unit["params"].update(duration=121 / 24, num_frames=121)
    assert not provider.preflight_unit(unit, pending)
    (root / "start-supported.asset").unlink()
    clip = next(row for row in provider.list_models() if row["model"] == "clip")
    assert not clip["available"] and clip["availability_status"] == "partial"
    assert "start-supported.asset" in provider.preflight_unit(unit, pending)[0]


def test_speech_keeps_dialogue_direction_voice_and_wav(audio_worker, tmp_path):
    provider, root = audio_worker
    unit = _unit("tts", TTS, input="Позови меня.\nСпокойной ночи.", instructions="Тихо, с паузой", voice="ryan",
                 response_format="wav", duration=10, seed=7)
    assert provider.preflight_unit(unit, {}) == []
    assert not _submitted(root)
    params = _prepared(provider, unit, "speech")
    settings = params["prepared"]["settings"]
    assert settings["prompt"] == unit["params"]["input"]
    assert settings["alt_prompt"] == unit["params"]["instructions"]
    assert settings["model_mode"] == "ryan" and settings["multi_prompts_gen_type"] == "FG"
    assert settings["duration_seconds"] == 10 and settings["seed"] == 7
    assert settings["prompt_enhancer"] == settings["audio_prompt_type"] == ""
    assert "resolution" not in settings and settings["video_length"] == 0
    assert params["prepared"]["media_constraints"] == {"extension": ".wav", "max_duration_s": 10.1}
    assert provider.submit(TTS, params) == "speech"
    assert provider.wait("speech", interval_sec=0.05)["status"] == "completed"
    copied = provider.download("speech", tmp_path / "dialogue.wav")
    assert copied.read_bytes() == (provider.state / "media" / "cf-speech(2).wav").read_bytes()
    assert _submitted(root) == [settings]
    assert "override_attention" not in settings


@pytest.mark.parametrize(("role", "model"), [("music", MUSIC), ("sfx", SFX)])
def test_stable_audio_prepares_fractional_duration_and_cue(audio_worker, role, model):
    provider, root = audio_worker
    unit = _unit(role, model, prompt="Кинематографический звук", duration=2.5, negative_prompt="голоса", tier=None)
    prepared = _prepared(provider, unit, "cue")
    settings = prepared["prepared"]["settings"]
    assert settings["prompt"] == "Кинематографический звук" and settings["negative_prompt"] == "голоса"
    assert settings["duration_seconds"] == 2.5 and settings["audio_prompt_type"] == ""
    assert settings["batch_size"] == settings["repeat_generation"] == 1
    assert prepared["prepared"]["media_constraints"] == {"extension": ".wav", "min_duration_s": 2.49,
                                                         "max_duration_s": 2.51}
    assert provider.submit(model, prepared) == "cue"
    assert provider.wait("cue", interval_sec=0.05)["status"] == "completed"
    assert _submitted(root) == [settings]
    assert settings.get("override_attention") == "sdpa"


@pytest.mark.parametrize(("role", "model", "params", "reason"), [
    ("tts", TTS, {"input": "Слова"}, "пресет"),
    ("tts", TTS, {"input": "Слова", "voice": "Serena"}, "пресет"),
    ("tts", TTS, {"input": "Слова", "voice": "ryan", "response_format": "mp3"}, "WAV"),
    ("tts", TTS, {"input": "Слова", "voice": "ryan", "instructions": 1}, "ремарку"),
    ("tts", TTS, {"input": "Слова", "voice": "ryan", "audio": "voice.wav"}, "текстовые входы"),
    ("tts", "qwen3_tts_base", {"input": "Слова", "voice": "serena"}, "роль tts"),
    ("music", SFX, {"prompt": "Шум", "duration": 2}, "роль music"),
    ("sfx", MUSIC, {"prompt": "Оркестр", "duration": 2}, "роль sfx"),
    ("sfx", SFX, {"prompt": "Шум", "duration": 0.5}, "от 1 до 120"),
    ("music", MUSIC, {"prompt": "Оркестр", "duration": 121}, "от 1 до 120"),
])
def test_audio_preflight_rejects_unconfirmed_modes(audio_worker, role, model, params, reason):
    provider, root = audio_worker
    problems = provider.preflight_unit(_unit(role, model, **params), {})
    assert reason in problems[0]
    assert not _submitted(root)


@pytest.mark.parametrize(("prompt", "reason"), [
    ("foreign", "не относится"), ("duplicate", "один финальный файл"), ("truncated", "повреждённый WAV"),
    ("too short", "отличается от согласованной"),
])
def test_worker_rejects_unconfirmed_or_damaged_sound(audio_worker, prompt, reason):
    provider, _ = audio_worker
    prepared = _prepared(provider, _unit("sfx", SFX, prompt=prompt, duration=2), "sound")
    provider.submit(SFX, prepared)
    result = provider.wait("sound", interval_sec=0.05)
    assert result["status"] == "failed" and reason in result["error"]
    assert not (provider.state / "jobs" / "sound.wav").exists()


def test_wav_receipt_recovers_the_only_verified_output_and_blocks_orphan_replay(audio_worker, tmp_path):
    provider, root = audio_worker
    prepared = _prepared(provider, _unit("sfx", SFX, prompt="Удар", duration=1), "orphan-audio")
    provider.submit(SFX, prepared)
    assert provider.wait("orphan-audio", interval_sec=0.05)["status"] == "completed"
    provider.stop_worker()
    _until(provider.worker_status, lambda value: value["status"] == "stopped")
    record_path = provider.state / "jobs" / "orphan-audio.json"
    stored = read_record(record_path)
    staged = record_path.with_suffix(".wav")
    staged.write_bytes(b"broken copy")
    write_record(record_path, {**stored, "status": "running"})
    assert provider.job_status_snapshot("orphan-audio")["status"] == "completed"
    assert provider.poll("orphan-audio")["status"] == "completed"
    copied = provider.download("orphan-audio", tmp_path / "restored.wav")
    assert file_digest(copied) == stored["sha256"]
    record_path.unlink()
    record_path.with_suffix(".dispatch").unlink()
    staged.unlink()
    assert provider.poll("orphan-audio")["status"] == "unknown"
    with pytest.raises(ProviderError, match="без записи"):
        provider.submit(SFX, prepared)
    assert len(_submitted(root)) == 1


def test_recovery_cannot_publish_a_non_wav_with_a_matching_checksum(tmp_path):
    source = tmp_path / "media" / "cf-broken.wav"
    source.parent.mkdir()
    source.write_bytes(b"bogus")
    record_path = tmp_path / "jobs" / "broken.json"
    record = {"status": "running", "attempt_id": "broken", "prepared": {"media_constraints": {"extension": ".wav"}},
              "result_receipt": {"source": source.relative_to(tmp_path).as_posix(), "sha256": file_digest(source)}}
    assert wangp_request.recover_record(tmp_path, record_path, record)["status"] == "unknown"
