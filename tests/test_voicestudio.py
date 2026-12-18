from __future__ import annotations

import io
import json
import wave

import pytest

from factory.providers import get_provider, voicestudio
from factory.providers.base import ProviderError


def wav_bytes() -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x01\x02" * 240)
    return stream.getvalue()


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_URL", "http://localhost:3900")
    provider = voicestudio.VoiceStudioProvider(state=tmp_path / "voice")
    calls = []
    data = {"engines": [
        {"id": "first", "available": True, "supports_cloning": True, "supports_instruct": True},
        {"id": "second", "available": True, "supports_cloning": True, "supports_instruct": False},
        {"id": "off", "available": False},
    ], "voices": [
        {"voice_id": "v1", "name": "Тот же голос", "type": "profile"},
        {"voice_id": "v2", "name": "Тот же голос", "type": "profile"},
        {"voice_id": "alloy", "name": "Alias", "type": "openai_alias"},
    ]}

    def fake(method, route, payload=None):
        calls.append((method, route, payload))
        return json.dumps(data).encode() if method == "GET" else wav_bytes()

    monkeypatch.setattr(provider, "_http", fake)
    return provider, data, calls


def _unit(model="first", voice="v1", **params):
    return {"role": "tts", "model": model, "params": {
        "model": model, "voice": voice, "input": "Реплика.", "response_format": "wav", **params}}


def test_catalog_and_exact_requests_with_two_independent_engines(service, tmp_path):
    provider, _, calls = service
    assert get_provider("voicestudio").name == "voicestudio"
    assert [profile["id"] for profile in provider.catalog()["profiles"]] == ["v1", "v2"]
    first = provider.prepare(_unit(instructions="Тихо"), "take-one")
    second = provider.prepare(_unit("second", "v2"), "take-two")
    assert first["problems"] == second["problems"] == []
    provider.submit("first", first["params"])
    provider.submit("second", second["params"])
    provider.submit("first", first["params"])
    assert [call for call in calls if call[0] == "POST"] == [
        ("POST", "/v1/audio/speech", {"model": "first", "voice": "v1", "input": "Реплика.",
                                       "instructions": "Тихо", "response_format": "wav"}),
        ("POST", "/v1/audio/speech", {"model": "second", "voice": "v2", "input": "Реплика.",
                                       "response_format": "wav"}),
    ]
    client = voicestudio.VoiceStudioProvider(state=provider.state)
    assert client.job_id_for_attempt("take-one") == "take-one"
    assert client.wait("take-one")["status"] == "completed"
    assert client.download("take-one", tmp_path / "generated.wav").read_bytes() == wav_bytes()


@pytest.mark.parametrize("unit", [_unit(voice="alloy"), _unit(voice="Тот же голос"), _unit(voice="missing"),
                                  _unit("off", "v2"), _unit("second", "v2", instructions="тихо")])
def test_unavailable_profile_engine_and_directions_block_before_synthesis(service, unit):
    provider, _, calls = service
    assert provider.prepare(unit, "take")["problems"]
    assert all(call[0] == "GET" for call in calls)


def test_catalog_revision_and_digest_change_block_before_synthesis(service):
    provider, data, calls = service
    data["voices"][0].update(revision="r1", sha256="a" * 64)
    unit = {**_unit(), "profile_binding": {"revision": "r1", "profile_sha": "a" * 64}}
    prepared = provider.prepare(unit, "take")
    assert prepared["problems"] == []
    data["voices"][0]["sha256"] = "b" * 64
    assert "новую пробу" in provider.prepare(unit, "next")["problems"][0]
    with pytest.raises(ProviderError, match="новую пробу"):
        provider.submit("first", prepared["params"])
    assert all(call[0] == "GET" for call in calls)


def test_lost_synthesis_response_is_durable_and_is_not_replayed(service, monkeypatch):
    provider, _, calls = service
    request = provider._http

    def interrupted(method, path, payload=None):
        if method == "POST":
            calls.append((method, path, payload))
            raise ProviderError("lost response")
        return request(method, path, payload)

    monkeypatch.setattr(provider, "_http", interrupted)
    prepared = provider.prepare(_unit(), "take")["params"]
    provider.submit("first", prepared)
    provider.submit("first", prepared)
    assert provider.poll("take")["status"] == "unknown"
    assert sum(method == "POST" for method, *_ in calls) == 1


def test_truncated_wav_never_becomes_a_candidate(service, monkeypatch, tmp_path):
    provider, _, _ = service
    original = provider._http
    monkeypatch.setattr(provider, "_http", lambda method, *args: wav_bytes()[:-2]
                        if method == "POST" else original(method, *args))
    prepared = provider.prepare(_unit(), "broken")["params"]
    provider.submit("first", prepared)
    assert provider.poll("broken")["status"] == "failed"
    with pytest.raises(ProviderError, match="повреждённый WAV"):
        provider.download("broken", tmp_path / "broken.wav")
    assert not (tmp_path / "broken.wav").exists()


@pytest.mark.parametrize("url", ["http://192.168.1.1:3900", "http://localhost.evil.test", "http://127.0.0.1@evil.test"])
def test_service_address_must_be_loopback(monkeypatch, url):
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_URL", url)
    with pytest.raises(ProviderError, match="локальный адрес"):
        voicestudio._endpoint()


def test_http_redirect_is_not_followed(monkeypatch):
    requested = []

    class Redirect:
        status = 302

        def __init__(self, host, port, timeout):
            requested.append((host, port))

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return self

        def read(self, count):
            return b"https://outside.test/audio"

        def close(self):
            pass

    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_URL", "http://localhost:3900")
    monkeypatch.setattr(voicestudio.http.client, "HTTPConnection", Redirect)
    with pytest.raises(ProviderError, match="302"):
        voicestudio.catalog()
    assert requested == [("127.0.0.1", 3900)]


def test_speech_http_negotiates_and_checks_wav_mime(monkeypatch, tmp_path):
    requests = []
    mime = "audio/wav; charset=binary"

    class Response:
        status = 200

        def __init__(self, _host, _port, timeout):
            pass

        def request(self, method, path, *, body, headers):
            requests.append((method, path, json.loads(body), headers))

        def getresponse(self):
            return self

        def getheader(self, name, default=None):
            return mime if name.lower() == "content-type" else default

        def read(self, _count):
            return wav_bytes()

        def close(self):
            pass

    monkeypatch.setattr(voicestudio.http.client, "HTTPConnection", Response)
    monkeypatch.setenv("CONTENT_FACTORY_VOICESTUDIO_URL", "http://127.0.0.1:3900")
    provider = voicestudio.VoiceStudioProvider(state=tmp_path)
    payload = _unit()["params"]
    assert provider._http("POST", "/v1/audio/speech", payload) == wav_bytes()
    assert requests[-1][3]["Accept"] == "audio/wav"
    assert requests[-1][3]["Content-Type"] == "application/json"
    mime = "application/json"
    with pytest.raises(ProviderError, match="Content-Type|формат"):
        provider._http("POST", "/v1/audio/speech", payload)


def test_retained_engine_version_requires_new_probe_before_speech(service):
    provider, data, calls = service
    data["engines"][0]["version"] = "v2"
    assert provider.prepare(_unit(), "unstamped")["problems"]
    unit = {**_unit(), "profile_binding": {"engine_version": "v2"}}
    assert provider.prepare(unit, "matching")["problems"] == []
    data["engines"][0]["version"] = "v3"
    assert "новую пробу" in provider.prepare(unit, "retired")["problems"][0]
    assert all(call[0] == "GET" for call in calls)


def test_interrupt_after_wav_copy_recovers_proven_output_without_replaying(service, monkeypatch, tmp_path):
    provider, _, calls = service
    prepared = provider.prepare(_unit(), "receipt")["params"]
    write = voicestudio.write_record

    def interrupt_when_complete(path, record):
        if record.get("status") == "completed":
            raise OSError("interrupted after copy")
        return write(path, record)

    monkeypatch.setattr(voicestudio, "write_record", interrupt_when_complete)
    with pytest.raises(ProviderError):
        provider.submit("first", prepared)
    monkeypatch.setattr(voicestudio, "write_record", write)
    assert provider.poll("receipt")["status"] == "completed"
    assert provider.download("receipt", tmp_path / "recovered.wav").read_bytes() == wav_bytes()
    provider._record_path("receipt").unlink()
    with pytest.raises(ProviderError, match="без записи"):
        provider.submit("first", prepared)
    assert sum(method == "POST" for method, *_ in calls) == 1
