"""Hybrid search: BM25 (FTS5) + vector similarity, merged with Reciprocal Rank Fusion."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

from .dates import date_range
from .embedder import Embedder
from .store import Store
from .text import ends_in_cjk, fold, spell_out, split_query

RRF_K = 60

# The link boost (off by default). For scale: being first in one ranking is worth 1/60 = 0.0167,
# and one position more or less near the top, about 0.0003.
LINK_TOP_NOTES = 5  # links to and from this many of the best notes count
LINK_BONUS = 0.001  # for each of them that a note is linked with...
LINK_BONUS_MAX = 0.002  # ...up to this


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
    def __init__(self, store: Store, embedder: Embedder | None, link_boost: bool = False):
        self.store = store
        self.link_boost = link_boost
        # None while the model loads: searches are then keyword-only (see Engine.open)
        self.embedder = embedder

    @property
    def semantic(self) -> bool:
        return self.embedder is not None

    def search(
        self,
        query: str,
        limit: int = 8,
        folder: str | None = None,
        tag: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[Hit]:
        """The best chunks for `query`, among the notes that pass every filter.

        `since` and `until` are dates as `core/dates.py` reads them, both inclusive, about the
        note's last edit; ValueError if one can't be read.
        """
        start, end = date_range(since, until)
        # Filter before ranking: a note outranked by many others must still be found once the
        # filter leaves those out
        only: list[int] | None = None
        pool = max(limit * 3, 20)
        if folder or tag or start is not None or end is not None:
            only = self.store.chunk_ids(folder, tag, start, end)
            if not only:
                return []
            pool = max(limit * 5, 40)  # fewer notes, so more chunks of each (see the cap below)
        ranks: dict[int, float] = {}
        query = query.encode("utf-8", "replace").decode()  # a lone surrogate can't be embedded

        # Two rankings, not one: BM25 judges how rare a word is within its table, so scores from
        # the two can't be compared. Japanese first, as it wins the ties.
        for table, expr in (
            ("chunks_cjk", _cjk_query(query)),
            ("chunks_fts", _fts_query(query, self.store.common_terms())),
        ):
            for rank, (cid, _) in enumerate(self.store.fts_search(expr, pool, table, only) if expr else ()):
                ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank)

        if (embedder := self.embedder) is not None:
            emb = embedder.embed([query])[0]
            for rank, (cid, _) in enumerate(self.store.vec_search(emb, pool, only)):
                ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (RRF_K + rank)

        rows = self.store.chunks_by_ids(list(ranks))
        if self.link_boost:
            self._boost_linked(ranks, {cid: r["path"] for cid, r in rows.items()})
        hits: list[Hit] = []
        per_note: dict[str, int] = {}
        for cid in sorted(ranks, key=ranks.get, reverse=True):
            r = rows.get(cid)
            if r is None:
                continue
            # At most 2 chunks per note so results stay varied
            if per_note.get(r["path"], 0) >= 2:
                continue
            per_note[r["path"]] = per_note.get(r["path"], 0) + 1
            hits.append(Hit(r["path"], r["title"], r["heading"], r["text"], ranks[cid], json.loads(r["tags"])))
            if len(hits) >= limit:
                break
        return hits

    def _boost_linked(self, ranks: dict[int, float], paths: dict[int, str]) -> None:
        """Add a small bonus to the candidates whose note is linked, either way, with the best
        ones. It only reorders what the search found: a link alone never adds a result."""
        best = dict.fromkeys(paths[cid] for cid in sorted(ranks, key=ranks.get, reverse=True) if cid in paths)
        graph = self.store.link_graph()
        links = Counter(n for path in list(best)[:LINK_TOP_NOTES] for n in graph.neighbours(path))
        for cid, path in paths.items():
            if path in links:
                ranks[cid] += min(links[path] * LINK_BONUS, LINK_BONUS_MAX)
