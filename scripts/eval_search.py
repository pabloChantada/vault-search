"""Measure how good the ranking is, and compare two variants of the search.

bench_search.py measures speed; this measures relevance. It needs queries labelled by hand:
a text file with each query on a line of its own and, indented below it, the notes that
should come up (paths inside the vault):

    # comments (a # and a space) and blank lines are skipped
    how was I studying kanji
        Japanese/Review method.md
        Japanese/Kanji.md
    ideas for the reranker
        Projects/vaultsearch.md

The file says a lot about its owner, so it must live outside this repository.

    uv run python scripts/eval_search.py --vault "<path>" --labels "<file>"
    uv run python scripts/eval_search.py --vault "<path>" --labels "<file>" --variants keyword hybrid

The metrics are averages over the queries, from 0 to 1, higher is better:

- recall@10: how many of the relevant notes are among the first 10.
- MRR: 1 / the position of the first relevant note.
- nDCG@10: like recall, but a note counts for more the higher it is.

It works on a copy of the index, brought up to date first; the real one is never touched.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from bench_search import _copy_index

from vaultsearch.core import Config
from vaultsearch.core.embedder import Embedder, make_embedder
from vaultsearch.core.indexer import Indexer
from vaultsearch.core.search import Searcher
from vaultsearch.core.store import Store

K = 10
RESULTS = 30  # chunks asked for, as in the TUI: at least 15 notes, at 2 chunks per note
METRICS = (f"recall@{K}", "MRR", f"nDCG@{K}")
REPO = Path(__file__).resolve().parents[1]

# What can be compared. A ranking experiment adds its entry here before it becomes the default.
VARIANTS: dict[str, Callable[[Store, Embedder], Searcher]] = {
    "hybrid": lambda store, embedder: Searcher(store, embedder),  # what vaultsearch does
    "links": lambda store, embedder: Searcher(store, embedder, link_boost=True),  # VAULTSEARCH_LINK_BOOST=1
    "keyword": lambda store, embedder: Searcher(store, None),
}


# ---------- metrics ----------
def notes_in_order(paths: Iterable[str]) -> list[str]:
    """The notes of a list of chunks, each one at the position of its best chunk."""
    return list(dict.fromkeys(paths))


def score(ranked: list[str], relevant: set[str]) -> dict[str, float]:
    """The metrics of one ranking of notes. Every relevant note is worth the same."""
    ranks = [i for i, path in enumerate(ranked, 1) if path in relevant]
    top = [r for r in ranks if r <= K]
    dcg = sum(1 / math.log2(r + 1) for r in top)
    ideal = sum(1 / math.log2(r + 1) for r in range(1, min(len(relevant), K) + 1))
    return dict(zip(METRICS, (len(top) / len(relevant), 1 / ranks[0] if ranks else 0.0, dcg / ideal)))


# ---------- labels ----------
def read_labels(path: Path) -> list[tuple[str, set[str]]]:
    """[(query, relevant paths)] from a labels file. Raises ValueError if it has a mistake."""
    labels: dict[str, set[str]] = {}
    query = None
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        text = line.strip()
        if not text or text == "#" or text.startswith("# "):
            continue
        if not line[0].isspace():
            query = text
            if query in labels:
                raise ValueError(f'line {n}: "{query}" appears twice')
            labels[query] = set()
        elif query is None:
            raise ValueError(f"line {n}: a note before any query (queries are not indented)")
        else:
            labels[query].add(text.replace("\\", "/"))
    if not labels:
        raise ValueError("there are no queries in the file")
    if empty := [q for q, notes in labels.items() if not notes]:
        raise ValueError(f"queries without any note below them: {', '.join(empty)}")
    return list(labels.items())


# ---------- evaluation ----------
def evaluate(
    cfg: Config, labels: list[tuple[str, set[str]]], variants: list[str], source_db: Path | None = None
) -> dict[str, Any]:
    """Score `variants` (one or two names) on every query, with the index in cfg.db_path, which
    starts as a copy of `source_db` if it exists."""
    if source_db is not None and source_db.exists():
        _copy_index(source_db, cfg.db_path)
    embedder = make_embedder(cfg.embedder, cfg.embed_model, cfg.embed_batch_size, cfg.embed_threads)
    model_id = cfg.embed_model if cfg.embedder == "fastembed" else cfg.embedder
    store = Store(cfg.db_path, embedder.dim, model_id)
    try:
        Indexer(cfg, store, embedder).sync_all()
        known = {r["path"] for r in store.notes()}
        if missing := sorted(set().union(*(notes for _, notes in labels)) - known):
            raise ValueError(f"these notes are not in the vault: {', '.join(missing)}")

        searchers = {name: VARIANTS[name](store, embedder) for name in variants}
        queries = []
        for query, relevant in labels:
            row: dict[str, Any] = {"query": query, "relevant": len(relevant)}
            for name, searcher in searchers.items():
                hits = searcher.search(query, limit=RESULTS)
                row[name] = score(notes_in_order(h.path for h in hits), relevant)
            queries.append(row)
    finally:
        store.db.close()

    res: dict[str, Any] = {
        "embedder": model_id,
        "variants": variants,
        "mean": {v: {m: sum(q[v][m] for q in queries) / len(queries) for m in METRICS} for v in variants},
        "queries": queries,
    }
    if len(variants) == 2:
        a, b = variants
        diffs = [q[b][METRICS[-1]] - q[a][METRICS[-1]] for q in queries]
        res["better"] = sum(d > 1e-9 for d in diffs)
        res["worse"] = sum(d < -1e-9 for d in diffs)
        res["same"] = len(diffs) - res["better"] - res["worse"]
    return res


def _print_report(res: dict[str, Any]) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    con = Console(stderr=True)  # stdout stays free for --json
    variants, queries = res["variants"], res["queries"]
    con.print(f"[bold]{len(queries)} queries[/], embedder {res['embedder']}")
    if res["embedder"] == "hash":
        con.print("[yellow]The hash embedder is a fake one for tests: this says nothing about the real ranking.[/]")

    t = Table()
    t.add_column("mean")
    for v in variants:
        t.add_column(v, justify="right")
    if len(variants) == 2:
        t.add_column("difference", justify="right")
    for m in METRICS:
        values = [res["mean"][v][m] for v in variants]
        diff = [f"{values[1] - values[0]:+.3f}"] if len(variants) == 2 else []
        t.add_row(m, *(f"{x:.3f}" for x in values), *diff)
    con.print(t)
    if len(variants) != 2:
        return

    a, b = variants
    ndcg = METRICS[-1]
    con.print(f"By {ndcg}, {b} is better on {res['better']} queries, worse on {res['worse']}, same on {res['same']}.")
    changed = sorted((q for q in queries if abs(q[b][ndcg] - q[a][ndcg]) > 1e-9), key=lambda q: q[b][ndcg] - q[a][ndcg])
    if changed:
        t = Table(title="Queries that changed, the worst first", title_justify="left")
        t.add_column("query")
        for v in variants:
            t.add_column(f"{ndcg} {v}", justify="right")
        for q in changed:
            t.add_row(escape(q["query"]), f"{q[a][ndcg]:.3f}", f"{q[b][ndcg]:.3f}")
        con.print(t)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vault", help="Vault path (or the VAULT_PATH env var)")
    ap.add_argument("--db", help="Index to copy (default: the vault's index in ~/.vaultsearch)")
    ap.add_argument("--labels", type=Path, required=True, help="The labelled queries, outside this repository")
    ap.add_argument("--variants", nargs="+", choices=list(VARIANTS), default=["hybrid"],
                    help="One to measure, or two to compare (the second against the first)")
    ap.add_argument("--embedder", choices=["fastembed", "hash"], help="Override VAULTSEARCH_EMBEDDER")
    ap.add_argument("--json", action="store_true", help="Also print the raw results as JSON on stdout")
    args = ap.parse_args(argv)
    if len(args.variants) > 2 or len(set(args.variants)) != len(args.variants):
        ap.error("--variants takes one variant, or two different ones")
    if args.labels.resolve().is_relative_to(REPO):
        ap.error("keep the labels file outside the repository: it is private and could end up in a commit")

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    src = Config.from_env(args.vault, db=args.db)
    try:
        labels = read_labels(args.labels)
        with tempfile.TemporaryDirectory(prefix="vaultsearch-eval-") as tmp:
            cfg = replace(src, db_path=Path(tmp) / "eval.db")
            if args.embedder:
                cfg = replace(cfg, embedder=args.embedder)
            res = evaluate(cfg, labels, args.variants, source_db=src.db_path)
    except (OSError, ValueError) as e:
        ap.error(f"{args.labels.name}: {e}")

    _print_report(res)
    if args.json:
        print(json.dumps(res, indent=2))  # ASCII-escaped: a Windows console may be cp1252


if __name__ == "__main__":
    main()
