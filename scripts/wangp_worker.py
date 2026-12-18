"""Изолированный процесс WanGP. Точка входа работает в окружении WanGP."""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parent / "factory" / "providers"))

from local_state import (LockBusy, PENDING, StateError, digest, file_digest, lock_file,
                         private_directory, read_record, write_atomic, write_record)
from wangp_request import RequestError, _facts, capabilities, prepare_request, recover_record, result_source, roles


def _failure(error: object) -> str:
    text = str(error).casefold()
    if "out of memory" in text or "cuda oom" in text:
        return "WanGP: нехватка памяти. Подтвердите меньший размер, длительность или другую модель"
    if "no space" in text or "disk full" in text or getattr(error, "errno", None) == 28:
        return "WanGP: не хватает места для записи вывода. Освободите место перед повторной записью"
    if "offline" in text or "filenotfound" in text:
        return "WanGP: отсутствует обязательный локальный компонент. Проверьте конфигурацию модели"
    return "WanGP завершил задание с ошибкой. Проверьте локальную установку и параметры модели"


class Progress:
    def __init__(self):
        self.update = {}

    def on_progress(self, progress):
        phase = getattr(progress, "phase", None)
        known = {"loading_model", "encoding_text", "inference", "decoding", "downloading_output", "cancelled"}
        summary = {"phase": phase if phase in known else "generation"}
        number = getattr(progress, "progress", None)
        if type(number) in (int, float) and math.isfinite(number) and 0 <= number <= 100:
            summary["progress"] = number
        self.update = summary


class Worker:
    def __init__(self, state: Path, root: Path, library: Path | None, version: str):
        self.state, self.root, self.library, self.version = state, root, library, version
        self.worker = uuid4().hex
        self.session = None
        self.validate_resolution = None
        self.job = None
        self.active_record: Path | None = None
        self.callback: Progress | None = None
        self.cancel_sent = False
        self.status = "starting"

    def _status(self, status: str, **fields):
        self.status = status
        write_record(self.state / "worker.json", {"worker": self.worker, "status": status,
                                                "version": self.version, "pid": os.getpid(), **fields})

    def _jobs(self):
        result = []
        for path in (self.state / "jobs").glob("*.json"):
            try:
                record = read_record(path)
            except StateError:
                continue  # Клиент покажет ошибку при сверке этой попытки.
            if record and isinstance(record.get("status"), str):
                result.append((path, record))
        return result

    def _recover(self):
        with lock_file(self.state / "queue.lock"):
            for path, record in self._jobs():
                if record["status"] not in PENDING:
                    continue
                write_record(path, recover_record(self.state, path, record))

    def _models(self) -> list[dict]:
        models = []
        for meta in self.session.list_model_metadata(main_output=["image", "video"],
                                                    include_availability=True):
            model = meta["model_type"]
            definition = self.session.get_model_def(model)
            caps = capabilities(meta, definition)
            models.append({"model": model, "provider": "wangp", "name": meta.get("name") or model,
                           "roles": roles(meta, caps), "version": definition.get("version") or self.version,
                           "capabilities": caps, "available": meta.get("availability", {}).get("available") is True})
        return models

    def _prepare(self, unit: dict, attempt_id: str) -> dict:
        return prepare_request(self.session, self.root, self.library, self.state, self.version, unit, attempt_id,
                               validate_resolution=self.validate_resolution)

    def _loras(self, model: str) -> list[dict]:
        if not self.library:
            raise RequestError("Настройте CONTENT_FACTORY_LORA_DIR для списка локальных LoRA")
        result = self.session.list_loras(model)
        if result.get("supported") is not True:
            return []
        collection = (self.root / self.session.get_lora_dir(model)).resolve()
        rows = {}
        for item in result.get("loras", []):
            source = (collection / item).resolve() if isinstance(item, str) else None
            if (source is None or not source.is_relative_to(self.library) or not source.is_relative_to(collection)
                    or not source.is_file() or source.suffix.lower() not in {".sft", ".safetensors"}):
                continue
            relative = source.relative_to(self.library).as_posix()
            sha = file_digest(source)
            rows[relative] = {"id": digest({"file": relative})[:24], "file": relative,
                              "name": source.stem, "version": sha, "sha256": sha, "models": [f"wangp/{model}"]}
        return list(rows.values())

    def _command(self, request: dict) -> dict:
        if request.get("worker") != self.worker:
            raise RequestError("Локальная сессия WanGP была перезапущена. Повторите проверку")
        operation = request.get("op")
        if operation == "stop":
            with lock_file(self.state / "queue.lock"):
                if any(record["status"] in PENDING for _, record in self._jobs()):
                    raise RequestError("Дождитесь активного задания WanGP или запросите его отмену")
                self._status("stopping")
            return {"status": "stopping"}
        if self.job is not None:
            raise RequestError("WanGP занят. Дождитесь завершения текущего задания перед проверкой модели")
        if operation == "prepare":
            return {"prepared": self._prepare(request["unit"], request["attempt_id"])}
        if operation == "list_models":
            return {"models": self._models()}
        if operation == "list_loras":
            return {"loras": self._loras(request["model"])}
        raise RequestError("Неизвестная команда локального процесса WanGP")

    def _commands(self):
        for path in (self.state / "ipc").glob("*.request.json"):
            response = path.with_name(path.name.replace(".request.json", ".response.json"))
            if response.is_file():
                continue
            request = read_record(path)
            if request is None:
                continue
            try:
                result = self._command(request)
            except (RequestError, StateError) as exc:
                result = {"error": str(exc)}
            except Exception as exc:
                result = {"error": _failure(exc)}
            if path.exists():
                write_record(response, result)
            if self.status == "stopping":
                return

    def _patch(self, path: Path, **fields):
        with lock_file(self.state / "queue.lock"):
            record = read_record(path)
            if record and record["status"] in PENDING:
                if any(record.get(key) != value for key, value in fields.items()):
                    write_record(path, {**record, **fields})

    def _claim(self):
        with lock_file(self.state / "queue.lock"):
            queued = [(path, record) for path, record in self._jobs() if record["status"] == "queued"]
            if not queued:
                return
            path, record = min(queued, key=lambda pair: pair[1]["queue_time"])
            write_record(path, {**record, "status": "running", "phase": "preflight", "owner": self.worker})
        self._status("busy")
        self.active_record = path
        try:
            prepared = self._prepare(record["unit"], record["attempt_id"])
            if prepared != record["prepared"]:
                raise RequestError("Входы или возможности WanGP изменились. Подготовьте новый запрос")
        except (RequestError, StateError) as exc:
            self._patch(path, status="failed", error=str(exc))
        except Exception as exc:
            self._patch(path, status="failed", error=_failure(exc))
        else:
            if read_record(path).get("cancel_requested"):
                self._patch(path, status="cancelled", phase="cancelled")
            else:
                self.callback = Progress()
                try:
                    write_record(path.with_suffix(".dispatch"), {"submission_sha": record["submission_sha"]})
                    self.job = self.session.submit_task(prepared["settings"], callbacks=self.callback)
                except ValueError as exc:
                    self._patch(path, status="failed", error=_failure(exc))
                except Exception as exc:
                    self._patch(path, status="unknown", error=_failure(exc))
        if self.job is None:
            self._clear()

    def _publish(self, path: Path, record: dict, files) -> None:
        if not isinstance(files, (list, tuple)) or len(files) != 1 or not isinstance(files[0], (str, Path)):
            raise StateError("WanGP должен вернуть один финальный файл")
        extension = record["prepared"]["media_constraints"]["extension"]
        source = result_source(self.state, self.root / files[0], record["attempt_id"], extension)
        _facts(source, "image" if extension == ".png" else "video")
        output = path.with_suffix(source.suffix.lower())
        sha = file_digest(source)
        receipt = {"source": source.relative_to(self.state).as_posix(), "sha256": sha}
        self._patch(path, phase="copy", result_receipt=receipt)
        try:
            write_atomic(output, source, expected_sha=sha)
        except (OSError, StateError) as exc:
            if not source.is_file() or file_digest(source) != sha:
                raise StateError("Проверенный вывод WanGP изменился во время копирования") from exc
            self._patch(path, status="completed", output=receipt["source"],
                        phase="copy", error=_failure(exc), sha256=sha)
        else:
            self._patch(path, status="completed", output=output.relative_to(self.state).as_posix(),
                        phase="ready", sha256=sha)

    def _finish(self, path: Path, record: dict):
        try:
            result = self.job.result()
        except Exception as exc:
            self._patch(path, status="unknown", error=_failure(exc))
            return
        success = getattr(result, "success", None)
        errors = getattr(result, "errors", None)
        errors = errors if isinstance(errors, (list, tuple)) else []
        if success is True:
            try:
                self._publish(path, record, getattr(result, "generated_files", None))
            except (StateError, RequestError) as exc:
                self._patch(path, status="failed", error=str(exc))
            except OSError as exc:
                self._patch(path, status="unknown", error=_failure(exc))
        elif getattr(result, "cancelled", False) is True or any(getattr(error, "stage", None) == "cancelled" for error in errors):
            self._patch(path, status="cancelled", phase="cancelled")
        elif success is False:
            self._patch(path, status="failed", error=_failure(getattr(errors[0], "message", "") if errors else ""))
        else:
            self._patch(path, status="unknown", error="WanGP не подтвердил итог задания")

    def _poll(self):
        path = self.active_record
        record = read_record(path)
        if self.job.done:
            if record is not None:
                self._finish(path, record)
            self._clear()
            return
        if not record:
            return
        if record.get("cancel_requested") and not self.cancel_sent:
            try:
                self.job.cancel()
                self.cancel_sent = True
            except Exception as exc:
                self._patch(path, error=_failure(exc))
        if self.callback.update:
            self._patch(path, **self.callback.update)

    def _clear(self):
        self.job = self.active_record = self.callback = None
        self.cancel_sent = False
        self._status("idle")

    def serve(self):
        self._status("starting")
        try:
            self._recover()
            # WanGP sys.path и тяжёлые зависимости существуют только в worker.
            sys.path.insert(0, str(self.root))
            from shared.api import init

            if (self.root / "shared" / "resolutions.py").is_file():
                from shared.resolutions import validate_agent_resolution

                self.validate_resolution = validate_agent_resolution

            flags = ["--offline"]
            if self.library:
                flags += ["--loras", str(self.library)]
            self.session = init(root=self.root, output_dir=self.state / "media",
                                cli_args=flags, console_output=False, console_isatty=False)
            self._status("idle")
            while self.status != "stopping":
                self._commands()
                if self.status == "stopping":
                    break
                if self.job is not None:
                    self._poll()
                else:
                    self._claim()
                time.sleep(0.1)
            self.session.close()
            self._status("stopped")
        except Exception as exc:
            message = "Не удалось загрузить Python API WanGP. Проверьте его окружение и версию"
            self._status("unavailable", error=message if self.session is None else _failure(exc))


def main(argv: list[str]) -> int:
    state, root, *library_arg = map(Path, argv)
    private_directory(state)
    with lock_file(state / "worker.lock", timeout=0):
        source = (root / "wgp.py").read_text(encoding="utf-8")
        version = re.search(r'^WanGP_version\s*=\s*["\']([A-Za-z0-9._-]+)["\']', source, re.MULTILINE)
        worker = Worker(state, root, library_arg[0] if library_arg else None,
                        version[1] if version else "unknown")
        worker.serve()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except LockBusy:
        raise SystemExit(0) from None
