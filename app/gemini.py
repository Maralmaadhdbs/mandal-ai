"""Google Gemini over its REST streaming endpoint.

The free tier limits requests per model and is sometimes overloaded, so several free models are
tried in order: when one is out of quota, failing or slow to start, the next one answers.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from .reader import LiveReader, aloud

log = logging.getLogger("mandal")

API = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODELS = "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-helium"
HEAR_MODELS = ["gemini-transcribe-1", "gemini-3.5-transcribe"]
# Most natural first. The free tier allows about 10 requests a day for each, so the older ones are reserves.
SPEAK_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
STYLED = set(SPEAK_MODELS[:2])  # the older ones refuse a request that sets a speaking style
VOICE = "Vindemiatrix"
STYLE = "warm, relaxed phone conversation, like a kind Mongolian colleague talking to a friend, natural pace, not reading"
SLOW_START = 4.0  # seconds without any text before moving on
LOST = "AI үйлчилгээтэй холбогдож чадсангүй. Интернэтээ шалгаад дахин оролдоно уу."
TRY_NEXT = {404, 429, 500, 502, 503, 504}


class ModelError(Exception):
    """`message` is safe to show to the customer; the exception text is for the log."""

    def __init__(self, message: str, detail: str):
        super().__init__(detail)
        self.message = message


class Dropped(ModelError):
    """The connection ended after part of the answer had arrived."""

    def __init__(self, detail: str, model: str):
        super().__init__(LOST, detail)
        self.model = model


class HttpStatus(Exception):
    """(status code, start of the response body)"""


@dataclass
class Piece:
    text: str = ""
    audio: bytes = b""  # 16-bit mono PCM, 24 kHz
    stop: str | None = None
    info: dict = field(default_factory=dict)


class Gemini:
    def __init__(self, key: str, models: list[str], thinking: str = "minimal",
                 transport: httpx.AsyncBaseTransport | None = None, slow_start: float = SLOW_START,
                 live: LiveReader | None = None):
        self.live = live
        self.key, self.models, self.thinking, self.slow_start = key, models, thinking, slow_start
        self.http = httpx.AsyncClient(headers={"x-goog-api-key": key}, transport=transport,
                                      timeout=httpx.Timeout(60, connect=10))

    @classmethod
    def from_env(cls) -> Gemini | None:
        key = os.getenv("GEMINI_API_KEY", "").strip()
        models = [m.strip() for m in (os.getenv("GEMINI_MODELS") or DEFAULT_MODELS).split(",") if m.strip()]
        return cls(key, models, os.getenv("GEMINI_THINKING") or "minimal",
                   live=LiveReader(key, os.getenv("GEMINI_VOICE") or VOICE)) if key else None

    async def close(self) -> None:
        if self.live:
            await self.live.close()
        await self.http.aclose()

    async def stream(self, system: str, contents: list[dict], avoid: str | None = None) -> AsyncIterator[Piece]:
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "generationConfig": {"maxOutputTokens": 8192, "thinkingConfig": {"thinkingLevel": self.thinking}}}
        async for piece in self._run(sorted(self.models, key=lambda m: m == avoid), body):
            yield piece

    async def transcribe(self, wav: bytes, vocabulary: list[str] = ()) -> str:
        audio = {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode()}}
        body = {"contents": [{"role": "user", "parts": [audio]}],
                "generationConfig": {"audioTranscriptionConfig": {
                    "languageCodes": ["mn-MN"], "customVocabulary": list(vocabulary)}}}
        return "".join([p.text async for p in self._run(HEAR_MODELS, body)]).strip()

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        if self.live:
            began = False
            try:
                async for sound in self.live.speak(text):
                    began = True
                    yield sound
                return
            except Exception as e:  # network, quota, timeout: the ordinary voices take over
                log.warning("live voice: %s%s", type(e).__name__, " midway" if began else "")
                if began:
                    return  # starting again would repeat what was already heard
        text = aloud(text)
        # Only this endpoint accepts a speaking style apart from the text; in the text it would be read aloud.
        said = {"type": "text", "text": text, "annotations": [{"type": "speech_metadata", "style": STYLE}]}
        body = {"input": [{"type": "user_input", "content": [said]}], "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": os.getenv("GEMINI_VOICE") or VOICE}]}, "stream": True}
        async for piece in self._run(SPEAK_MODELS, body):
            if piece.audio:
                yield piece.audio

    async def _run(self, models: list[str], body: dict) -> AsyncIterator[Piece]:
        status, retry_first, lost = 0, False, ""
        for n, model in enumerate([*models, models[0]]):
            again = n == len(models)
            if again and not (retry_first and n > 1):
                break  # a second try only helps when the first model was slow or the connection dropped
            limit = self.slow_start if n < len(models) - 1 else None
            pieces, began, lost = self._one(model, body), False, ""
            try:
                # Only the wait for the first text is limited; an answer that has begun is never cut off.
                first = await asyncio.wait_for(anext(pieces), limit)
                began = True
                yield first
                async for piece in pieces:
                    yield piece
                return
            except asyncio.TimeoutError:
                log.warning("%s was slow to start", model)
                status, retry_first = 504, retry_first or n == 0
                continue
            except StopAsyncIteration:
                log.warning("%s sent an empty answer", model)
                status = 502
                continue
            except (httpx.HTTPError, ValueError) as e:  # ValueError: a damaged line in the stream
                lost = type(e).__name__
                log.warning("%s: connection lost (%s)", model, lost)
                if began:
                    raise Dropped(lost, model) from e
                status, retry_first = 503, retry_first or n == 0
                continue
            except HttpStatus as e:
                status, detail = e.args
                if began:  # an overloaded model can also give up in the middle of an answer
                    log.warning("%s stopped midway with %s", model, status)
                    raise Dropped(str(status), model) from e
            log.warning("%s returned %s", model, status)
            if status in (401, 403) or "API_KEY" in detail or "API key" in detail:
                raise ModelError("AI түлхүүр буруу эсвэл хүчингүй байна. .env файлаа шалгана уу.", f"{status} {detail}")
            if status not in TRY_NEXT:
                raise ModelError("Түр саатал гарлаа. Дахин оролдох эсвэл 7575-2000 руу залгана уу.", f"{status} {detail}")
        if lost:
            raise ModelError(LOST, f"{lost} on every model")
        if status == 429:
            raise ModelError("Үнэгүй эрхийн асуултын хязгаарт хүрлээ. Нэг минутын дараа дахин асууна уу. "
                             "Хэвээр байвал өдрийн эрх дууссан байна.", "429 on every model")
        raise ModelError("Түр саатал гарлаа. Дахин оролдох эсвэл 7575-2000 руу залгана уу.", f"{status} on every model")

    async def _one(self, model: str, body: dict) -> AsyncIterator[Piece]:
        speech = "input" in body
        if speech and model not in STYLED:
            said = {k: v for k, v in body["input"][0]["content"][0].items() if k != "annotations"}
            body = {**body, "input": [{"type": "user_input", "content": [said]}]}
        url = f"{API}/interactions" if speech else f"{API}/models/{model}:streamGenerateContent"
        async with self.http.stream("POST", url, params=None if speech else {"alt": "sse"},
                                    json={"model": model, **body} if speech else body) as res:
            if res.status_code != 200:
                raise HttpStatus(res.status_code, (await res.aread()).decode("utf-8", "replace")[:300])
            stray = ""  # an error can arrive with status 200, inside the stream or as plain JSON after it
            async for line in res.aiter_lines():
                if line.startswith("data:") and line[5:].strip() != "[DONE]":
                    data = json.loads(line[5:])
                    if data.get("error"):
                        raise HttpStatus(data["error"].get("code") or 503, str(data["error"])[:300])
                    piece = self._sound(data) if speech else self._parse(data, model)
                    if piece.text or piece.audio or piece.stop:
                        yield piece
                elif line.strip() and len(stray) < 2000:
                    stray += line
            if '"error"' in stray:
                raise HttpStatus(503, stray[:300])

    @staticmethod
    def _sound(data: dict) -> Piece:
        delta = data.get("delta") or {}
        return Piece(audio=base64.b64decode(delta.get("data") or "") if delta.get("type") == "audio" else b"")

    @staticmethod
    def _parse(data: dict, model: str) -> Piece:
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts") or []
        usage = data.get("usageMetadata") or {}
        return Piece(
            text="".join(p.get("text", "") for p in parts if not p.get("thought")),
            audio=b"".join(base64.b64decode(p["inlineData"]["data"]) for p in parts if "inlineData" in p),
            stop=candidate.get("finishReason") or ("BLOCKED" if data.get("promptFeedback", {}).get("blockReason") else None),
            info={"model": model, "input_tokens": usage.get("promptTokenCount", 0),
                  "cache_read": usage.get("cachedContentTokenCount", 0),
                  "output_tokens": usage.get("candidatesTokenCount", 0)})
