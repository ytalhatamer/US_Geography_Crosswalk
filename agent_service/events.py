"""Server-Sent Events for POST /chat (ARCHITECTURE.md section 9.4).

Each event is `event: <type>` + one line of JSON. Every stream ends with exactly one `done`,
also after an error, so the Ask tab can always re-enable its input.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

from agent_service.loop import Event

log = logging.getLogger("agent_service")


def sse(type_: str, data: dict) -> str:
    return f"event: {type_}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def stream(events: AsyncIterator[Event]) -> AsyncIterator[str]:
    error = None
    try:
        async for event in events:
            yield sse(event.type, event.data)
            if event.type == "done":
                return
            if event.type == "error":
                error = event.data.get("code")
    except Exception:
        log.exception("chat turn failed")
        error = "INTERNAL"
        yield sse("error", {"code": error, "detail": "The chat service hit an unexpected error; see its log."})
    finally:
        # Close the turn now (it holds the one-turn-at-a-time lock) instead of leaving it to
        # garbage collection after an early return on `done` or a client disconnect.
        aclose = getattr(events, "aclose", None)
        if aclose is not None:
            await aclose()
    yield sse("done", {"error": error})
