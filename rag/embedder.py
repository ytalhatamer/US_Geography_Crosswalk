"""Qwen3-Embedding through mlx-lm (ARCHITECTURE.md section 9).

The vector is the final hidden state (after the model's last norm) at the end token, which the
tokenizer appends itself (<|endoftext|>); appending another by hand was a real bug in testing.
Questions get Qwen's instruction prefix, passages don't. Vectors are L2-normalized.
"""
from __future__ import annotations

import os

MODEL = os.environ.get("RAG_EMBED_MODEL", "mlx-community/Qwen3-Embedding-0.6B-8bit")
INSTRUCT = ("Given a question about the US Geography Crosswalk project, its data, API or map app, "
            "retrieve the documentation passage that answers it")
MAX_TOKENS = 1024


class Embedder:
    def __init__(self, model: str = MODEL):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")     # use the downloaded files; nothing leaves the machine
        import mlx.core as mx
        from mlx_lm import load
        self.mx = mx
        self.name = model
        self.model, self.tokenizer = load(model)
        self.end = self.tokenizer.convert_tokens_to_ids("<|endoftext|>")

    def count_tokens(self, text: str) -> int:
        return len(self.tokenizer.encode(text))

    def _embed(self, text: str) -> list[float]:
        ids = self.tokenizer.encode(text)
        if len(ids) > MAX_TOKENS:
            ids = ids[:MAX_TOKENS - 1] + [self.end]
        hidden = self.model.model(self.mx.array([ids]))[0, -1]
        vector = hidden / self.mx.linalg.norm(hidden)
        return vector.astype(self.mx.float32).tolist()

    def documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def query(self, question: str) -> list[float]:
        return self._embed(f"Instruct: {INSTRUCT}\nQuery:{question}")
