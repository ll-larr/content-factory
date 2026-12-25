"""Изолированный процесс WanGP. Точка входа работает в окружении WanGP."""
from __future__ import annotations

import ast
from ipaddress import ip_address
import math
import os
from pathlib import Path
import re
import socket
import sys
import time
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parent / "factory" / "providers"))

from local_state import (LockBusy, PENDING, StateError, digest, file_digest, lock_file,
                         private_directory, read_record, write_atomic, write_record)
import wangp_foley
from wangp_request import (RequestError, capabilities, check_result, lora_collection, model_availability,
                           prepare_request, recover_record, result_source, roles)


def _failure(error: object) -> str:
    text = str(error).casefold()
    if "out of memory" in text or "cuda oom" in text:
        return "WanGP: нехватка памяти. Подтвердите меньший размер, длительность или другую модель"
    if "no space" in text or "disk full" in text or getattr(error, "errno", None) == 28:
        return "WanGP: не хватает места для записи вывода. Освободите место перед повторной записью"
    if "offline" in text or "filenotfound" in text:
        return "WanGP: отсутствует обязательный локальный компонент. Проверьте конфигурацию модели"
    return "WanGP завершил задание с ошибкой. Проверьте локальную установку и параметры модели"


class _OfflineNetworkError(PermissionError):
    pass


def _block_external_connections(event: str, args: tuple) -> None:
    if event in {"socket.connect", "socket.sendto", "socket.sendmsg"}:
        sock, address = args
        if sock.family not in {socket.AF_INET, socket.AF_INET6} or address is None:
            return
        host = address[0]
    elif event == "socket.getnameinfo":
        host = args[0][0]
    elif event in {"socket.getaddrinfo", "socket.gethostbyaddr", "socket.gethostbyname"}:
        host = args[0]
    else:
        return

    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host is None or (isinstance(host, str) and host.casefold().rstrip(".") == "localhost"):
        return
    try:
        address = ip_address(host)
    except ValueError:
        pass
    else:
        mapped = getattr(address, "ipv4_mapped", None)
        if address.is_loopback or (mapped is not None and mapped.is_loopback):
            return
    raise _OfflineNetworkError("WanGP offline")


def _supports_offline_flag(root: Path) -> bool:
    try:
        parser_source = (root / "shared" / "cli_args.py").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return True  # API с собственным разбором аргументов получает штатный флаг.
    for node in ast.walk(ast.parse(parser_source)):
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name in {"add", "add_argument"} and any(
                    isinstance(arg, ast.Constant) and arg.value == "--offline" for arg in node.args):
                return True
    return False


def _startup_failure(error: Exception | SystemExit) -> str:
    if isinstance(error, SystemExit):
        if error.code == 2:
            return "WanGP отклонил параметры запуска. Проверьте конфигурацию и версию WanGP"
        return "WanGP прервал инициализацию Python API. Проверьте его окружение и зависимости"
    if isinstance(error, _OfflineNetworkError):
        return "WanGP запросил сетевое подключение при запуске. Проверьте наличие локальных компонентов"
    if isinstance(error, FileNotFoundError):
        return "Для запуска WanGP не хватает локального файла. Проверьте комплектность установки"
    if isinstance(error, (ImportError, SyntaxError)):
        return "Не удалось загрузить Python API WanGP. Проверьте версию WanGP и зависимости его окружения"
    if isinstance(error, StateError):
        return "Не удалось восстановить очередь WanGP. Проверьте состояние локального журнала"
    return "Не удалось инициализировать Python API WanGP. Проверьте локальную установку и окружение"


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
        self.active_foley = False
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
                if record.get("unit", {}).get("role") == "foley":
                    self._cleanup_foley(path.stem)

    def _models(self) -> list[dict]:
        models = []
        for meta in self.session.list_model_metadata(main_output=["image", "video", "audio"],
                                                    include_availability=True):
            model = meta["model_type"]
            definition = self.session.get_model_def(model)
            if not isinstance(definition, dict):
                continue
            caps = capabilities(meta, definition)
            supported = roles(meta, caps, definition)
            if not supported:
                continue
            availability = model_availability(meta.get("availability"), self.root, meta, definition)
            models.append({"model": model, "provider": "wangp", "name": meta.get("name") or model,
                           "roles": supported, "version": definition.get("version") or self.version,
                           "capabilities": caps, **availability})
        return models + wangp_foley.discover(self.session, version=self.version)

    def _prepare(self, unit: dict, attempt_id: str) -> dict:
        if unit.get("role") == "foley":
            return wangp_foley.prepare(self.session, unit, attempt_id, version=self.version)
        return prepare_request(self.session, self.root, self.library, self.state, self.version, unit, attempt_id,
                               validate_resolution=self.validate_resolution)

    def _loras(self, model: str) -> list[dict]:
        if not self.library:
            raise RequestError("Настройте CONTENT_FACTORY_LORA_DIR для списка локальных LoRA")
        result = self.session.list_loras(model)
        if result.get("supported") is not True:
            return []
        collection = lora_collection(self.session, model, self.root)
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
        self.active_foley = record["unit"].get("role") == "foley"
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
                    if self.active_foley:
                        self.job = wangp_foley.submit(self.session, prepared["settings"], callbacks=self.callback,
                                                     state=self.state, attempt_id=record["attempt_id"])
                    else:
                        self.job = self.session.submit_task(prepared["settings"], callbacks=self.callback)
                except RequestError as exc:
                    self._patch(path, status="failed", error=str(exc))
                except ValueError as exc:
                    self._patch(path, status="failed", error=_failure(exc))
                except Exception as exc:
                    self._patch(path, status="unknown", error=_failure(exc))
        if self.job is None:
            self._clear()

    def _publish(self, path: Path, record: dict, files) -> None:
        attempt = record["attempt_id"]
        prepared = record["prepared"]
        constraints = prepared["media_constraints"]
        if self.active_foley:
            source = wangp_foley.stage_result(self.state, attempt, files, prepared)
        else:
            if not isinstance(files, (list, tuple)) or len(files) != 1 or not isinstance(files[0], (str, Path)):
                raise StateError("WanGP должен вернуть один финальный файл")
            source = self.root / files[0]
        source = result_source(self.state, source, attempt, constraints["extension"])
        output = path.with_suffix(source.suffix.lower())
        check_result(source, constraints)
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

    def _cleanup_foley(self, attempt_id: str) -> None:
        try:
            wangp_foley.cleanup_input(self.state, attempt_id)
        except (OSError, RequestError, StateError):
            pass  # Итог уже в журнале. Не менять его из-за временного файла.

    def _clear(self):
        if self.active_foley:
            self._cleanup_foley(self.active_record.stem)
        self.job = self.active_record = self.callback = None
        self.active_foley = False
        self.cancel_sent = False
        self._status("idle")

    def _initialize(self):
        native_offline = _supports_offline_flag(self.root)
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", GRADIO_ANALYTICS_ENABLED="False")
        if not native_offline:
            # В старом API прямые загрузки по URL обходят настройки Hugging Face.
            os.environ.update(NO_PROXY="*", no_proxy="*")
            sys.addaudithook(_block_external_connections)

        sys.path.insert(0, str(self.root))
        from shared.api import init

        if (self.root / "shared" / "resolutions.py").is_file():
            from shared import resolutions

            validator = getattr(resolutions, "validate_agent_resolution", None)
            if callable(validator):
                self.validate_resolution = validator

        flags = ["--offline"] if native_offline else []
        if self.library:
            flags += ["--loras", str(self.library)]
        self.session = init(root=self.root, output_dir=self.state / "media",
                            cli_args=flags, console_output=False, console_isatty=False)

    def serve(self) -> int:
        self._status("starting")
        try:
            self._recover()
            self._initialize()
        except (Exception, SystemExit) as exc:
            self._status("unavailable", error=_startup_failure(exc))
            return 2 if isinstance(exc, SystemExit) and exc.code == 2 else 1

        try:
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
            self._status("unavailable", error=_failure(exc))
            return 1
        return 0


def main(argv: list[str]) -> int:
    state, root, *library_arg = map(Path, argv)
    private_directory(state)
    with lock_file(state / "worker.lock", timeout=0):
        worker = Worker(state, root, library_arg[0] if library_arg else None, "unknown")
        try:
            source = (root / "wgp.py").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            worker._status("unavailable", error=_startup_failure(exc))
            return 1
        version = re.search(r'^WanGP_version\s*=\s*["\']([A-Za-z0-9._-]+)["\']', source, re.MULTILINE)
        if version:
            worker.version = version[1]
        return worker.serve()


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except LockBusy:
        raise SystemExit(0) from None
