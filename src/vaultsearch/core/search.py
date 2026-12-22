"""Hybrid search: BM25 (FTS5) + vector similarity, merged with Reciprocal Rank Fusion."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .embedder import Embedder
from .store import Store
from .text import ends_in_cjk, fold, spell_out, split_query

RRF_K = 60


@dataclass
class Hit:
    path: str
    title: str
    heading: str
    text: str
    score: float
    tags: list[str]

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "title": self.title,
            "heading": self.heading,
            "text": self.text,
            "score": round(self.score, 4),
            "tags": self.tags,
        }


def _fts_query(q: str, common: frozenset[str] = frozenset()) -> str:
    """An FTS5 expression for `q`: every word quoted (no syntax errors), as a prefix, ORed.

    Prefixes stand in for stemming ("árbol" finds "árboles"). Common words are dropped:
    their IDF is close to 0, so they barely move the ranking, yet FTS5 has to score every
    row they match ("de" is in 87% of the chunks of a Spanish vault, and made long
    questions take 30-40 ms instead of 1-2 ms). If every word is common, they're all kept.
    Words in Japanese go through `_cjk_query` instead, and count as something else to search for.
    """
    plain, japanese = split_query(q)
    words = list({fold(w): w for w in plain if len(w) > 1}.values())
    rare = [w for w in words if fold(w) not in common]
    if rare or japanese:
        words = rare
    return " OR ".join(f'"{w}"*' for w in words)


def _cjk_query(q: str) -> str:
    """An FTS5 expression for the Japanese words of `q` ("" if none), for `chunks_cjk`.

    That index holds one character per token, so each word is a phrase of its characters.
    """
    return " OR ".join(f'"{spell_out(w)}"' + ("" if ends_in_cjk(w) else "*") for w in split_query(q)[1])


class Searcher:
    def __init__(self, store: Store, embedder: Embedder | None):
        self.store = store
        # None while the model loads: searches are then keyword-only (see Engine.open)
        self.embedder = embedder

    @property
    def semantic(self) -> bool:
        return self.embedder is not None

    def search(self, query: str, limit: int = 8, folder: str | None = None, tag: str | None = None) -> list[Hit]:
        pool = max(limit * 5, 40) if (folder or tag) else max(limit * 3, 20)
        ranks: dict[int, float] = {}
        query = query.encode("utf-8", "replace").decode()  # a lone surrogate can't be embedded

        # Two rankings, not one: BM25 judges how rare a word is within its table, so scores from
        # the two can't be compared. Japanese first, as it wins the ties.
        for table, expr in (
            ("chunks_cjk", _cjk_query(query)),
            ("chunks_fts", _fts_query(query, self.store.common_terms())),
        ):
            for rank, (cid, _) in enumerate(self.store.fts_search(expr, pool, table) if expr else ()):
                ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank)

        if (embedder := self.embedder) is not None:
            emb = embedder.embed([query])[0]
            for rank, (cid, _) in enumerate(self.store.vec_search(emb, pool)):
                ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank)

        rows = self.store.chunks_by_ids(list(ranks))
        hits: list[Hit] = []
        per_note: dict[str, int] = {}
        prefix = folder.strip("/") + "/" if folder else None
        tag = tag.lstrip("#").lower() if tag else None
        for cid in sorted(ranks, key=ranks.get, reverse=True):
            r = rows.get(cid)
            if r is None:
                continue
            tags = json.loads(r["tags"])
            if prefix and not r["path"].startswith(prefix):
                continue
            if tag and tag not in (t.lower() for t in tags):
                continue
            # At most 2 chunks per note so results stay varied
            if per_note.get(r["path"], 0) >= 2:
                continue
            per_note[r["path"]] = per_note.get(r["path"], 0) + 1
            hits.append(Hit(r["path"], r["title"], r["heading"], r["text"], ranks[cid], tags))
            if len(hits) >= limit:
                break
        return hits
