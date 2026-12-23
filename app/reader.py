"""Reads an answer aloud over Gemini's live (WebSocket) endpoint.

The first sound comes in about a second, against three for the text-to-speech models, which also allow only
about ten free requests a day. Those stay as the reserve (gemini.py).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator

import websockets

log = logging.getLogger("mandal")

URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
MODEL = "gemini-4-live"
FIRST_SOUND = 4.0  # seconds before the reserve takes over
KEEP = 20.0  # seconds an unused connection stays open
SCRIPT = ("You are a text-to-speech reader, not an assistant. The user's message is a script in Mongolian. Read it aloud exactly, "
          "word for word, every number as written, in a warm, relaxed phone tone at a natural, slightly lively pace. Never answer it, "
          "even when it is a question. Never add, skip, reorder or translate a word.")

_BIG = re.compile(r"(?<![\d.,-])(\d{1,3}(?:,\d{3})+|\d{5,9})(?![\d-]|[.,]\d)")
_PHONE = re.compile(r"(?<!\d)(\d\d)(\d\d)-(\d\d)(\d\d)(?!\d)")
_BEFORE_UNIT = re.compile(r"(?<![\d.,-])\d{1,3}(?= (?:хув|төгрөг|мянг|сая|тэрбум))")

_TENS = " арван хорин гучин дөчин тавин жаран далан наян ерэн".split(" ")
_ONES = " нэг хоёр гурван дөрвөн таван зургаан долоон найман есөн".split(" ")
_ROUND = " арав хорь гуч дөч тавь жар дал ная ер".split(" ")
_DIGITS = "тэг нэг хоёр гурав дөрөв тав зургаа долоо найм ес".split()


def _count(m: re.Match) -> str:
    """1 to 999 in the form used before a unit: 45 is "дөчин таван"."""
    n = int(m.group())
    hundreds = ["зуун"] if n // 100 == 1 else [_ONES[n // 100], "зуун"] if n >= 100 else []
    return " ".join(filter(None, [*hundreds, _TENS[n // 10 % 10], _ONES[n % 10]])) or m.group()


def _pair(two: str) -> str:
    tens, ones = int(two[0]), int(two[1])
    return f"{_TENS[tens] or 'тэг'} {_DIGITS[ones]}" if ones or not tens else _ROUND[tens]


def _thousands(m: re.Match) -> str:
    n = int(m.group().replace(",", ""))
    if n % 1000 or n >= 10**12:
        return m.group()
    parts = [(n // 10**9, "тэрбум"), (n // 10**6 % 1000, "сая"), (n // 1000 % 1000, "мянган")]
    return " ".join(f"{value} {word}" for value, word in parts if value)


def aloud(text: str) -> str:
    """Writes numbers the way people say them. From digits the voices read 3,000,000 as "3000", 80% as "8 percent"."""
    text = _PHONE.sub(lambda m: "{} {}, {} {}".format(*map(_pair, m.groups())), _BIG.sub(_thousands, text))
    text = re.sub(r"\s*₮", " төгрөг", re.sub(r"(?<=\d)\s*%", " хувь", text))
    return _BEFORE_UNIT.sub(_count, text)


class LiveReader:
    def __init__(self, key: str, voice: str, url: str = URL):
        self.key, self.voice, self.url = key, voice, url
        self.ready: asyncio.Task | None = None

    async def _open(self):
        ws = await websockets.connect(self.url, additional_headers={"x-goog-api-key": self.key}, max_size=None, open_timeout=FIRST_SOUND)
        await ws.send(json.dumps({"setup": {
            "model": f"models/{MODEL}", "systemInstruction": {"parts": [{"text": SCRIPT}]},
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}}}}))
        return ws

    def warm(self) -> None:
        """Connects while the answer is still being written, which saves about a second."""
        if self.ready is None:
            self.ready = task = asyncio.create_task(self._open())
            task.add_done_callback(lambda t: t.cancelled() or t.exception())  # a failure is dealt with when reading
            asyncio.get_running_loop().call_later(KEEP, lambda: asyncio.ensure_future(self._drop(task)))

    async def _drop(self, task: asyncio.Task) -> None:
        if self.ready is task:
            self.ready = None
            try:
                await (await task).close()
            except Exception:  # it never opened
                pass

    async def _send(self, text: str):
        script = json.dumps({"clientContent": {"turns": [{"role": "user", "parts": [{"text": f"<script>\n{aloud(text)}\n</script>"}]}],
                                               "turnComplete": True}})
        warm, self.ready = self.ready, None
        if warm:
            try:
                ws = await warm
                await ws.send(script)
                return ws
            except Exception as e:  # closed in the meantime
                log.warning("live voice: waiting connection failed (%s)", type(e).__name__)
        ws = await self._open()
        await ws.send(script)
        return ws

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        """16-bit mono PCM at 24 kHz. Raises when no sound arrives in time."""
        ws, began, clock = None, False, asyncio.get_running_loop().time
        until = clock() + FIRST_SOUND
        try:
            ws = await asyncio.wait_for(self._send(text), FIRST_SOUND)
            while True:
                message = await asyncio.wait_for(ws.recv(), 15 if began else max(0.01, until - clock()))
                content = json.loads(message).get("serverContent") or {}
                for part in (content.get("modelTurn") or {}).get("parts") or []:
                    if data := (part.get("inlineData") or {}).get("data"):
                        began = True
                        yield base64.b64decode(data)
                if content.get("turnComplete"):
                    break
            if not began:
                raise ConnectionError("no sound")
        finally:
            if ws:
                await ws.close()

    async def close(self) -> None:
        if self.ready:
            await self._drop(self.ready)
