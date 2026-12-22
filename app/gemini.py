"""Google Gemini over its REST streaming endpoint.

The free tier limits requests per model, so several free models are tried in order: when one is
out of quota or overloaded, the next one answers.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("mandal")

BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODELS = "gemini-helium,gemini-3.5-flash-lite,gemini-3.1-flash-lite"
TRY_NEXT = {404, 429, 500, 502, 503, 504}


class ModelError(Exception):
    """`message` is safe to show to the customer; the exception text is for the log."""

    def __init__(self, message: str, detail: str):
        super().__init__(detail)
        self.message = message


@dataclass
class Piece:
    text: str = ""
    stop: str | None = None
    info: dict = field(default_factory=dict)


class Gemini:
    def __init__(self, key: str, models: list[str], thinking: str = "low", transport: httpx.AsyncBaseTransport | None = None):
        self.models, self.thinking = models, thinking
        self.http = httpx.AsyncClient(headers={"x-goog-api-key": key}, transport=transport,
                                      timeout=httpx.Timeout(60, connect=10))

    @classmethod
    def from_env(cls) -> Gemini | None:
        key = os.getenv("GEMINI_API_KEY", "").strip()
        models = [m.strip() for m in (os.getenv("GEMINI_MODELS") or DEFAULT_MODELS).split(",") if m.strip()]
        return cls(key, models, os.getenv("GEMINI_THINKING") or "low") if key else None

    async def close(self) -> None:
        await self.http.aclose()

    async def stream(self, system: str, contents: list[dict]) -> AsyncIterator[Piece]:
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "generationConfig": {"maxOutputTokens": 8192, "thinkingConfig": {"thinkingLevel": self.thinking}}}
        status = 0
        for model in self.models:
            try:
                async with self.http.stream("POST", f"{BASE}/{model}:streamGenerateContent",
                                            params={"alt": "sse"}, json=body) as res:
                    if res.status_code == 200:
                        async for line in res.aiter_lines():
                            if line.startswith("data:"):
                                yield self._parse(json.loads(line[5:]), model)
                        return
                    status, detail = res.status_code, (await res.aread()).decode("utf-8", "replace")[:300]
            except httpx.HTTPError as e:
                raise ModelError("AI үйлчилгээтэй холбогдож чадсангүй. Интернэтээ шалгаад дахин оролдоно уу.",
                                 type(e).__name__) from e
            log.warning("%s returned %s", model, status)
            if status in (401, 403) or "API_KEY" in detail or "API key" in detail:
                raise ModelError("AI түлхүүр буруу эсвэл хүчингүй байна. .env файлаа шалгана уу.", f"{status} {detail}")
            if status not in TRY_NEXT:
                raise ModelError("Түр саатал гарлаа. Дахин оролдох эсвэл 7575-2000 руу залгана уу.", f"{status} {detail}")
        if status == 429:
            raise ModelError("Үнэгүй эрхийн асуултын хязгаарт хүрлээ. Нэг минутын дараа дахин асууна уу. "
                             "Хэвээр байвал өдрийн эрх дууссан байна.", "429 on every model")
        raise ModelError("Түр саатал гарлаа. Дахин оролдох эсвэл 7575-2000 руу залгана уу.", f"{status} on every model")

    @staticmethod
    def _parse(data: dict, model: str) -> Piece:
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts") or []
        usage = data.get("usageMetadata") or {}
        return Piece(
            text="".join(p.get("text", "") for p in parts if not p.get("thought")),
            stop=candidate.get("finishReason") or ("BLOCKED" if data.get("promptFeedback", {}).get("blockReason") else None),
            info={"model": model, "input_tokens": usage.get("promptTokenCount", 0),
                  "cache_read": usage.get("cachedContentTokenCount", 0),
                  "output_tokens": usage.get("candidatesTokenCount", 0)})
