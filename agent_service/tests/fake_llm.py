"""A stand-in for mlx_lm.server that replays recorded streams (fixtures/qwen_streams.jsonl).

The client talks to it through httpx.MockTransport, so the code path is the same as with the
real server: HTTP request in, Server-Sent Events out.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx

STREAMS = [json.loads(line) for line in
           (Path(__file__).parent / "fixtures" / "qwen_streams.jsonl").read_text().splitlines() if line]


def sse_body(chunks: list[str]) -> bytes:
    return "".join(f"data: {c}\n\n" for c in chunks).encode()


def replay_transport(*replies: list[str], requests: list | None = None) -> httpx.MockTransport:
    """Each request gets the next recorded reply (a list of raw `data:` payloads)."""
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":                  # LLMClient.ping(): health check, no reply used
            return httpx.Response(200, json={"object": "list", "data": []})
        if requests is not None:
            requests.append(json.loads(request.content))
        if not queue:
            return httpx.Response(500, json={"error": "fake LLM has no more replies"})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_body(queue.pop(0)))

    return httpx.MockTransport(handler)


def delta_chunk(content: str | None = None, tool_calls: list | None = None, finish: str | None = None) -> str:
    """One synthetic `data:` payload in the server's format."""
    delta = {}
    if content is not None:
        delta["content"] = content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    return json.dumps({"object": "chat.completion.chunk",
                       "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


def text_reply(*pieces: str) -> list[str]:
    return [delta_chunk(p) for p in pieces] + [delta_chunk(finish="stop"), "[DONE]"]
