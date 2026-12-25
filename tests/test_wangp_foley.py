from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import wave

import pytest

from factory.providers import wangp_foley as foley
from factory.providers.local_state import file_digest
from factory.providers.wangp_request import RequestError


VERSION = "13.141"
TOOLS = {tool: shutil.which(tool) for tool in ("ffmpeg", "ffprobe")}


class Handler:
    def __init__(self, files: Path, name: str):
        self.files = files
        self.name = name
        self.server_config = {"video_container": "mp4"}
        self.files_locator = self
        self.enabled = True

    def query_audio_processor_def(self):
        return {"name": self.name}

    def config(self):
        return {"mode": 1}

    def query_download_defs(self, *, enabled_only):
        assert enabled_only
        return [{"sourceFolderList": [self.name], "fileList": [["model.bin", "encoder.bin"]]}]

    def locate_file(self, name, *, error_if_none):
        assert not error_if_none
        path = self.files / name
        return str(path) if path.is_file() else None

    def download(self, *args, **kwargs):
        pytest.fail("Проверка доступности не должна запрашивать загрузку весов")


@pytest.fixture
def api(tmp_path, monkeypatch):
    handlers = {model: Handler(tmp_path / "models", name)
                for model, name in (("mmaudio", "MMAudio"), ("prismaudio", "PrismAudio"), ("custom", "Custom"))}
    for handler in handlers.values():
        folder = handler.files / handler.name
        folder.mkdir(parents=True)
        for name in ("model.bin", "encoder.bin"):
            (folder / name).write_bytes(b"local fixture")
    registry = SimpleNamespace(
        AUDIO_PROCESSOR_TYPE_SOUNDTRACK="soundtrack", handler_enabled=lambda handler: handler.enabled,
        method_metadata=lambda method: {"handler": handlers.get(method), "types": ["soundtrack"],
                                        "needs_prompt": method != "custom", "needs_audio_source": method == "custom"},
        validate_method=lambda *args, **kwargs: "",
    )

    def import_installed(name):
        if name == "postprocessing.audio_processors":
            return registry
        assert name in {"postprocessing.mmaudio.mmaudio", "data_utils.v2a_utils.feature_utils_288", "PrismAudio.models"}
        return object()

    monkeypatch.setattr(foley, "import_module", import_installed)
    monkeypatch.setattr(foley.shutil, "which", lambda name: TOOLS[name] or f"local-{name}")
    session = SimpleNamespace(submit_audio_remux=lambda *args, **kwargs: pytest.fail("Неожиданный запуск API"))
    return session, registry, handlers


def _unit(video=None, *, model="mmaudio", prompt="boots on wet iron", version=VERSION, duration=2.0):
    return {"model": model, "role": "foley", "version": version,
            "params": {"video": str(video) if video is not None else None, "prompt": prompt, "duration": duration}}


def _ffmpeg(*args):
    subprocess.run([TOOLS["ffmpeg"], "-hide_banner", "-loglevel", "error", "-nostdin", *args],
                   capture_output=True, check=True, timeout=15)


@pytest.fixture
def clip(tmp_path):
    if not all(TOOLS.values()):
        pytest.skip("Для проверки медиа требуются локальные ffmpeg и ffprobe")
    path = tmp_path / "Принятый отрезок.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=size=64x64:rate=25:duration=2",
            "-c:v", "mpeg4", "-threads", "1", str(path))
    return path


def test_catalog_displays_registered_processors_and_missing_assets(api):
    session, _, handlers = api
    prism = handlers["prismaudio"]
    (prism.files / prism.name / "encoder.bin").write_bytes(b"")
    rows = {row["model"]: row for row in foley.discover(session, version=VERSION)}
    assert set(rows) == {"mmaudio", "prismaudio"}
    for row in rows.values():
        assert row["provider"] == "wangp" and row["roles"] == ["foley"] and row["version"] == VERSION
        assert row["capabilities"]["supports_video_input"] and row["capabilities"]["output_format"] == "wav"
    assert rows["mmaudio"]["available"] is True and rows["mmaudio"]["name"] == "MMAudio"
    assert rows["prismaudio"]["available"] is False and rows["prismaudio"]["availability_status"] == "partial"
    assert "PrismAudio/encoder.bin" in rows["prismaudio"]["reason"]

    (prism.files / prism.name / "model.bin").unlink()
    assert foley.discover(session, version=VERSION)[1]["availability_status"] == "missing"
    handlers.pop("prismaudio")
    assert [row["model"] for row in foley.discover(session, version=VERSION)] == ["mmaudio"]


def test_catalog_and_prepare_require_local_python_api_and_dependencies(api):
    session, registry, _ = api
    registry.validate_method = lambda *args, **kwargs: "PrismAudio Python dependencies are missing: jax"
    assert all(row["reason"].endswith("jax") and not row["available"] for row in foley.discover(session, version=VERSION))
    with pytest.raises(RequestError, match="jax"):
        foley.prepare(session, _unit(), "preflight", version=VERSION)
    assert all(row["availability_status"] == "unsupported"
               for row in foley.discover(SimpleNamespace(), version=VERSION))


def test_discovery_leaves_other_models_available_when_old_registry_lacks_metadata(api, monkeypatch):
    session, registry, _ = api
    current_metadata = registry.method_metadata
    registry.method_metadata = lambda model: None if model == "prismaudio" else current_metadata(model)
    assert [row["model"] for row in foley.discover(session, version=VERSION)] == ["mmaudio"]

    monkeypatch.setattr(foley, "import_module", lambda _: SimpleNamespace())
    assert foley.discover(session, version=VERSION) == []


def test_planned_dependency_needs_no_file_and_cannot_be_dispatched(api, tmp_path):
    session, _, _ = api
    unit = {**_unit(duration=None), "pending_media": {"video": 1}}
    prepared = foley.prepare(session, unit, "preflight", version=VERSION)
    assert prepared["settings"]["video_source"] is None
    assert prepared["media_constraints"] == {"extension": ".wav"}
    with pytest.raises(RequestError, match="принятым MP4"):
        foley.submit(session, prepared["settings"], callbacks=None, state=tmp_path / "state", attempt_id="preflight")
    with pytest.raises(RequestError, match="локальный MP4"):
        foley.prepare(session, unit, "real-attempt", version=VERSION)
    unit["params"]["duration"] = 0.5
    with pytest.raises(RequestError, match="1 секунды"):
        foley.prepare(session, unit, "preflight", version=VERSION)
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("video", ["relative.mp4", "https://example.test/video.mp4", "\\\\server\\share\\video.mp4"])
def test_rejects_nonlocal_or_relative_video(api, video):
    session, _, _ = api
    with pytest.raises(RequestError, match="локальный MP4"):
        foley.prepare(session, _unit(video), "attempt", version=VERSION)


def test_requires_prompt_and_current_version(api):
    session, _, _ = api
    with pytest.raises(RequestError, match="подсказку"):
        foley.prepare(session, _unit(prompt=" \n"), "attempt", version=VERSION)
    with pytest.raises(RequestError, match="Версия WanGP"):
        foley.prepare(session, _unit(version="13.140"), "attempt", version=VERSION)


@pytest.mark.parametrize("container", ["mp4", "mkv"])
def test_native_callback_and_checked_wav_from_this_attempt(api, clip, tmp_path, container):
    session, _, handlers = api
    handlers["mmaudio"].server_config["video_container"] = container
    state = tmp_path / "local_post"
    original = file_digest(clip)
    progress = []
    callbacks = SimpleNamespace(on_progress=progress.append)

    def submit_audio_remux(video_source, *, postprocess_audio, postprocess_audio_prompt, repeat_generation,
                           callbacks, client_id, api_options):
        staged = Path(video_source)
        assert staged == state / "foley" / "cf-attempt_post.mp4"
        assert file_digest(staged) == original
        assert (postprocess_audio, postprocess_audio_prompt, repeat_generation) == ("mmaudio", "boots on wet iron", 1)
        assert client_id == "cf-attempt" and api_options["suppress_source_audio"]
        callbacks.on_progress(42)
        native = state / "media" / f"{staged.stem}.{container}"
        _ffmpeg("-i", str(staged), "-f", "lavfi", "-i", "sine=frequency=700:duration=2",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", str(native))
        return SimpleNamespace(result=lambda: SimpleNamespace(success=True, generated_files=[str(native)]))

    session.submit_audio_remux = submit_audio_remux
    prepared = foley.prepare(session, _unit(clip, duration=5.0), "attempt", version=VERSION)
    job = foley.submit(session, prepared["settings"], callbacks=callbacks, state=state, attempt_id="attempt")
    result = job.result()
    assert result.success is True and progress == [42]
    output = foley.stage_result(state, "attempt", result.generated_files, prepared)
    foley.cleanup_input(state, "attempt")
    assert output == state / "media" / "cf-attempt.wav"
    assert list((state / "media").iterdir()) == [output] and not list((state / "foley").iterdir())
    assert file_digest(clip) == original
    with wave.open(str(output), "rb") as wav:
        assert wav.getsampwidth() == 2
        assert wav.getnframes() / wav.getframerate() == pytest.approx(2.0, abs=0.10)


def test_attempt_cannot_reuse_existing_output_or_changed_input(api, clip, tmp_path):
    session, _, _ = api
    state = tmp_path / "state"
    prepared = foley.prepare(session, _unit(clip), "attempt", version=VERSION)
    media = state / "media"
    media.mkdir(parents=True, mode=0o700)
    old = media / "cf-attempt_post.mp4"
    old.write_bytes(b"old")
    with pytest.raises(RequestError, match="этой попытки фоли"):
        foley.submit(session, prepared["settings"], callbacks=None, state=state, attempt_id="attempt")
    assert old.read_bytes() == b"old"
    old.unlink()
    clip.write_bytes(b"changed after prepare")
    with pytest.raises(RequestError, match="изменилось после подготовки"):
        foley.submit(session, prepared["settings"], callbacks=None, state=state, attempt_id="attempt")
    assert not list((state / "foley").iterdir())


def test_rejects_unconfirmed_and_ambiguous_files(api, clip, tmp_path):
    session, _, _ = api
    state = tmp_path / "state"
    media = state / "media"
    media.mkdir(parents=True)
    expected = media / "cf-attempt_post.mp4"
    wrong = media / "cf-attempt-other_post.mp4"
    outside = tmp_path / expected.name
    for path in (expected, wrong, outside):
        shutil.copyfile(clip, path)
    prepared = foley.prepare(session, _unit(clip), "attempt", version=VERSION)
    for paths in ([], [wrong], [outside], [expected, wrong], [Path(expected.name)], [clip]):
        with pytest.raises(RequestError, match="не подтверждено"):
            foley.stage_result(state, "attempt", paths, prepared)
    assert not list(media.glob("*.wav"))


def test_result_needs_extractable_audio_and_matching_duration(api, clip, tmp_path):
    session, _, _ = api
    state = tmp_path / "state"
    media = state / "media"
    media.mkdir(parents=True)
    native = media / "cf-attempt_post.mp4"
    prepared = foley.prepare(session, _unit(clip), "attempt", version=VERSION)
    shutil.copyfile(clip, native)
    with pytest.raises(RequestError, match="извлечь звуковую дорожку"):
        foley.stage_result(state, "attempt", [native], prepared)
    native.unlink()
    _ffmpeg("-i", str(clip), "-f", "lavfi", "-i", "sine=frequency=700:duration=0.5",
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", str(native))
    with pytest.raises(RequestError, match="Длительность WAV"):
        foley.stage_result(state, "attempt", [native], prepared)
    assert list(media.iterdir()) == [native]
