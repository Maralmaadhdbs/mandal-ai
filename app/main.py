"""HTTP layer.  Run: uvicorn app.main:app"""
from __future__ import annotations

import hmac
import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

from .accounts import SESSION_DAYS, AccountError, Accounts  # noqa: E402
from .chat import ChatService  # noqa: E402  (reads the environment)
from .gemini import ModelError  # noqa: E402

STATIC = Path(__file__).parent / "static"
PER_MINUTE = 45  # requests from one address; an office shares one, and a spoken turn takes up to seven
PER_DAY = 400
MAX_JSON = 1_000_000  # bytes, more than eight long past turns
MAX_CHAT = 300_000  # bytes of one saved chat
NEW_ACCOUNTS = 10  # per address and day
COOKIE = "mandal_login"
MAX_AUDIO = 2_000_000  # bytes, about a minute of 16 kHz WAV


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.chat = ChatService()
    app.state.accounts = Accounts.from_env()
    yield
    if app.state.chat.model:
        await app.state.chat.model.close()


app = FastAPI(title="Мандал даатгалын AI зөвлөх", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


recent: defaultdict[str, deque] = defaultdict(deque)


def address(request: Request) -> str:
    # Vercel sets this header itself; elsewhere a visitor could make it up.
    return request.headers.get("x-forwarded-for", "") if os.getenv("VERCEL") else request.client.host if request.client else ""


def too_many(request: Request) -> str:
    """Keeps one visitor from using up the free quota for everyone. Counted per server process."""
    who = address(request)
    now = time.monotonic()
    if len(recent) > 5000:
        recent.clear()
    times = recent[who]
    while times and now - times[0] > 86400:
        times.popleft()
    if len(times) >= PER_DAY:
        return "Өнөөдрийн асуултын хязгаарт хүрлээ. Маргааш дахин оролдоно уу, эсвэл 7575-2000 руу залгана уу."
    if sum(now - t < 60 for t in times) >= PER_MINUTE:
        return "Хэт олон хүсэлт ирлээ. Нэг минутын дараа дахин оролдоно уу."
    times.append(now)
    return ""


@app.middleware("http")
async def limit(request: Request, call_next):
    if request.method == "POST" and (reason := too_many(request)):
        return failed(429, reason)
    if request.method in ("POST", "PUT") and request.url.path != "/api/transcribe":  # that one counts while reading
        size = request.headers.get("content-length", "")
        if not size.isdigit() or int(size) > (MAX_CHAT if request.method == "PUT" else MAX_JSON):
            return failed(413, "Хүсэлт хэт урт байна.")
    response = await call_next(request)
    response.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"})
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
    return failed(422, "Асуулт хоосон эсвэл хэт урт байна.")  # the default reply echoes the input and fails on half an emoji


class PastTurn(BaseModel):
    question: str = Field(max_length=2000)
    answer: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    session_id: str | None = Field(default=None, max_length=64)
    voice: bool = False
    history: list[PastTurn] = Field(default=[], max_length=8)


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    signature: str = Field(max_length=64)


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request) -> StreamingResponse:
    async def events():
        async for event in request.app.state.chat.ask(
                body.session_id, body.message, body.voice, [(t.question, t.answer) for t in body.history]):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def failed(status: int, text: str) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status)


@app.post("/api/transcribe")
async def transcribe(request: Request):
    model = request.app.state.chat.model
    if not model:
        return failed(503, "Дуут яриа AI түлхүүр шаарддаг.")
    audio = b""
    async for part in request.stream():
        audio += part
        if len(audio) > MAX_AUDIO:
            return failed(413, "Бичлэг хэт урт байна.")
    if audio[:4] != b"RIFF":
        return failed(415, "Дууны бичлэг уншигдсангүй.")
    try:
        return {"text": (await model.transcribe(audio, request.app.state.chat.vocabulary()))[:2000]}
    except ModelError as e:
        return failed(503, e.message)


@app.post("/api/speak")
async def speak(body: SpeakRequest, request: Request):
    """Reads an answer aloud. The signature proves that this server wrote the text."""
    service: ChatService = request.app.state.chat
    if not service.model or not hmac.compare_digest(service.sign(body.text).encode(), body.signature.encode()):
        return failed(403, "Унших хариулт алга.")
    audio = service.model.speak(body.text)
    try:
        first = await anext(audio)  # a failure here can still be reported as an error
    except (ModelError, StopAsyncIteration) as e:
        return failed(503, getattr(e, "message", "Дуу үүсгэж чадсангүй."))

    async def rest():
        yield first
        async for piece in audio:
            yield piece

    return StreamingResponse(rest(), media_type="application/octet-stream")


# --- accounts -----------------------------------------------------------------
# These are plain functions, so FastAPI runs them in threads and the database never holds up an answer.
class Person(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=200)


class SavedTurn(BaseModel):
    q: str = Field(max_length=2000)
    a: str = Field(max_length=20_000)
    sources: list[dict] = Field(default=[], max_length=10)
    done: bool = True


class SavedChat(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^[a-z0-9]{6,40}$")
    title: str = Field(max_length=200)
    at: float = Field(ge=0, le=1e14, allow_inf_nan=False)
    session: str | None = Field(default=None, max_length=64)
    turns: list[SavedTurn] = Field(max_length=300)


def accounts(request: Request) -> Accounts:
    if not request.app.state.accounts:
        raise HTTPException(503, "Нэвтрэх боломж одоогоор идэвхгүй байна.")
    return request.app.state.accounts


def person(request: Request) -> tuple[str, str]:
    if not (who := accounts(request).who(request.cookies.get(COOKIE))):
        raise HTTPException(401, "Дахин нэвтэрнэ үү.")
    return who


@app.exception_handler(HTTPException)
async def refused(request: Request, error: HTTPException) -> JSONResponse:
    return failed(error.status_code, str(error.detail))


@app.exception_handler(AccountError)
async def not_accepted(request: Request, error: AccountError) -> JSONResponse:
    return failed(400, str(error))


def welcome(request: Request, response: Response, name: str, token: str) -> dict:
    # SameSite=Strict: another site cannot act in the customer's name. HttpOnly: page scripts cannot read it.
    secure = bool(os.getenv("VERCEL")) or request.url.scheme == "https"
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, secure=secure, samesite="strict")
    return {"name": name}


joined: defaultdict[str, deque] = defaultdict(deque)


@app.post("/api/register")
def register(body: Person, request: Request, response: Response) -> dict:
    made, now = joined[address(request)], time.monotonic()
    while made and now - made[0] > 86400:
        made.popleft()
    if len(made) >= NEW_ACCOUNTS:
        raise HTTPException(429, "Өнөөдөр эндээс олон бүртгэл үүсгэсэн байна. Маргааш оролдоно уу.")
    name, token = accounts(request).register(body.name, body.password)
    made.append(now)
    return welcome(request, response, name, token)


@app.post("/api/login")
def login(body: Person, request: Request, response: Response) -> dict:
    return welcome(request, response, *accounts(request).login(body.name, body.password))


@app.post("/api/logout")
def logout(request: Request, response: Response) -> dict:
    if token := request.cookies.get(COOKIE):
        accounts(request).logout(token)
    response.delete_cookie(COOKIE)
    return {}


@app.get("/api/me")
def me(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    store = request.app.state.accounts
    who = store.who(request.cookies.get(COOKIE)) if store else None
    return {"available": bool(store), "name": who[1] if who else None, "chats": store.chats(who[0]) if who else []}


@app.post("/api/erase")
def erase(body: Person, request: Request, response: Response, who: tuple = Depends(person)) -> dict:
    accounts(request).erase(who[0], who[1], body.password)
    response.delete_cookie(COOKIE)
    return {}


@app.put("/api/chats")
def save_chat(body: SavedChat, request: Request, who: tuple = Depends(person)) -> dict:
    accounts(request).save(who[0], body.model_dump())
    return {}


@app.delete("/api/chats/{chat}")
def remove_chat(chat: str, request: Request, who: tuple = Depends(person)) -> dict:
    accounts(request).remove(who[0], chat)
    return {}


@app.get("/api/health")
async def health(request: Request) -> dict:
    service: ChatService = request.app.state.chat
    return {"ok": True, "mode": "ai" if service.model else "extract",
            "models": service.model.models if service.model else [],
            "voice": bool(service.model), "chunks": len(service.index.chunks), "data_fetched_at": service.index.fetched_at}


@app.get("/")
async def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")
