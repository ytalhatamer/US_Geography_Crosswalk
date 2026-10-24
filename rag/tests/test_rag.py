"""Splitting keeps headings and sizes; the index ranks the passage that answers first (no model needed)."""
import hashlib
import math
import re

import pytest

from rag.build_index import blocks, corpus, errors_markdown, glossary, sections, split_markdown, write_index
from rag.search import BM25, DocSearch, fuse

DOC = """\
# Guide

Intro text about the project.

## Fields

| Field | Meaning |
|---|---|
| `afact` | Share of the source's weight in the target. |

```mermaid
flowchart LR
  A --> B
```

## Code

```python
# not a heading
x = 1

y = 2
```

### Tiny

ok
"""


def words(text: str) -> int:
    return len(text.split())


class FakeEmbedder:
    """Hashed bag of words: passages sharing words with the question score higher."""
    name = "fake"

    def count_tokens(self, text):
        return words(text)

    def _vec(self, text):
        v = [0.0] * 1024
        for w in re.findall(r"[a-z_]+", text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 1024] += 1
        n = math.sqrt(sum(x * x for x in v)) or 1
        return [x / n for x in v]

    def documents(self, texts):
        return [self._vec(t) for t in texts]

    def query(self, q):
        return self._vec(q)


def test_sections_follow_headings_and_ignore_code_and_mermaid():
    found = sections(DOC)
    assert [p for p, _ in found] == [["Guide"], ["Guide", "Fields"], ["Guide", "Code"], ["Guide", "Code", "Tiny"]]
    fields = dict((tuple(p), b) for p, b in found)[("Guide", "Fields")]
    assert "afact" in fields and "mermaid" not in fields and "A --> B" not in fields
    code = dict((tuple(p), b) for p, b in found)[("Guide", "Code")]
    assert "# not a heading" in code


def test_code_blocks_stay_whole():
    code = dict((tuple(p), b) for p, b in sections(DOC))[("Guide", "Code")]
    assert len(blocks(code)) == 1


def test_passages_carry_their_heading_path():
    passages = split_markdown("guide.md", DOC, words, target=400, min_tokens=5)
    fields = next(p for p in passages if "afact" in p.text)
    assert fields.heading == "guide.md > Guide > Fields"
    assert fields.text.startswith("guide.md > Guide > Fields\n\n")


def test_tiny_sections_merge_into_the_one_before():
    passages = split_markdown("guide.md", DOC, words, target=400, min_tokens=10)
    assert not any(p.heading.endswith("Tiny") for p in passages)
    assert "guide.md > Guide > Code > Tiny" in passages[-1].text


def test_long_sections_split_near_the_target():
    body = "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(20))
    passages = split_markdown("long.md", f"# Long\n\n{body}", words, target=200)
    assert len(passages) > 1
    assert all(p.tokens <= 200 + 20 for p in passages)
    assert all(p.heading == "long.md > Long" for p in passages)


def test_one_huge_table_is_packed_by_lines():
    table = "| a | b |\n|---|---|\n" + "\n".join(f"| row{i} | " + "x " * 20 + "|" for i in range(60))
    passages = split_markdown("t.md", f"# T\n\n{table}", words, target=200)
    assert len(passages) > 1 and all(p.tokens <= 260 for p in passages)


def test_corpus_includes_the_api_guide_and_error_codes():
    names = [name for name, _ in corpus()]
    assert names[:2] == ["README.md", "ARCHITECTURE.md"] and "API guide" in names and "Error codes" in names
    assert "## PAIR_NOT_AVAILABLE (HTTP 404)" in errors_markdown()


def test_index_ranks_the_answering_passage_first(tmp_path):
    embedder = FakeEmbedder()
    md = DOC + "\n## Errors\n\nPAIR_NOT_AVAILABLE means the crosswalk is not loaded.\n"
    passages = split_markdown("guide.md", md, words, min_tokens=3)
    path = tmp_path / "index.duckdb"
    write_index(path, passages, embedder.documents([p.text for p in passages]), "fake")
    search = DocSearch(path, embedder)
    try:
        hits = search.search("what does PAIR_NOT_AVAILABLE mean", k=2)
        assert hits[0].heading == "guide.md > Guide > Errors" and hits[0].score >= hits[1].score
        assert search.size == len(passages) and search.dim == 1024 and search.model == "fake"
    finally:
        search.close()


def test_missing_index_says_how_to_build_it(tmp_path):
    with pytest.raises(FileNotFoundError, match="python -m rag.build_index"):
        DocSearch(tmp_path / "nope.duckdb", FakeEmbedder())


def test_bold_lead_ins_start_their_own_passage():
    md = ("# Run\n\nStart it like this.\n\n**Why recompute afact?** Geocorr rounds afact to 4 decimals, "
          "which loses precision on large areas.\n\n- **CD120 is listed but not drawn:** no boundaries yet, so "
          "the map shows nothing.\n- **Exports** stream as CSV with quoted GEOIDs to keep zeros.\n")
    headings = [p.heading for p in split_markdown("r.md", md, words, min_tokens=1)]
    assert headings == ["r.md > Run", "r.md > Run > Why recompute afact?",
                        "r.md > Run > CD120 is listed but not drawn", "r.md > Run > Exports"]


def test_definition_tables_get_one_passage_per_term():
    body = ("| Field | Meaning |\n|---|---|\n| `afact` | Share of the source in the target. |\n"
            "| `afact_reverse` | Share of the target from the source. |\n| `weight_value` | People in the overlap. |")
    rows = glossary("API guide > Key fields", body, words)
    assert [p.heading for p in rows] == ["API guide > Key fields > afact", "API guide > Key fields > afact_reverse",
                                         "API guide > Key fields > weight_value"]
    assert rows[0].text == ("API guide > Key fields > afact\n\n| Field | Meaning |\n|---|---|\n"
                            "| `afact` | Share of the source in the target. |")
    assert glossary("x", "| a | b |\n|---|---|\n| `one` | 1 |", words) == []   # fewer than 3 terms: not a glossary


def test_bm25_prefers_rare_matching_terms():
    scores = BM25(["afact is the share of the source", "the map shows areas", "the share of areas"]).scores(
        "what is afact")
    assert scores[0] > 0 and scores[1] == 0 and scores[2] == 0


def test_fusion_rewards_agreement_between_rankings():
    fused = fuse([1, 2, 3], [3, 1])
    assert max(fused, key=fused.get) == 1 and fused[3] > fused[2]
