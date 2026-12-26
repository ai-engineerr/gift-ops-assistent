"""HTTP API."""
import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .agent import run_turn
from .llm import MODEL, ModelUnavailable, Ollama
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

# ponytail: one request at a time. A CPU model is the bottleneck anyway; use a lock per session if it is ever not.
chat_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app):
    app.state.store = Store(os.getenv("DB_PATH", "state/ops.db"))
    app.state.llm = Ollama()
    threading.Thread(target=app.state.llm.prepare, daemon=True).start()
    yield


app = FastAPI(title="GIFT City Ops Assistant", lifespan=lifespan)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class ToolCall(BaseModel):
    name: str
    arguments: object
    ok: bool
    result: dict


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    tool_calls: list[ToolCall]


@app.post("/chat")
def chat(req: ChatRequest) -> ChatResponse:
    if app.state.llm.state != "ready":
        raise HTTPException(503, f"The model is not ready yet ({app.state.llm.state}). See GET /health.")
    with chat_lock:
        try:
            out = run_turn(app.state.llm, app.state.store, req.session_id, req.message)
        except ModelUnavailable as e:
            raise HTTPException(503, str(e)) from e
    return ChatResponse(session_id=req.session_id, **out)


@app.get("/work-orders")
def work_orders() -> list[dict]:
    return app.state.store.list_work_orders()


@app.get("/health")
def health() -> dict:
    loaded = app.state.llm.loaded()
    return {"status": "ok" if loaded and app.state.llm.state == "ready" else "not ready",
            "model": MODEL, "model_loaded": loaded, "detail": app.state.llm.state}
