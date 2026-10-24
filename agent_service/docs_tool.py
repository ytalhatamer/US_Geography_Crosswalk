"""search_docs: concept and how-to answers from the project's own docs, with citations (rag/).

Passages below the relevance floor are dropped; if none are left the model is told nothing
relevant was found, which (per the scope rules) leads to out_of_scope rather than a guess. The
floor sits in the gap measured on 2026-10-24: in-scope questions scored 0.62-0.83 (top cosine),
off-topic ones 0.27-0.50.
"""
from __future__ import annotations

import asyncio
import json

FLOOR = 0.55
NAME = "search_docs"
NOTHING = ("NO_RELEVANT_DOCS: nothing in the project docs answers this. If the question isn't about "
           "the crosswalk data, these docs or this app, call out_of_scope; otherwise say the docs don't cover it.")

SEARCH_DOCS = {"type": "function", "function": {
    "name": NAME,
    "description": "Search the project documentation (README, architecture, API guide, error codes, REST and "
                   "MCP examples) for concept and how-to questions: what fields mean, methodology, data "
                   "sources and vintages, errors, the APIs, how this map app works. Returns passages with "
                   "their headings; answer only from them.",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "description": "The question, in your own words"}},
        "required": ["query"], "additionalProperties": False}}}


class DocsTool:
    def __init__(self, search, *, k: int = 3, floor: float = FLOOR):
        self.search, self.k, self.floor = search, k, floor

    async def run(self, query: str) -> tuple[str, list[str]]:
        """(text for the model, headings to cite). Searching embeds the query, so it runs in a thread."""
        hits = await asyncio.to_thread(self.search.search, query, self.k)
        hits = [h for h in hits if h.score >= self.floor]
        if not hits:
            return NOTHING, []
        passages = [{"source": h.heading, "text": h.text.split("\n\n", 1)[-1]} for h in hits]
        return json.dumps({"passages": passages}, ensure_ascii=False), [h.heading for h in hits]
