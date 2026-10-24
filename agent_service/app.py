"""Chat service: POST /chat streams one turn as Server-Sent Events (ARCHITECTURE.md section 9).

    .venv-llm/bin/uvicorn agent_service.app:app --host 127.0.0.1 --port 8001

Needs the model server (CHAT_LLM_URL, default http://127.0.0.1:8080) and the REST API that the
MCP server calls (CROSSWALK_API_URL, default http://localhost:8000). At startup it launches the
MCP server from .venv over stdio, then warms the model's prompt cache in the background; /health
says "ready" once that's done. One turn runs at a time, and there is one conversation, kept in
memory until POST /chat/reset or a restart.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from agent_service import events
from agent_service.docs_tool import DocsTool
from agent_service.llm import LLMClient, LLMUnavailable
from agent_service.loop import Agent, Event, MCPTools

log = logging.getLogger("agent_service")
if not log.handlers:            # uvicorn only configures its own loggers; show turn timings too
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
CORS_ORIGINS = os.environ.get("CHAT_CORS_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000")
MAX_MESSAGE_CHARS = 2000
MAX_CONTEXT_CHARS = 2000
PROBLEM_JSON = "application/problem+json"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    map_context: dict | None = Field(None, description="What the user is looking at, from the map app.")
    map_control: bool = Field(True, description="False: map actions are offered as buttons, not applied.")

    @field_validator("message")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message is blank")
        return v.strip()

    @field_validator("map_context")
    @classmethod
    def small_context(cls, v: dict | None) -> dict | None:
        if v is not None and len(json.dumps(v)) > MAX_CONTEXT_CHARS:
            raise ValueError(f"map_context is over {MAX_CONTEXT_CHARS} characters of JSON")
        return v


def load_docs():
    """The document search, or None (with a warning) when the index hasn't been built."""
    from rag.build_index import INDEX
    if not INDEX.exists():
        log.warning("no document index at %s; search_docs is off (build it: python -m rag.build_index)", INDEX)
        return None
    from rag.search import DocSearch
    return DocsTool(DocSearch(INDEX))


@asynccontextmanager
async def default_agent():
    llm = LLMClient()
    docs = await asyncio.to_thread(load_docs)          # loads the embedding model (~1.5 s)
    try:
        async with MCPTools() as tools:
            yield Agent(llm, tools, docs=docs)
    finally:
        await llm.aclose()
        if docs is not None:
            docs.search.close()


@dataclass
class ChatState:
    agent: Agent | None = None
    tools_error: str | None = None
    history: list[dict] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    warm: dict = field(default_factory=lambda: {"done": False, "running": False, "seconds": None, "error": None})
    warm_task: asyncio.Task | None = None


def problem(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse({"type": f"/errors#{code}", "title": code.replace("_", " ").capitalize(),
                         "status": status, "code": code, "detail": detail},
                        status_code=status, media_type=PROBLEM_JSON)


def create_app(agent_factory=default_agent, *, warm_up: bool = True) -> FastAPI:
    state = ChatState()

    async def warm() -> None:
        async with state.lock:
            state.warm["running"] = True
            started = time.perf_counter()
            try:
                await state.agent.warm_up()
                state.warm["done"] = True
            except LLMUnavailable as exc:
                state.warm["error"] = exc.detail
                log.warning("warm-up failed: %s", exc.detail)
            finally:
                state.warm.update(running=False, seconds=round(time.perf_counter() - started, 1))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            try:
                state.agent = await stack.enter_async_context(agent_factory())
            except Exception as exc:          # chat reports TOOLS_UNAVAILABLE; /health says why
                state.tools_error = f"Could not start the crosswalk tools: {exc}"
                log.error(state.tools_error)
            if state.agent is not None and warm_up:
                state.warm_task = asyncio.create_task(warm())
            yield
            if state.warm_task is not None:
                state.warm_task.cancel()

    app = FastAPI(title="Crosswalk chat", version="1.0.0", lifespan=lifespan)
    app.state.chat = state
    app.add_middleware(CORSMiddleware, allow_origins=[o for o in CORS_ORIGINS.split(",") if o],
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        detail = "; ".join(f"{'.'.join(map(str, e['loc'][1:]))}: {e['msg']}" for e in exc.errors())
        return problem(422, "INVALID_REQUEST", detail)

    async def turn(req: ChatRequest):
        if state.agent is None:
            yield Event("error", {"code": "TOOLS_UNAVAILABLE", "detail": state.tools_error})
            return
        if state.lock.locked():
            if state.warm["running"]:
                yield Event("error", {"code": "WARMING_UP",
                                      "detail": "The model is still loading the instructions (about 30 s). Try again shortly."})
            else:
                yield Event("error", {"code": "BUSY", "detail": "Another question is still being answered."})
            return
        async with state.lock:
            started = time.perf_counter()
            async for event in state.agent.run_turn(state.history, req.message, req.map_context,
                                                    map_control=req.map_control):
                if event.type in ("done", "error"):
                    log.info("turn %s in %.1fs: %s", event.type, time.perf_counter() - started,
                             event.data.get("code") or event.data.get("usage"))
                yield event

    @app.post("/chat")
    async def chat(req: ChatRequest) -> StreamingResponse:
        return StreamingResponse(events.stream(turn(req)), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/chat/reset")
    async def reset():
        if state.lock.locked():
            return problem(409, "BUSY", "A question is being answered; reset after it finishes.")
        state.history.clear()
        return {"status": "cleared"}

    @app.get("/health")
    async def health():
        llm = state.agent.llm if state.agent else None
        reachable = await llm.ping() if llm else False
        tools_ok = state.agent is not None
        if state.warm["running"]:
            status = "warming"
        elif tools_ok and reachable and state.warm["done"]:
            status = "ready"
        else:
            status = "degraded"
        return {"status": status,
                "model": {"url": llm.base_url if llm else None, "name": llm.model if llm else None,
                          "reachable": reachable},
                "tools": {"ok": tools_ok,
                          "names": [t["function"]["name"] for t in state.agent.tools.tools] if tools_ok else [],
                          "error": state.tools_error},
                "docs": {"ok": bool(state.agent and state.agent.docs),
                         "passages": state.agent.docs.search.size if state.agent and state.agent.docs else 0},
                "warm_up": {k: state.warm[k] for k in ("done", "seconds", "error")},
                "busy": state.lock.locked(), "history_messages": len(state.history)}

    return app


app = create_app()
