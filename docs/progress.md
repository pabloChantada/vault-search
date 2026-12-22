# Progress and working memory

> For the owner and for agents. Read it when a session starts and update it when a milestone closes.
> How things work is in `architecture.md`, measurements are in `performance.md`. This file records what changed, what is left and what was learned.

## Status (2026-12-22)

| Milestone | What | Status |
|---|---|---|
| B1 | Exact keyword search for Japanese, including 1-2 kanji words | Done, not merged; the owner has to try it |
| B2 | Refresh title and `created` when a note is renamed without edits | Planned |
| B3 | Date filters in the CLI, TUI and MCP server | Planned |
| B4 | Relevance evaluation, then a ranking boost from `[[links]]` | Planned; needs labelled queries |
| — | Cross-encoder reranker | Postponed: ~250 ms per search (estimate) against ~6 ms today |

## Implemented changes

One row per change, added when its milestone closes. "Tests" holds the real result, including failures and anything that could not be run.

| Date | Milestone | Change | Before | After | Tests | What the owner should try | Commit |
|---|---|---|---|---|---|---|---|
| 2026-12-22 | B1 | Exact keyword search for Japanese (`chunks_cjk`, schema 3) | A Japanese word was found by keyword only at the start of a run of text | Words of 1, 2 or more characters match anywhere, alone or mixed with Spanish/English; result excerpts highlight them | 108 passed, 1 skipped (needs the real model); baseline 89 passed, 1 skipped. Not run: real model, real vault, Windows | Open the app (the first start rebuilds the whole index once, ~80 s or more), then search 雨, 漢字, 日本語の勉強 and a mixed query | `e987fdf` |

## Decisions

- **2026-12-22, dates:** a note's date is its last edit, whoever made it. Notes written by Claude count like any other, and no folder is excluded.
- **Proposed, not confirmed:** searches with text keep ranking by relevance; date-only listings show the latest edit first.

## Memory

Found by reading the code at `625e83a`, not by running it:

- Folder and tag filters run after the candidate pool is cut (`core/search.py`), so they can miss matches. B3 should filter before ranking.
- Renaming a note without changing its content leaves its title and `created` stale (`core/indexer.py`).
- `backlinks` compares raw link text, so it misses links that include a folder.
- `scripts/bench_search.py` measures speed only. Nothing measures relevance yet, so B4 starts there. About 40 labelled queries are needed, and they stay out of the repo.
- SQLite's trigram tokenizer cannot match queries under 3 characters, so B1 uses a separate FTS5 table with one character per token.
- Python's `\w` includes `_` but FTS5 treats it as a separator, and FTS5 keeps カ and ガ apart while `text.fold` does not. Watch both when comparing text with indexed terms.
- In containers, benchmark with `OPENBLAS_NUM_THREADS=1`: threaded KNN added up to 8 ms of noise.
- To check on Windows: whether iCloud sync changes the modification time of notes.
