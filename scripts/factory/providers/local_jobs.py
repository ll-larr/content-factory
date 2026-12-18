"""Опрос и получение уже записанного результата локального исполнителя."""
from __future__ import annotations

from pathlib import Path
import re
import time

from factory.providers.base import ProviderError, ProviderJobFailed
from factory.providers.local_state import PENDING, StateError, attempt_key, read_record, write_atomic
from factory.safety import inside


class LocalJobs:
    unit = "$"
    supports_balance = False
    supports_audio_offset = False

    def __init__(self, state: Path):
        self.state = Path(state).absolute()

    def _record_path(self, attempt_id: str) -> Path:
        return self.state / "jobs" / f"{attempt_key(attempt_id)}.json"

    def _record(self, attempt_id: str) -> dict | None:
        try:
            return read_record(self._record_path(attempt_id))
        except StateError as exc:
            raise ProviderError(str(exc)) from exc

    def job_id_for_attempt(self, attempt_id: str) -> str | None:
        return attempt_id if self._record(attempt_id) is not None else None

    def job_status_snapshot(self, job_id: str) -> dict | None:
        record = self._record(job_id)
        return self._public(record) if record is not None else None

    @staticmethod
    def _public(record: dict) -> dict:
        return {key: record[key] for key in ("status", "phase", "progress", "error")
                if key in record} | {"cost_usd": 0.0}

    def estimate(self, model: str, params: dict) -> float:
        return 0.0

    def wait(self, job_id: str, timeout_sec: int = 1800, interval_sec: float = 0.5) -> dict:
        deadline = time.monotonic() + timeout_sec
        while (result := self.poll(job_id))["status"] in PENDING:
            if time.monotonic() >= deadline:
                raise ProviderError("Истекло время ожидания. Сверьте состояние той же попытки")
            time.sleep(interval_sec)
        return result

    def download(self, job_id: str, dest: Path) -> Path:
        result = self.poll(job_id)
        if result["status"] in {"failed", "cancelled"}:
            raise ProviderJobFailed(result.get("error") or "Медиа для попытки отсутствует")
        if result["status"] != "completed":
            raise ProviderError("У попытки пока нет подтверждённого результата")
        record = self._record(job_id)
        if not record or record["status"] != "completed":
            raise ProviderError("Запись о результате локального исполнителя недоступна")
        sha = record.get("sha256")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ProviderError("В журнале отсутствует подтверждённая контрольная сумма результата")
        receipt = record.get("result_receipt")
        original = receipt.get("source") if isinstance(receipt, dict) and receipt.get("sha256") == sha else None
        for relative in dict.fromkeys(value for value in (record.get("output"), original) if isinstance(value, str)):
            if Path(relative).anchor:
                continue
            source = self.state / relative
            if not inside(self.state, source) or not source.is_file():
                continue
            dest = Path(dest)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(dest, source, expected_sha=sha)
            except (OSError, StateError):
                continue
            return dest
        raise ProviderError("Не удалось найти или проверить результат по контрольной сумме")
