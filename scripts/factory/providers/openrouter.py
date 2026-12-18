"""Адаптер OpenRouter (REST, только видео). Контракт — knowledge/openrouter-api.md.

POST api/v1/videos (submit) → {id, polling_url, status}; GET api/v1/videos/<id>
(poll) → {status, unsigned_urls[]}. frame_images задают первый/последний кадр.
Vidu и генерация изображений на OpenRouter не поддерживаются (FINAL §1).
"""
from __future__ import annotations

import urllib.request
from urllib.parse import quote, urlsplit

from factory.providers.base import BaseHTTPProvider, ProviderError

_BASE = "https://openrouter.ai/api/v1/videos"


class OpenRouterError(ProviderError):
    """Ошибка OpenRouter."""


class OpenRouterProvider(BaseHTTPProvider):
    name = "openrouter"
    api_key_env = "OPENROUTER_API_KEY"

    def submit(self, model: str, params: dict) -> str:
        card = self._card(model)
        if card.get("type") != "video":
            raise OpenRouterError(
                "openrouter: генерация изображений не поддерживается (только видео)")
        if params.get("audio") or params.get("video"):
            raise OpenRouterError("OpenRouter: этот адаптер не передаёт аудиовход или готовое видео")
        air = self._concrete_id(card, params.get("tier"))  # напр. google/veo-3.1
        body: dict = {"model": air, "prompt": params.get("prompt", ""),
                      "generate_audio": False}
        if params.get("duration") is not None:
            body["duration"] = params["duration"]
        if params.get("resolution"):
            body["resolution"] = params["resolution"]
        if params.get("aspect_ratio"):
            body["aspect_ratio"] = params["aspect_ratio"]
        frames = []
        if params.get("start_frame"):
            frames.append(self._frame(params["start_frame"], "first_frame"))
        if params.get("end_frame"):
            frames.append(self._frame(params["end_frame"], "last_frame"))
        if frames:
            body["frame_images"] = frames
        refs = params.get("refs") or []
        if refs:
            body["input_references"] = [
                {"type": "image_url", "image_url": {"url": self._media(r)}} for r in refs]

        resp = self._request("POST", _BASE, json_body=body)
        job_id = resp.get("id") if isinstance(resp, dict) else None
        if not isinstance(job_id, str) or not job_id or job_id != job_id.strip():
            raise OpenRouterError("OpenRouter не подтвердил ID задания")
        return job_id

    @staticmethod
    def _frame(value: str, frame_type: str) -> dict:
        return {"type": "image_url",
                "image_url": {"url": BaseHTTPProvider._media(value)},
                "frame_type": frame_type}

    def poll(self, job_id: str) -> dict:
        result = self._request("GET", f"{_BASE}/{quote(job_id, safe='')}")
        if not isinstance(result, dict) or result.get("id") not in (None, job_id):
            return {"status": "unknown"}
        return result

    def _status(self, result: dict) -> str:
        status = result.get("status") if isinstance(result, dict) else None
        return status if isinstance(status, str) else "unknown"

    def _result_url(self, result: dict) -> str:
        return self._single_result_url(result.get("unsigned_urls") if isinstance(result, dict) else None)

    def _download_file(self, url: str, dest: str) -> None:
        """unsigned_urls указывают на api/v1/videos/<id>/content и ТРЕБУЮТ Bearer
        (в отличие от CDN-ссылок WaveSpeed/Runware) — без него HTTP 401."""
        address = urlsplit(url)
        req = urllib.request.Request(url)
        if (address.scheme == "https" and address.hostname == "openrouter.ai"
                and address.port in (None, 443) and address.path.startswith("/api/v1/videos/")
                and address.path.endswith("/content")):
            req.add_unredirected_header("Authorization", f"Bearer {self._key()}")
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = resp.read()
        with open(dest, "wb") as f:
            f.write(data)
