"""Search the document index: the passages that best answer a question, with headings and scores.

    .venv-llm/bin/python -m rag.search "What does afact mean?"

Hybrid ranking: passages are ranked once by embedding similarity and once by keywords (BM25),
and the two rankings are merged with reciprocal rank fusion. Vectors alone let broad overview
passages outrank the one that defines an exact term ("afact", "CD120", "PAIR_NOT_AVAILABLE");
keywords alone miss paraphrases. Fusion has no weights to tune. `score` stays the cosine
similarity, which the chat's relevance floor uses.
"""
from __future__ import annotations

import math
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import duckdb

from rag.build_index import INDEX

RRF_K = 60                # the usual constant for reciprocal rank fusion
WORD = re.compile(r"[a-z0-9_]+")
STOP = frozenset("a an and are as at be by can do does for from how i in is it its me my of on or the "
                 "this to what when where which who why with you your".split())


@dataclass(frozen=True)
class Hit:
    source: str
    heading: str
    text: str
    score: float          # cosine similarity, -1..1
    rank_score: float = 0.0   # fused rank score (higher is better)


def words(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower()) if w not in STOP]


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.2, b: float = 0.75):
        self.tf = [Counter(words(d)) for d in docs]
        self.len = [sum(tf.values()) for tf in self.tf]
        self.avg = sum(self.len) / max(1, len(self.len))
        df = Counter(w for tf in self.tf for w in tf)
        n = len(docs)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: str) -> list[float]:
        terms = [w for w in set(words(query)) if w in self.idf]
        out = []
        for tf, length in zip(self.tf, self.len):
            norm = self.k1 * (1 - self.b + self.b * length / self.avg)
            out.append(sum(self.idf[w] * tf[w] * (self.k1 + 1) / (tf[w] + norm) for w in terms if tf[w]))
        return out


def fuse(*rankings: list[int]) -> dict[int, float]:
    """Reciprocal rank fusion: each ranking (best first) adds 1 / (RRF_K + position)."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for position, doc in enumerate(ranking, start=1):
            fused[doc] = fused.get(doc, 0.0) + 1 / (RRF_K + position)
    return fused


class DocSearch:
    def __init__(self, path: Path = INDEX, embedder=None):
        if not Path(path).exists():
            raise FileNotFoundError(f"No document index at {path}; build it with: python -m rag.build_index")
        self.con = duckdb.connect(str(path), read_only=True)
        meta = dict(self.con.execute("SELECT key, value FROM meta").fetchall())
        self.dim, self.model, self.size = int(meta["dim"]), meta["model"], int(meta["passages"])
        self.passages = self.con.execute("SELECT id, source, heading, text FROM passages ORDER BY id").fetchall()
        self.bm25 = BM25([text for _, _, _, text in self.passages])
        if embedder is None:
            from rag.embedder import Embedder
            embedder = Embedder(self.model)
        self.embedder = embedder

    def search(self, question: str, k: int = 3) -> list[Hit]:
        vector = self.embedder.query(question)
        cosine = dict(self.con.cursor().execute(
            f"SELECT id, array_cosine_similarity(embedding, ?::FLOAT[{self.dim}]) FROM passages", [vector]).fetchall())
        by_vector = sorted(cosine, key=lambda i: (-cosine[i], i))
        keyword = self.bm25.scores(question)
        by_keyword = [i for i in sorted(range(len(keyword)), key=lambda i: (-keyword[i], i)) if keyword[i] > 0]
        fused = fuse(by_vector, by_keyword)
        best = sorted(fused, key=lambda i: (-fused[i], i))[:k]
        return [Hit(*self.passages[i][1:], score=float(cosine[i]), rank_score=fused[i]) for i in best]

    def close(self) -> None:
        self.con.close()


def main() -> None:
    question = " ".join(sys.argv[1:]) or "What does afact mean?"
    for hit in DocSearch().search(question):
        print(f"{hit.score:.3f}  {hit.heading}\n       {hit.text.splitlines()[-1][:110]}")


if __name__ == "__main__":
    main()
