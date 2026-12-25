"""Клиент изолированного WanGP. Опрос журнала доступен после остановки процесса."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from factory.providers.base import ProviderError, ProviderJobFailed
from factory.providers.local_jobs import LocalJobs
from factory.providers.local_state import (PENDING, StateError, attempt_key, digest, lock_file, lock_is_held,
                                           private_directory, read_record, state_directory, write_record)
from factory.providers.wangp_request import TEXT_AUDIO_ROLES, RequestError, recover_record, result_source


_SCRIPT = Path(__file__).resolve().parents[2] / "wangp_worker.py"
_PARAMS = {"prompt", "resolution", "width", "height", "aspect_ratio", "duration", "fps", "num_frames",
           "start_frame", "end_frame", "refs", "video", "audio", "audio_offset", "lora"}
_AUDIO_PARAMS = {"input", "instructions", "voice", "response_format", "negative_prompt", "seed", "tier"}


def _request_unit(unit: dict) -> dict:
    work = {key: unit.get(key) for key in ("item_id", "kind", "role", "model", "version", "input_sha")}
    allowed = _PARAMS | _AUDIO_PARAMS if work["role"] in TEXT_AUDIO_ROLES else _PARAMS
    work["params"] = {key: value for key, value in (unit.get("params") or {}).items() if key in allowed}
    return work


def _settings() -> tuple[Path, Path, Path | None]:
    root = os.environ.get("CONTENT_FACTORY_WANGP_ROOT")
    python = os.environ.get("CONTENT_FACTORY_WANGP_PYTHON")
    library = os.environ.get("CONTENT_FACTORY_LORA_DIR")
    if not root or not all((Path(root) / name).is_file() for name in ("wgp.py", "shared/api.py")):
        raise ProviderError("Укажите установленный WanGP в CONTENT_FACTORY_WANGP_ROOT")
    if not python or not Path(python).is_absolute() or not Path(python).is_file():
        raise ProviderError("Укажите Python окружения WanGP в CONTENT_FACTORY_WANGP_PYTHON")
    return Path(root).resolve(), Path(python).absolute(), Path(library).resolve() if library else None


class WanGPProvider(LocalJobs):
    name = "wangp"

    def __init__(self, knowledge_dir: Path | str = "knowledge", *, state: Path | None = None):
        super().__init__(state or state_directory(self.name))

    def _active(self) -> bool:
        return lock_is_held(self.state / "worker.lock")

    def worker_status(self) -> dict:
        status = read_record(self.state / "worker.json") or {}
        if self._active():
            return status or {"status": "starting"}
        if status.get("status") == "unavailable":
            return status
        try:
            _settings()
        except ProviderError as exc:
            return {"status": "unavailable", "error": str(exc)}
        return {"status": "stopped", "version": status.get("version")}

    def start_worker(self) -> dict:
        root, python, library = _settings()
        try:
            private_directory(self.state)
            for name in ("ipc", "jobs", "media"):
                private_directory(self.state / name)
            with lock_file(self.state / "launch.lock"):
                if self._active():
                    return self.worker_status()
                command = [str(python), "-I", str(_SCRIPT), str(self.state.resolve()), str(root)]
                if library is not None:
                    command.append(str(library))
                (self.state / "worker.json").unlink(missing_ok=True)
                env = {key: value for key, value in os.environ.items()
                       if not key.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_KEY"))}
                env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
                process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                           start_new_session=os.name != "nt")
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if self._active() or (self.state / "worker.json").exists():
                        return self.worker_status()
                    if process.poll() is not None:
                        break
                    time.sleep(0.05)
                if process.poll() is None:
                    return {"status": "starting"}
                raise ProviderError("Не запустилось окружение Python для WanGP")
        except (OSError, StateError) as exc:
            raise ProviderError("Не удалось запустить локальный процесс WanGP") from exc

    def _rpc(self, operation: str, **payload) -> dict:
        status = self.worker_status()
        if status.get("status") not in {"idle", "busy"}:
            raise ProviderError(status.get("error") or "Запустите WanGP и дождитесь готовности процесса")
        ipc = self.state / "ipc"
        key = uuid4().hex
        request = ipc / f"{key}.request.json"
        response = ipc / f"{key}.response.json"
        try:
            write_record(request, {"op": operation, "worker": status["worker"], **payload})
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if (result := read_record(response)) is not None:
                    if result.get("error"):
                        raise ProviderError(result["error"])
                    return result
                if not self._active():
                    break
                time.sleep(0.05)
        except (OSError, StateError) as exc:
            raise ProviderError("Не удалось прочитать ответ из локального журнала WanGP") from exc
        finally:
            request.unlink(missing_ok=True)
            response.unlink(missing_ok=True)
        raise ProviderError("Процесс WanGP не подтвердил операцию. Сверьте его состояние")

    def stop_worker(self) -> dict:
        if not self._active():
            return self.worker_status()
        self._rpc("stop")
        return {"status": "stopping"}

    def list_models(self) -> list[dict]:
        rows = self._rpc("list_models").get("models")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ProviderError("WanGP не подтвердил список моделей")
        return rows

    def list_loras(self, model: str) -> list[dict]:
        rows = self._rpc("list_loras", model=model).get("loras")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ProviderError("WanGP не подтвердил список LoRA")
        return rows

    def prepare(self, unit: dict, attempt_id: str) -> dict:
        try:
            attempt_key(attempt_id)
            work = _request_unit(unit)
            prepared = self._rpc("prepare", unit=work, attempt_id=attempt_id).get("prepared")
            if (not isinstance(prepared, dict) or not isinstance(prepared.get("settings"), dict)
                    or not isinstance(prepared.get("media_constraints"), dict)
                    or not isinstance(prepared.get("request_sha"), str)):
                raise ProviderError("WanGP не подтвердил подготовленный запрос")
            return {"params": {"attempt_id": attempt_id, "unit": work, "prepared": prepared},
                    "media_constraints": prepared["media_constraints"], "problems": []}
        except (ProviderError, StateError) as exc:
            return {"params": {}, "media_constraints": {}, "problems": [str(exc)]}

    def preflight_unit(self, unit: dict, pending_media: dict) -> list[str]:
        """Проверяет выбранный режим по плану до появления зависимых файлов."""
        work = _request_unit(unit)
        work["pending_media"] = {field: len(items) for field, items in pending_media.items()}
        if pending_media.get("video") and not work["params"].get("video"):
            planned = unit.get("planned_video") or {}
            if work["role"] == "lipsync":
                work["params"].update(planned)
            elif work["role"] == "foley" and "duration" in planned:
                work["params"].setdefault("duration", planned["duration"])
        try:
            self._rpc("prepare", unit=work, attempt_id="preflight")
        except (ProviderError, StateError) as exc:
            return [str(exc)]
        return []

    def preflight_problems(self, model: str, params: dict) -> list[str]:
        role = params.get("role")
        if not role:
            role = "tts" if "input" in params else "video" if "start_frame" in params else "image"
        return self.prepare({"role": role, "model": model, "params": params}, "preflight")["problems"]

    def submit(self, model: str, params: dict) -> str:
        try:
            attempt = attempt_key(params.get("attempt_id"))
            path = self._record_path(attempt)
            fingerprint = digest(params)
            unit = params.get("unit", {})
            if (unit.get("model") != model or not params.get("prepared") or "pending_media" in unit
                    or attempt == "preflight"):
                raise ProviderJobFailed("WanGP: сначала подготовьте конкретный запрос")
            if not path.parent.is_dir():
                raise ProviderJobFailed("Запустите локальный процесс WanGP перед отправкой")
            with lock_file(self.state / "queue.lock"):
                previous = self._record(attempt)
                if previous is not None:
                    if previous["submission_sha"] != fingerprint:
                        raise ProviderJobFailed("WanGP: под этим ID уже сохранён другой запрос")
                    return attempt
                extension = params["prepared"]["media_constraints"]["extension"]
                if path.with_suffix(".dispatch").exists() or self._orphan_result(path, attempt, extension):
                    raise ProviderError("Найдены данные попытки без записи WanGP. Сверьте исход перед новым заказом")
                if self.worker_status().get("status") not in {"idle", "busy"}:
                    raise ProviderJobFailed("WanGP не готов к отправке. Проверьте локальный процесс")
                write_record(path, {"status": "queued", "attempt_id": attempt,
                                    "queue_time": time.time_ns(), "submission_sha": fingerprint,
                                    **{key: params[key] for key in ("unit", "prepared")}})
            return attempt
        except (OSError, StateError, KeyError, TypeError) as exc:
            raise ProviderError("Не удалось записать попытку в локальный журнал WanGP") from exc

    def _orphan_result(self, record: Path, attempt: str, extension: str) -> bool:
        for suffix in (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav"):
            if record.with_suffix(suffix).exists():
                return True
        media = self.state / "media"
        if (any(os.path.lexists(media / f"cf-{attempt}_post.{ext}") for ext in ("mp4", "mov", "mkv"))
                or os.path.lexists(self.state / "foley" / f"cf-{attempt}_post.mp4")):
            return True
        for file in media.glob(f"cf-{attempt}*.*"):
            try:
                result_source(self.state, file, attempt, extension)
            except RequestError:
                continue
            return True
        return False

    def poll(self, job_id: str) -> dict:
        record = self._record(job_id)
        if record is None:
            return self._public({"status": "unknown", "error": "Попытка WanGP не найдена"})
        if record["status"] in PENDING and not self._active():
            path = self._record_path(job_id)
            with lock_file(self.state / "queue.lock"):
                record = self._record(job_id)
                if record is None:
                    return self._public({"status": "unknown", "error": "Попытка WanGP не найдена"})
                if record["status"] in PENDING and not self._active():
                    record = recover_record(self.state, path, record)
                    write_record(path, record)
        return self._public(record)

    def job_status_snapshot(self, job_id: str) -> dict | None:
        record = self._record(job_id)
        status = record.get("status") if record is not None else None
        if isinstance(status, str) and status in PENDING and not self._active():
            record = recover_record(self.state, self._record_path(job_id), record)
        return self._public(record) if record is not None else None

    def cancel(self, job_id: str) -> dict:
        if self._record(job_id) is None:
            return self.poll(job_id)
        with lock_file(self.state / "queue.lock"):
            record = self._record(job_id)
            if record is None:
                return self._public({"status": "unknown", "error": "Попытка WanGP не найдена"})
            if record["status"] == "queued":
                record.update(status="cancelled", phase="cancelled")
            elif record["status"] in PENDING and self._active():
                record.update(status="cancelling", cancel_requested=True)
            write_record(self._record_path(job_id), record)
        return self.poll(job_id)


def worker_status() -> dict:
    return WanGPProvider().worker_status()


def start_worker() -> dict:
    return WanGPProvider().start_worker()


def stop_worker() -> dict:
    return WanGPProvider().stop_worker()


def list_models() -> list[dict]:
    return WanGPProvider().list_models()


def list_loras(model: str) -> list[dict]:
    return WanGPProvider().list_loras(model)
