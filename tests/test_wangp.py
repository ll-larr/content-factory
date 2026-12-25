from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest

from factory.providers import get_provider, wangp, wangp_request
from factory.providers.base import ProviderError


FAKE_API = '''
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace


class Session:
    def __init__(self, root, output, library):
        self.root, self.output, self.library = root, output, library

    def get_model_schema(self, model):
        return {"metadata": {"model_type": model, "main_output": ["image"],
                "media_inputs": {"image": {"reference": True, "start": True}}}}

    def get_model_def(self, model):
        return {"vae_block_size": 16, "image_ref_choices": {"choices": [["Reference", "I"]]},
                "one_image_ref_needed": model == "reference-required"}

    def get_model_availability(self, model):
        return {"status": "partial" if model == "partial" else "available", "available": model != "partial"}

    def get_default_settings(self, model):
        return {"num_inference_steps": 8, "seed": 1}

    def list_model_metadata(self, **kwargs):
        return [{**self.get_model_schema("image-model")["metadata"], "availability": {"available": True}}]

    def list_loras(self, model):
        return {"supported": True, "loras": ["tint.safetensors"]}

    def submit_task(self, settings, callbacks):
        with (self.root / "calls.jsonl").open("a", encoding="utf-8") as exchange:
            exchange.write(json.dumps(settings) + "\\n")
        return Job(self, settings, callbacks)

    def close(self):
        pass


class SessionWithLoraDir(Session):
    def get_lora_dir(self, model):
        return str(self.library / "image")


class Job:
    def __init__(self, session, settings, callbacks):
        self.done = False
        self.cancelled = False
        self.value = None

        def finish():
            callbacks.on_progress(SimpleNamespace(phase="inference", progress=30))
            if settings["prompt"] == "oom":
                self.value = SimpleNamespace(success=False, cancelled=False, generated_files=[],
                                             errors=[SimpleNamespace(stage="generation", message="CUDA out of memory")])
                self.done = True
                return
            if settings["prompt"] in {"hold", "race"}:
                while not (session.root / "release").exists():
                    if self.cancelled and settings["prompt"] != "race":
                        self.value = SimpleNamespace(success=False, cancelled=True, errors=[], generated_files=[])
                        self.done = True
                        return
                    time.sleep(0.01)
            stem = "cf-another-attempt" if settings["prompt"] == "foreign" else settings["output_filename"]
            if settings["prompt"] == "jpeg":
                output = session.output / (stem + "(2).jpeg")
                output.write_bytes((session.root / "sample.jpg").read_bytes())
            else:
                output = session.output / (stem + ".png")
                output.write_bytes((session.root / "sample.png").read_bytes())
            files = [str(output)] if settings["prompt"] != "ambiguous" else [str(output), str(output)]
            self.value = SimpleNamespace(success=True, cancelled=False, errors=[], generated_files=files)
            self.done = True

        threading.Thread(target=finish, daemon=True).start()

    def cancel(self):
        self.cancelled = True

    def result(self):
        return self.value


def init(*, root, output_dir, cli_args, console_output, console_isatty):
    assert cli_args[0] == "--offline" and cli_args[1] == "--loras"
    with (root / "init-count").open("a") as count:
        count.write("1")
    library = Path(cli_args[2])
    if (root / "use-runtime-api").is_file():
        import wgp

        wgp.library = library
        return Session(root, output_dir, library)
    return SessionWithLoraDir(root, output_dir, library)
'''


FAKE_WGP = '''
WanGP_version = "fixture-1"


def get_lora_dir(model):
    return str(library / "image")
'''


def _until(read, condition, timeout=10):
    until = time.monotonic() + timeout
    while True:
        result = read()
        if condition(result):
            return result
        if time.monotonic() >= until:
            pytest.fail(f"Истекло ожидание состояния: {result}")
        time.sleep(0.05)


def _start(provider):
    provider.start_worker()
    return _until(provider.worker_status, lambda s: s["status"] in {"idle", "unavailable"})


@pytest.fixture
def worker(tmp_path, monkeypatch, request):
    from test_production_plan import png

    root = tmp_path / "installation"
    (root / "shared").mkdir(parents=True)
    (root / "wgp.py").write_text(FAKE_WGP, encoding="utf-8")
    (root / "shared" / "api.py").write_text(FAKE_API, encoding="utf-8")
    if getattr(request, "param", None) == "runtime":
        (root / "use-runtime-api").touch()
    png(root / "sample.png")
    library = tmp_path / "weights"
    (library / "image").mkdir(parents=True)
    (library / "image" / "tint.safetensors").write_bytes(b"fixture adapter")
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_ROOT", str(root))
    monkeypatch.setenv("CONTENT_FACTORY_WANGP_PYTHON", sys.executable)
    monkeypatch.setenv("CONTENT_FACTORY_LORA_DIR", str(library))
    provider = wangp.WanGPProvider(state=tmp_path / "state")
    try:
        yield provider, root, library
    finally:
        status = provider.worker_status()
        if status["status"] in {"idle", "busy"}:
            try:
                provider.stop_worker()
            except ProviderError:
                os.kill(status["pid"], signal.SIGTERM)
            _until(provider.worker_status, lambda s: s["status"] in {"stopped", "unavailable"})


def _unit(prompt="draw", model="image-model", **params):
    return {"item_id": "ep01/storyboard/still", "model": model, "role": "image",
            "params": {"resolution": "640x384", "prompt": prompt, **params}}


def _prepared(provider, unit, attempt):
    request = provider.prepare(unit, attempt)
    assert not request["problems"], request["problems"]
    return request["params"]


def _submitted(root: Path) -> list[dict]:
    file = root / "calls.jsonl"
    return [json.loads(row) for row in file.read_text().splitlines()] if file.exists() else []


@pytest.mark.parametrize(("aspect", "width", "height"), [("16:9", 832, 480), ("9:16", 480, 832)])
def test_worker_prepares_480p_with_exact_wan_dimensions(worker, aspect, width, height):
    provider, root, _ = worker
    assert _start(provider)["status"] == "idle"
    prepared = _prepared(provider, _unit(resolution="480p", aspect_ratio=aspect), "preset-480p")["prepared"]
    assert prepared["settings"]["resolution"] == f"{width}x{height}"
    assert prepared["media_constraints"] == {"extension": ".png", "width": width, "height": height}
    assert _submitted(root) == []


def test_480p_respects_wan_model_grid_and_source_geometry():
    params = {"resolution": "480p", "aspect_ratio": "16:9"}
    with pytest.raises(wangp_request.RequestError, match="сетку"):
        wangp_request._dimensions(params, {"vae_block_size": 64}, {}, None)
    with pytest.raises(wangp_request.RequestError, match="Источник 1280x720 изменит размер"):
        wangp_request._dimensions(params, {}, {}, {"width": 1280, "height": 720})


def test_subprocess_reuses_session_and_recovers_lost_response_and_restart(worker, tmp_path):
    provider, root, _ = worker
    assert get_provider("wangp").name == "wangp"
    assert provider.prepare(_unit(), "idle-check")["problems"]
    assert not (root / "init-count").exists()
    status = _start(provider)
    assert status["status"] == "idle"
    assert provider.list_models()[0]["version"] == "fixture-1"
    assert _start(provider)["pid"] == status["pid"]

    first = _prepared(provider, _unit(), "first")
    provider.submit("image-model", first)  # Ответ клиент потерял до записи внешнего ID.
    client = wangp.WanGPProvider(state=provider.state)
    assert client.job_id_for_attempt("first") == "first"
    assert client.wait("first", timeout_sec=10)["status"] == "completed"
    assert client.download("first", tmp_path / "still.png").read_bytes() == (root / "sample.png").read_bytes()
    assert client.submit("image-model", first) == "first"
    with pytest.raises(ProviderError, match="другой запрос"):
        client.submit("image-model", {**first, "prepared": {**first["prepared"], "settings": {}}})
    assert len(_submitted(root)) == 1

    hanging = _prepared(provider, _unit("hold"), "hanging")
    provider.submit("image-model", hanging)
    _until(lambda: provider.poll("hanging"), lambda s: s.get("progress") == 30)
    with pytest.raises(ProviderError, match="Дождитесь"):
        provider.stop_worker()
    os.kill(status["pid"], signal.SIGTERM)
    _until(provider.worker_status, lambda s: s["status"] == "stopped")
    assert provider.poll("hanging")["status"] == "unknown"
    assert _start(provider)["status"] == "idle"
    assert provider.submit("image-model", hanging) == "hanging"
    assert provider.poll("hanging")["status"] == "unknown"
    assert provider.poll("first")["status"] == "completed"
    assert len(_submitted(root)) == 2
    assert (root / "init-count").read_text() == "11"


@pytest.mark.parametrize("worker", ["session", "runtime"], indirect=True)
def test_preflight_lora_and_cancel_preserve_final_status(worker):
    provider, root, library = worker
    assert _start(provider)["status"] == "idle"
    assert "неполный комплект" in provider.prepare(_unit(model="partial"), "partial")["problems"][0]
    assert "сетку" in provider.prepare(_unit(resolution="641x384"), "size")["problems"][0]
    rows = provider.list_loras("image-model")
    entry, = rows
    assert entry["file"] == "image/tint.safetensors"
    assert str(library) not in json.dumps(rows)
    prepared = _prepared(provider, _unit(lora=[{**entry, "strength": 0.6}]), "lora")
    assert prepared["prepared"]["settings"]["activated_loras"] == ["tint.safetensors"]
    assert prepared["prepared"]["settings"]["loras_multipliers"] == "0.6"
    (library / entry["file"]).write_bytes(b"different adapter")
    provider.submit("image-model", prepared)
    invalid = provider.wait("lora", timeout_sec=10)
    assert invalid["status"] == "failed" and "Файл LoRA изменился" in invalid["error"]
    assert not _submitted(root)

    queued = _prepared(provider, _unit("draw"), "queued")
    race = _prepared(provider, _unit("race"), "race")
    provider.submit("image-model", race)
    _until(lambda: provider.poll("race"), lambda s: s.get("progress") == 30)
    provider.submit("image-model", queued)
    assert provider.cancel("queued")["status"] == "cancelled"
    assert provider.cancel("race")["status"] == "cancelling"
    (root / "release").touch()
    assert provider.wait("race", timeout_sec=10)["status"] == "completed"
    assert len(_submitted(root)) == 1
    (root / "release").unlink()
    hold = _prepared(provider, _unit("hold"), "cancelled")
    provider.submit("image-model", hold)
    _until(lambda: provider.poll("cancelled"), lambda s: s.get("progress") == 30)
    assert provider.cancel("cancelled")["status"] == "cancelling"
    assert provider.wait("cancelled", timeout_sec=10)["status"] == "cancelled"


def test_ambiguous_generation_result_is_rejected(worker):
    provider, _, _ = worker
    assert _start(provider)["status"] == "idle"
    provider.submit("image-model", _prepared(provider, _unit("ambiguous"), "ambiguous"))
    assert provider.wait("ambiguous", timeout_sec=10)["status"] == "failed"
    provider.submit("image-model", _prepared(provider, _unit("oom"), "oom"))
    assert "нехватка памяти" in provider.wait("oom", timeout_sec=10)["error"]


def test_worker_delivers_a_single_jpeg_from_the_attempt_filename(worker, tmp_path, make_still):
    from factory.ffmpeg_tools import PNG_MAGIC, ensure_png
    from factory.takes import inspect_media

    provider, root, _ = worker
    expected = make_still(root / "sample.jpg").read_bytes()
    assert _start(provider)["status"] == "idle"
    provider.submit("image-model", _prepared(provider, _unit("jpeg"), "jpeg"))
    status = provider.wait("jpeg", timeout_sec=10)
    assert status["status"] == "completed", status
    fetched = provider.download("jpeg", tmp_path / "canonical.png")
    assert fetched.read_bytes() == expected
    assert ensure_png(fetched).read_bytes().startswith(PNG_MAGIC)
    frame = inspect_media(fetched, "frame")
    assert (frame["width"], frame["height"], frame["video_codec"]) == (512, 288, "png")
    assert len(_submitted(root)) == 1


@pytest.mark.parametrize("suffix", [".jpg", ".png", ".webp"])
def test_worker_prepares_a_local_start_frame(worker, tmp_path, make_still, suffix):
    provider, _, _ = worker
    start = make_still(tmp_path / ("start" + suffix))
    assert _start(provider)["status"] == "idle"
    prepared = _prepared(provider, _unit(start_frame=str(start), resolution="512x288"), "with-start")
    assert prepared["prepared"]["settings"]["image_start"] == str(start.resolve())
    assert prepared["prepared"]["settings"]["image_prompt_type"] == "S"


@pytest.mark.parametrize(("source_suffix", "result_suffix"), [(".png", ".jpg"), (".bmp", ".png")])
def test_worker_result_check_rejects_a_mismatched_image_suffix(tmp_path, make_still, source_suffix, result_suffix):
    source = make_still(tmp_path / ("result" + source_suffix))
    result = source.rename(source.with_suffix(result_suffix))
    with pytest.raises(wangp_request.RequestError):
        wangp_request.check_result(result, {"extension": ".png"})


def test_worker_refuses_lookalike_result_from_another_attempt(worker):
    provider, _, _ = worker
    assert _start(provider)["status"] == "idle"
    provider.submit("image-model", _prepared(provider, _unit("foreign"), "foreign"))
    assert provider.wait("foreign", timeout_sec=10)["status"] == "failed"


def test_queued_job_is_not_replayed_when_the_previous_worker_died(worker):
    provider, root, _ = worker
    started = _start(provider)
    queued = _prepared(provider, _unit(), "queued-by-dead-worker")
    hold = _prepared(provider, _unit("hold"), "holding")
    provider.submit("image-model", hold)
    _until(lambda: provider.poll("holding"), lambda state: state.get("progress") == 30)
    provider.submit("image-model", queued)
    os.kill(started["pid"], signal.SIGTERM)
    _until(provider.worker_status, lambda s: s["status"] == "stopped")
    assert provider.poll("queued-by-dead-worker")["status"] == "cancelled"
    assert _start(provider)["status"] == "idle"
    assert provider.poll("queued-by-dead-worker")["status"] == "cancelled"
    assert len(_submitted(root)) == 1


@pytest.mark.parametrize("worker", ["session", "runtime"], indirect=True)
def test_unlisted_lora_under_a_model_directory_is_not_admitted(worker):
    import hashlib

    provider, _, library = worker
    assert _start(provider)["status"] == "idle"
    adapter = library / "image" / "unlisted.safetensors"
    adapter.write_bytes(b"fixture")
    digest = hashlib.sha256(adapter.read_bytes()).hexdigest()
    result = provider.prepare(_unit(lora=[{"file": "image/unlisted.safetensors", "strength": 0.6,
                                           "sha256": digest}]), "unlisted")
    assert "отсутствует в списке" in result["problems"][0]


def test_lora_public_directory_takes_precedence_over_the_loaded_runtime(monkeypatch, tmp_path):
    module = ModuleType("wgp")
    module.__file__ = str(tmp_path / "wgp.py")
    module.get_lora_dir = lambda model: pytest.fail("Вызван каталог из wgp.py при наличии метода сессии")
    monkeypatch.setitem(sys.modules, "wgp", module)
    session = SimpleNamespace(get_lora_dir=lambda model: Path("weights") / model)

    assert wangp_request.lora_collection(session, "image", tmp_path) == (tmp_path / "weights/image").resolve()

    session.get_lora_dir = lambda model: None
    with pytest.raises(wangp_request.RequestError, match="не подтвердил каталог LoRA"):
        wangp_request.lora_collection(session, "image", tmp_path)


@pytest.mark.parametrize("origin", [None, "foreign/wgp.py", "installation/copy.py"])
def test_lora_fallback_requires_the_already_loaded_wgp_from_the_installation(monkeypatch, tmp_path, origin):
    root = tmp_path / "installation"
    root.mkdir()
    (root / "wgp.py").write_text('def get_lora_dir(model):\n    return "weights/image"\n', encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    if origin is None:
        monkeypatch.delitem(sys.modules, "wgp", raising=False)
    else:
        module = ModuleType("wgp")
        module.__file__ = str(tmp_path / origin)
        module.get_lora_dir = lambda model: pytest.fail("Вызван каталог из другого файла")
        monkeypatch.setitem(sys.modules, "wgp", module)

    with pytest.raises(wangp_request.RequestError, match="не подтвердил каталог LoRA"):
        wangp_request.lora_collection(object(), "image", root)
    if origin is None:
        assert "wgp" not in sys.modules


def test_model_requires_exactly_one_reference(worker):
    provider, root, _ = worker
    assert _start(provider)["status"] == "idle"
    model = "reference-required"
    ref = str(root / "sample.png")
    for refs in ([], [ref, ref]):
        assert "ровно один" in " ".join(provider.prepare(_unit(model=model, refs=refs), "check-refs")["problems"])
    accepted = _prepared(provider, _unit(model=model, refs=[ref]), "one-ref")
    assert accepted["prepared"]["settings"]["image_refs"] == [ref]
    assert not _submitted(root)


def test_missing_record_does_not_repeat_generation_and_copy_can_resume(worker, tmp_path):
    provider, root, _ = worker
    assert _start(provider)["status"] == "idle"
    prepared = _prepared(provider, _unit(), "keep-receipt")
    provider.submit("image-model", prepared)
    assert provider.wait("keep-receipt", timeout_sec=10)["status"] == "completed"
    record = provider.state / "jobs" / "keep-receipt.json"
    record.with_suffix(".png").unlink()
    copied = provider.download("keep-receipt", tmp_path / "restored.png")
    assert copied.read_bytes() == (root / "sample.png").read_bytes()
    record.unlink()
    assert provider.poll("keep-receipt")["status"] == "unknown"
    with pytest.raises(ProviderError, match="без записи"):
        provider.submit("image-model", prepared)
    assert len(_submitted(root)) == 1


def test_model_input_and_frame_grid_use_documented_roles(monkeypatch, tmp_path):
    meta = {"model_type": "video-model", "main_output": ["video"], "fps": 24,
            "sliding_window": True, "frames_minimum": 5, "frames_steps": 4,
            "media_inputs": {"image": {"start": True}, "audio": {"prompt": True}}}

    class Video:
        def get_model_schema(self, name):
            return {"metadata": meta}

        def get_model_def(self, name):
            return {"frames_offset": 1, "audio_prompt_type_sources": [("Primary source", "A")]}

        def get_default_settings(self, name):
            return {"seed": 42}

        def get_model_availability(self, name):
            return {"status": "available", "available": True}

    def facts(path, kind):
        return {"width": 640, "height": 384} if kind == "image" else {"duration_s": 1}

    monkeypatch.setattr(wangp_request, "_facts", facts)
    start, wav = tmp_path / "start.png", tmp_path / "v1.wav"
    start.write_bytes(b"frame")
    wav.write_bytes(b"speech")
    unit = {"model": "video-model", "role": "video", "params": {
        "prompt": "Персонаж говорит", "start_frame": str(start), "audio": str(wav),
        "fps": 24, "num_frames": 49, "duration": 49 / 24, "resolution": "640x384"}}

    def prepare():
        return wangp_request.prepare_request(Video(), tmp_path, None, tmp_path, "verified", unit, "sample")

    settings = prepare()["settings"]
    assert settings["audio_guide"] == str(wav)
    assert settings["audio_prompt_type"] == "A"
    assert settings["image_start"] == str(start)
    assert settings["video_length"] == 49
    assert "video_guide" not in settings

    unit["params"]["end_frame"] = str(start)
    with pytest.raises(ValueError, match="конечному кадру"):
        prepare()
    unit["params"].pop("end_frame")
    unit["params"]["num_frames"] = 48
    with pytest.raises(ValueError, match="Ближайшее большее допустимое число — 49"):
        prepare()
    unit["params"]["num_frames"] = 49
    meta["media_inputs"]["audio"]["prompt"] = False
    with pytest.raises(ValueError, match="аудиовход"):
        prepare()


@pytest.mark.parametrize("sources", [None, {"selection": ["", "A", "XA", "CAB"]}])
@pytest.mark.parametrize("role", ["lipsync", "video"])
def test_infinitetalk_documented_single_voice_inputs(monkeypatch, tmp_path, role, sources):
    model = "infinitetalk"
    definition = {"any_audio_prompt": True, "audio_prompt_choices": True,
                  "guide_custom_choices": {"choices": [("Image", "KI"), ("Sparse video", "RUV"),
                                                      ("Video to video", "GUV")]}}
    if sources is not None:
        definition["audio_prompt_type_sources"] = sources
    meta = {"model_type": model, "main_output": ["video"], "base_model_type": "infinitetalk",
            "fps": 24, "sliding_window": True, "frames_minimum": 5, "frames_steps": 4,
            "media_inputs": {"image": {"start": True, "end": False, "reference": True},
                             "video": {"control": True, "continue": True},
                             "audio": {"prompt": True, "output": True}}}

    class Video:
        def get_model_schema(self, name):
            return {"metadata": meta}

        def get_model_def(self, name):
            return definition

        def get_default_settings(self, name):
            return {"seed": 42, "video_prompt_type": "0KI"}

        def get_model_availability(self, name):
            return {"status": "available", "available": True}

    def facts(path, kind):
        return {"width": 640, "height": 384, "avg_frame_rate": "24/1", "nb_frames": "49",
                "duration_s": 1 if kind == "audio" else 49 / 24}

    monkeypatch.setattr(wangp_request, "_facts", facts)
    visual = tmp_path / ("source.mp4" if role == "lipsync" else "start.png")
    wave = tmp_path / "v1.wav"
    visual.write_bytes(b"video input")
    wave.write_bytes(b"speech input")
    unit = {"model": model, "role": role, "params": {
        "prompt": "Персонаж произносит реплику", "audio": str(wave), "duration": 49 / 24,
        "fps": 24, "num_frames": 49, "resolution": "640x384",
        ("video" if role == "lipsync" else "start_frame"): str(visual)}}

    def prepare():
        return wangp_request.prepare_request(Video(), tmp_path, None, tmp_path, "pinned", unit, "sample")

    settings = prepare()["settings"]
    assert settings["audio_guide"] == str(wave)
    assert settings["audio_prompt_type"] == "A"
    if role == "lipsync":
        assert settings["video_guide"] == str(visual)
        assert settings["video_prompt_type"] == "GUV"
        assert settings["image_prompt_type"] == ""
        assert "video_source" not in settings
    else:
        assert settings["image_refs"] == [str(visual)]
        assert settings["video_prompt_type"] == "KI"
        assert "image_start" not in settings
    if role == "lipsync":
        pending = {**unit, "params": {"audio_offset": 0.25}, "pending_media": {"video": 1, "audio": 1}}
        probe = wangp_request.prepare_request(Video(), tmp_path, None, tmp_path, "pinned", pending, "preflight")
        assert probe["settings"]["video_guide"] == "planned:video:0"
        assert "resolution" not in probe["settings"]
        pending["params"]["resolution"] = "641x384"
        with pytest.raises(ValueError, match="сетку"):
            wangp_request.prepare_request(Video(), tmp_path, None, tmp_path, "pinned", pending, "preflight")
    definition["multi_speakers_only"] = True
    with pytest.raises(ValueError, match="аудиовход|роль lipsync"):
        prepare()
