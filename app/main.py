"""HTTP layer.  Run: uvicorn app.main:app"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

from .chat import ChatService  # noqa: E402  (reads the environment)

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.chat = ChatService()
    warm = None
    if os.getenv("PREWARM", "1") == "1":
        warm = asyncio.create_task(app.state.chat.prewarm())
    yield
    if warm:
        warm.cancel()


app = FastAPI(title="Мандал даатгалын AI зөвлөх", lifespan=lifespan)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    session_id: str | None = Field(default=None, max_length=64)


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request) -> StreamingResponse:
    async def events():
        async for event in request.app.state.chat.ask(body.session_id, body.message):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/health")
async def health(request: Request) -> dict:
    service: ChatService = request.app.state.chat
    return {"ok": True, "mode": "ai" if service.client else "extract", "model": service.model,
            "chunks": len(service.index.chunks), "data_fetched_at": service.index.fetched_at}


@app.get("/")
async def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")
