"""Build the document index the chat searches (`search_docs`).

    .venv-llm/bin/python -m rag.build_index          # -> data/rag/index.duckdb (gitignored)

The corpus is the project's own documentation: README, ARCHITECTURE, the REST and MCP examples,
and the API guide and error codes that the API serves at /reference (read from backend/docs.py
and backend/errors.py, so the index says exactly what the API says). Each Markdown section
becomes one or more ~400-token passages that keep their heading path, e.g.
"ARCHITECTURE.md > 9. Local chatbot > 9.5 Prompt layout and caching". Mermaid diagrams are dropped.
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb

REPO = Path(__file__).resolve().parent.parent
INDEX = REPO / "data" / "rag" / "index.duckdb"
DOC_FILES = ("README.md", "ARCHITECTURE.md", "docs/REST_EXAMPLES.md", "docs/MCP_EXAMPLES.md")
TARGET_TOKENS = 400
MIN_TOKENS = 40          # smaller sections are merged into the passage before them

FENCE = re.compile(r"^\s*(```|~~~)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


@dataclass(frozen=True)
class Passage:
    source: str
    heading: str          # "README.md > 3. Run the API > Errors"
    text: str             # heading line + body: what gets embedded and what the model reads
    tokens: int


def _clean(heading: str) -> str:
    heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)        # [text](link) -> text
    return re.sub(r"[`*]", "", heading).strip()


def sections(markdown: str) -> list[tuple[list[str], str]]:
    """[(heading path, body)] in order. Headings inside code blocks don't count; mermaid is dropped."""
    out, path, body = [], [], []
    in_fence = skipping = False
    for line in markdown.splitlines():
        if FENCE.match(line):
            if not in_fence:
                in_fence = True
                skipping = line.strip().lstrip("`~").strip().lower().startswith("mermaid")
            else:
                in_fence = False
                if skipping:
                    skipping = False
                    continue
            if skipping:
                continue
        elif not in_fence and (m := HEADING.match(line)):
            out.append((path, body))
            path = path[:len(m[1]) - 1] + [_clean(m[2])]
            body = []
            continue
        if not skipping:
            body.append(line)
    out.append((path, body))
    return [(p, "\n".join(b).strip()) for p, b in out if "\n".join(b).strip()]


def blocks(body: str) -> list[str]:
    """Paragraphs, list/table runs and whole code blocks (blank lines inside code don't split)."""
    out, current, in_fence = [], [], False
    for line in body.split("\n"):
        if FENCE.match(line):
            in_fence = not in_fence
        if not line.strip() and not in_fence:
            if current:
                out.append("\n".join(current))
                current = []
        else:
            current.append(line)
    if current:
        out.append("\n".join(current))
    return out


def _pack(parts: list[str], count: Callable[[str], int], target: int, sep: str) -> list[str]:
    """Greedily join parts with `sep` into pieces of at most ~target tokens."""
    out, current = [], []
    for part in parts:
        if current and count(sep.join([*current, part])) > target:
            out.append(sep.join(current))
            current = []
        current.append(part)
    if current:
        out.append(sep.join(current))
    return out


def _chunks(parts: list[str], count: Callable[[str], int], target: int) -> list[str]:
    out, current = [], []
    for part in parts:
        if count(part) > target * 1.5 and "\n" in part:             # one huge block: pack it by lines
            if current:
                out.append("\n\n".join(current))
                current = []
            out.extend(_pack(part.split("\n"), count, target, "\n"))
            continue
        if current and count("\n\n".join([*current, part])) > target:
            out.append("\n\n".join(current))
            current = []
        current.append(part)
    if current:
        out.append("\n\n".join(current))
    return out


LEAD_IN = re.compile(r"^(?:[-*]\s+)?\*\*([^*\n]{2,80}?)\*\*")
BULLET = re.compile(r"^[-*]\s+")
TERM_ROW = re.compile(r"^\|\s*`([^`|]{1,40})`\s*\|")          # | `afact` | Share of ... |


def _items(part: str) -> list[str]:
    """A bullet list whose items open with bold lead-ins, split into one part per item."""
    lines = part.split("\n")
    if sum(bool(LEAD_IN.match(l) and BULLET.match(l)) for l in lines) < 2:
        return [part]
    items: list[list[str]] = []
    for line in lines:
        if BULLET.match(line) or not items:
            items.append([line])
        else:
            items[-1].append(line)                          # continuation line of the item
    return ["\n".join(i) for i in items]


def glossary(heading: str, body: str, count: Callable[[str], int]) -> list[Passage]:
    """One small passage per row of a definition table (rows starting with a `term`), so a question
    about one term can match that term's row instead of a long table that also defines ten others."""
    out = []
    for part in blocks(body):
        lines = part.split("\n")
        rows = [l for l in lines if TERM_ROW.match(l)]
        if len(rows) < 3 or not lines[0].startswith("|"):
            continue
        header = "\n".join(lines[:2]) if len(lines) > 1 and set(lines[1]) <= set("|-: ") else ""
        for row in rows:
            term = TERM_ROW.match(row)[1]
            text = f"{heading} > {term}\n\n{header}\n{row}".replace("\n\n\n", "\n\n")
            out.append(Passage(heading.split(" > ")[0], f"{heading} > {term}", text, count(text)))
    return out


def _topics(parts: list[str]) -> list[tuple[str | None, list[str]]]:
    """Paragraphs that open with a bold lead-in ("**Why recompute afact?** ...") start a new topic:
    the docs use them as small headings, so each gets its own passage and a heading of its own."""
    topics: list[tuple[str | None, list[str]]] = [(None, [])]
    for part in (item for p in parts for item in _items(p)):
        m = LEAD_IN.match(part)
        if m:
            topics.append((m[1].strip().rstrip(".:").strip(), [part]))
        else:
            topics[-1][1].append(part)
    return [(title, group) for title, group in topics if group]


def split_markdown(source: str, markdown: str, count: Callable[[str], int], *,
                   target: int = TARGET_TOKENS, min_tokens: int = MIN_TOKENS) -> list[Passage]:
    passages: list[Passage] = []
    extra: list[Passage] = []
    for path, body in sections(markdown):
        extra += glossary(" > ".join([source, *path]), body, count)
        for title, group in _topics(blocks(body)):
            heading = " > ".join([source, *path, *([_clean(title)] if title else [])])
            for chunk in _chunks(group, count, target):
                text = f"{heading}\n\n{chunk}"
                passages.append(Passage(source, heading, text, count(text)))
    merged: list[Passage] = []
    for p in passages:
        prev = merged[-1] if merged else None
        if prev and p.tokens < min_tokens and prev.source == p.source and prev.tokens + p.tokens <= target * 1.25:
            text = f"{prev.text}\n\n{p.text}"
            merged[-1] = Passage(prev.source, prev.heading, text, count(text))
        else:
            merged.append(p)
    return merged + extra


def errors_markdown() -> str:
    from backend.errors import ERRORS
    lines = ["# Error codes", "",
             "Every API error is application/problem+json with a stable `code`; programs should branch on "
             "`code`, not on the wording of `detail`. The MCP tools start their error messages with the same code.", ""]
    for e in ERRORS.values():
        lines += [f"## {e.code} (HTTP {e.status})", "", f"**{e.title}.** {e.description}",
                  "", f"Example detail: {e.example}", ""]
    return "\n".join(lines)


def corpus() -> list[tuple[str, str]]:
    """(source name, markdown) for every document in the index."""
    from backend.docs import DESCRIPTION
    docs = [(name, (REPO / name).read_text()) for name in DOC_FILES]
    return docs + [("API guide", "# API guide\n\n" + DESCRIPTION), ("Error codes", errors_markdown())]


def write_index(path: Path, passages: list[Passage], vectors: list[list[float]], model: str) -> None:
    """Write to a temporary file and rename, so a reader never sees a half-built index."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    dim = len(vectors[0])
    con = duckdb.connect(str(tmp))
    con.execute(f"CREATE TABLE passages (id INTEGER, source VARCHAR, heading VARCHAR, text VARCHAR, "
                f"tokens INTEGER, embedding FLOAT[{dim}])")
    con.executemany("INSERT INTO passages VALUES (?, ?, ?, ?, ?, ?)",
                    [(i, p.source, p.heading, p.text, p.tokens, v) for i, (p, v) in enumerate(zip(passages, vectors))])
    con.execute("CREATE TABLE meta (key VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("model", model), ("dim", str(dim)), ("passages", str(len(passages))),
        ("built_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))])
    con.close()
    os.replace(tmp, path)


def build(path: Path = INDEX, embedder=None) -> list[Passage]:
    if embedder is None:
        from rag.embedder import Embedder
        embedder = Embedder()
    passages = [p for source, md in corpus() for p in split_markdown(source, md, embedder.count_tokens)]
    vectors = embedder.documents([p.text for p in passages])
    write_index(path, passages, vectors, embedder.name)
    return passages


def main() -> None:
    started = time.perf_counter()
    passages = build()
    tokens = sorted(p.tokens for p in passages)
    print(f"{len(passages)} passages from {len({p.source for p in passages})} documents "
          f"(tokens: median {tokens[len(tokens) // 2]}, max {tokens[-1]}) -> {INDEX.relative_to(REPO)} "
          f"in {time.perf_counter() - started:.1f} s")


if __name__ == "__main__":
    main()
