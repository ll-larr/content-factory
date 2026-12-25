"""Локальный TTS VoiceStudio. Контракт закреплён в knowledge/voicestudio-api.md."""
from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import wave

from factory.providers.base import ProviderError, ProviderJobFailed
from factory.providers.local_jobs import LocalJobs
from factory.providers.local_state import (LockBusy, StateError, attempt_key, digest, file_digest,
                                           lock_file, lock_is_held, private_directory, state_directory, write_atomic,
                                           write_record)


_ALIASES = {"alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer",
            "verse", "default"}
_ERRORS = {
    "ambiguous_voice": "укажите точный ID одного сохранённого профиля",
    "voice_not_found": "сохранённый профиль больше недоступен",
    "model_not_found": "выбранный движок отсутствует в VoiceStudio",
    "model_not_available": "выбранный движок недоступен на этой машине",
    "model_licence_not_accepted": "примите условия модели в VoiceStudio",
}
_MAX_RESPONSE = 128 * 1024 * 1024
_MAX_CATALOG = 4 * 1024 * 1024
_WAV_TYPES = {"audio/wav", "audio/x-wav", "audio/wave"}
_REVISION_WARNING = ("Каталог VoiceStudio может не сообщать ревизию профиля. После изменения "
                     "профиля обновите привязку и примите новую пробу")


def _endpoint() -> tuple[str, str, int]:
    try:
        value = urlsplit(os.environ.get("CONTENT_FACTORY_VOICESTUDIO_URL", "http://127.0.0.1:3900"))
        host = "127.0.0.1" if value.hostname == "localhost" else value.hostname
        if (value.scheme not in {"http", "https"} or host is None or value.username is not None
                or value.password is not None or value.path not in {"", "/"} or value.query or value.fragment
                or not ipaddress.ip_address(host).is_loopback):
            raise ValueError
        return value.scheme, host, value.port or (443 if value.scheme == "https" else 80)
    except ValueError:
        raise ProviderError("VoiceStudio: укажите локальный адрес сервиса, например http://127.0.0.1:3900") from None


def _error_code(payload: bytes) -> str | None:
    try:
        code = json.loads(payload).get("error", {}).get("code")
        return code if isinstance(code, str) else None
    except (UnicodeError, ValueError, AttributeError):
        return None


def _wav_properties(data: bytes) -> dict:
    try:
        with wave.open(io.BytesIO(data), "rb") as sample:
            rate, channels, frames = sample.getframerate(), sample.getnchannels(), sample.getnframes()
            if (min(rate, channels, frames, sample.getsampwidth()) <= 0 or
                    len(sample.readframes(frames)) != frames * channels * sample.getsampwidth()):
                raise ValueError
            return {"sample_rate": rate, "channels": channels, "duration_s": frames / rate}
    except (ValueError, wave.Error, EOFError):
        raise ProviderJobFailed("VoiceStudio вернул пустой или повреждённый WAV") from None


class VoiceStudioProvider(LocalJobs):
    name = "voicestudio"

    def __init__(self, knowledge_dir: Path | str = "knowledge", *, state: Path | None = None):
        super().__init__(state or state_directory(self.name))

    def _http(self, method: str, resource: str, payload: dict | None = None) -> bytes:
        scheme, host, port = _endpoint()
        connection = (http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection)(
            host, port, timeout=300 if method == "POST" else 5)
        key = os.environ.get("CONTENT_FACTORY_VOICESTUDIO_KEY")
        headers = {"Accept": "audio/wav" if method == "POST" else "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            connection.request(method, resource,
                               body=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
                               headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                code = _error_code(response.read(4096))
                detail = _ERRORS.get(code, "проверьте состояние локального сервиса")
                error = f"VoiceStudio: HTTP {response.status}, {detail}"
                if 400 <= response.status < 500 and response.status != 408:
                    raise ProviderJobFailed(error)
                raise ProviderError(error)
            mime = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
            formats = _WAV_TYPES if method == "POST" else {"application/json"}
            if mime not in formats:
                raise ProviderJobFailed("VoiceStudio вернул неожиданный Content-Type для выбранного формата")
            limit = _MAX_RESPONSE if method == "POST" else _MAX_CATALOG
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdecimal() or int(length) > limit):
                raise ProviderJobFailed("VoiceStudio: недопустимый размер ответа")
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ProviderJobFailed("VoiceStudio: превышен допустимый размер ответа")
            if length is not None and len(data) != int(length):
                raise ProviderError("VoiceStudio: получена только часть ответа")
            return data
        except (OSError, http.client.HTTPException, ValueError):
            raise ProviderError("Не удалось получить ответ от локального VoiceStudio") from None
        finally:
            connection.close()

    def catalog(self) -> dict:
        try:
            response = json.loads(self._http("GET", "/v1/audio/voices"))
        except (ValueError, UnicodeError):
            raise ProviderError("VoiceStudio: каталог голосов вернул неожиданный ответ") from None
        if (not isinstance(response, dict) or not isinstance(response.get("engines"), list)
                or not isinstance(response.get("voices"), list)):
            raise ProviderError("VoiceStudio: каталог должен содержать движки и сохранённые профили")
        engines = []
        for engine in response["engines"]:
            if not isinstance(engine, dict) or not isinstance(engine.get("id"), str) or not engine["id"]:
                continue
            engines.append({"id": engine["id"], "model": engine["id"], "provider": self.name,
                            "name": engine.get("display_name") or engine["id"],
                            "version": engine.get("version"), "roles": ["tts"],
                            "available": engine.get("available") is True and
                            engine.get("routing_status") != "unavailable",
                            "capabilities": {
                                "supports_cloning": engine.get("supports_cloning") is True,
                                "supports_voice_design": engine.get("supports_voice_design") is True,
                                "supports_direction": engine.get("supports_instruct") is True,
                                "instruct_vocabulary": engine.get("instruct_vocabulary"),
                            }})
        profiles = []
        for row in response["voices"]:
            profile = row.get("voice_id") if isinstance(row, dict) and row.get("type") == "profile" else None
            if not isinstance(profile, str) or not profile.strip() or profile.strip().casefold() in _ALIASES:
                continue
            if row.get("id", profile) != profile:
                continue
            profiles.append({"id": profile, "profile_id": profile, "type": "profile",
                             **{key: row[key] for key in ("name", "language", "revision", "sha256")
                                if key in row and type(row[key]) in (str, int)}})
        return {"engines": engines, "profiles": profiles}

    def prepare(self, unit: dict, attempt_id: str) -> dict:
        params = unit.get("params") or {}
        constraints = {"extension": ".wav"}
        try:
            attempt_key(attempt_id)
            if unit.get("role") != "tts" or unit.get("model") != params.get("model"):
                raise ProviderError("VoiceStudio принимает выбранный движок и задачу синтеза речи")
            request = self._speech_request(params)
            binding = unit.get("profile_binding") or {}
            state = self._check_voice(request, binding)
        except (ProviderError, StateError) as exc:
            return {"params": {}, "media_constraints": constraints, "problems": [str(exc)]}
        return {"params": {"attempt_id": attempt_id, "request": request, "catalog_sha": state,
                           "profile_binding": binding},
                "media_constraints": constraints, "problems": [], "warnings": [_REVISION_WARNING]}

    @staticmethod
    def _speech_request(params: dict) -> dict:
        if not all(isinstance(params.get(key), str) and params[key].strip()
                   for key in ("model", "voice", "input")):
            raise ProviderError("VoiceStudio: укажите точный движок, ID профиля и текст реплики")
        if params.get("response_format") != "wav":
            raise ProviderError("VoiceStudio: выберите отдельный WAV для реплики")
        request = {key: params[key] for key in ("model", "voice", "input", "response_format")}
        if "instructions" in params:
            if not isinstance(params["instructions"], str) or not params["instructions"].strip():
                raise ProviderError("VoiceStudio: ремарка должна содержать текст")
            request["instructions"] = params["instructions"]
        return request

    def _check_voice(self, request: dict, binding: dict) -> str:
        catalog = self.catalog()
        engines = [engine for engine in catalog["engines"] if engine["id"] == request["model"]]
        profiles = [profile for profile in catalog["profiles"] if profile["id"] == request["voice"]]
        if len(engines) != 1 or not engines[0]["available"]:
            raise ProviderError("VoiceStudio: выбранный движок недоступен. Проверьте его установку")
        if len(profiles) != 1:
            raise ProviderError("VoiceStudio: укажите точный ID существующего сохранённого профиля")
        version = binding.get("engine_version")
        catalog_version = engines[0].get("version")
        if str(catalog_version) != str(version):
            raise ProviderError("VoiceStudio: версия движка изменилась. Обновите привязку и примите новую пробу")
        caps = engines[0]["capabilities"]
        if not caps["supports_cloning"]:
            raise ProviderError("VoiceStudio: движок не подтвердил поддержку сохранённых образцов голоса")
        if request.get("instructions") and not caps["supports_direction"]:
            raise ProviderError("VoiceStudio: уберите ремарку или выберите движок, который её поддерживает")
        if (request.get("instructions") and caps["instruct_vocabulary"] == "tags"
                and request["instructions"].strip().casefold() not in {"whisper", "耳语"}):
            raise ProviderError("VoiceStudio: этот движок принимает ремарку whisper. Для произвольной ремарки выберите другой движок")
        profile = profiles[0]
        if ("revision" in profile and str(profile["revision"]) != str(binding.get("revision"))
                or "sha256" in profile and str(profile["sha256"]).lower() != str(binding.get("profile_sha")).lower()):
            raise ProviderError("VoiceStudio: ревизия профиля изменилась. Обновите привязку и примите новую пробу")
        profile_revision = {key: profile[key] for key in ("id", "revision", "sha256") if key in profile}
        return digest({"endpoint": _endpoint(), "engine": engines[0]["id"],
                       "version": engines[0]["version"], "capabilities": caps, "profile": profile_revision})

    def preflight_problems(self, model: str, params: dict) -> list[str]:
        return self.prepare({"role": "tts", "model": model, "params": params}, "preflight")["problems"]

    def preflight_unit(self, unit: dict, pending_media: dict) -> list[str]:
        if pending_media:
            return ["VoiceStudio синтезирует речь по тексту и сохранённому профилю"]
        return self.prepare(unit, "preflight")["problems"]

    def submit(self, model: str, params: dict) -> str:
        try:
            attempt = attempt_key(params.get("attempt_id"))
            request = self._speech_request(params.get("request") or {})
            if request != params["request"] or request["model"] != model:
                raise ProviderError("VoiceStudio: параметры запроса изменились после подготовки")
            fingerprint = digest(params)
            record_path = self._record_path(attempt)
            private_directory(self.state)
            private_directory(record_path.parent)
            try:
                with lock_file(record_path.with_suffix(".lock"), timeout=0):
                    record = self._record(attempt)
                    if record:
                        if record["request_sha"] != fingerprint:
                            raise ProviderError("VoiceStudio: под этим ID сохранён другой запрос")
                        return attempt
                    if record_path.with_suffix(".dispatch").exists() or record_path.with_suffix(".wav").exists():
                        raise ProviderError("Найдены данные VoiceStudio без записи попытки. Сверьте исход вручную")
                    if self._check_voice(request, params.get("profile_binding") or {}) != params.get("catalog_sha"):
                        raise ProviderJobFailed("VoiceStudio: привязка изменилась. Подготовьте новый запрос")
                    self._generate(attempt, record_path, request, fingerprint)
            except LockBusy:
                record = self._record(attempt)
                if not record or record["request_sha"] != fingerprint:
                    raise ProviderError("VoiceStudio: конфликт активной попытки") from None
            return attempt
        except (StateError, OSError) as exc:
            raise ProviderError("VoiceStudio: проверьте доступ к локальному журналу и свободное место") from exc

    def _generate(self, attempt: str, path: Path, request: dict, fingerprint: str) -> None:
        record = {"status": "running", "phase": "synthesis", "request_sha": fingerprint}
        write_record(path, record)
        write_record(path.with_suffix(".dispatch"), {"request_sha": fingerprint})
        try:
            data = self._http("POST", "/v1/audio/speech", request)
            properties = _wav_properties(data)
        except ProviderJobFailed as exc:
            write_record(path, {**record, "status": "failed", "error": str(exc)})
            return
        except ProviderError:
            write_record(path, {**record, "status": "unknown",
                                "error": "VoiceStudio: ответ синтеза потерян. Сверьте результат"})
            return
        output = path.with_suffix(".wav")
        sha = hashlib.sha256(data).hexdigest()
        receipt = {"source": f"jobs/{attempt}.wav", "sha256": sha, "properties": properties}
        record["result_receipt"] = receipt
        write_record(path, record)
        write_atomic(output, data, expected_sha=sha)
        write_record(path, {**record, "status": "completed", "phase": "ready", "output": receipt["source"],
                            "sha256": sha, "properties": properties})

    def job_status_snapshot(self, job_id: str) -> dict | None:
        record = super().job_status_snapshot(job_id)
        if (record and record.get("status") == "running"
                and not lock_is_held(self._record_path(job_id).with_suffix(".lock"))):
            return {**record, "status": "unknown"}
        return record

    def poll(self, job_id: str) -> dict:
        record = self._record(job_id)
        if record is None:
            return self._public({"status": "unknown", "error": "Попытка VoiceStudio не найдена"})
        if record["status"] == "running":
            path = self._record_path(job_id)
            try:
                with lock_file(path.with_suffix(".lock"), timeout=0):
                    record = self._record(job_id)
                    if record is None:
                        return self._public({"status": "unknown", "error": "Попытка VoiceStudio не найдена"})
                    if record["status"] == "running":
                        output = path.with_suffix(".wav")
                        receipt = record.get("result_receipt")
                        if (isinstance(receipt, dict) and receipt.get("source") == f"jobs/{job_id}.wav"
                                and output.is_file() and not output.is_symlink() and file_digest(output) == receipt.get("sha256")):
                            record.update(status="completed", phase="ready", output=receipt["source"],
                                          sha256=receipt["sha256"], properties=receipt["properties"])
                        else:
                            record.update(status="unknown", error="Синтез прерван без подтверждённого ответа")
                        write_record(path, record)
            except LockBusy:
                pass
        return self._public(record)

    def cancel(self, job_id: str) -> dict:
        result = self.poll(job_id)
        if result["status"] == "running":
            result["error"] = "VoiceStudio не подтверждает отмену синхронного запроса. Сверьте результат"
        return result


def catalog() -> dict:
    return VoiceStudioProvider().catalog()
