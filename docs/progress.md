# Progress and working memory

> For the owner and for agents. Read it when a session starts and update it when a milestone closes.
> How things work is in `architecture.md`, measurements are in `performance.md`. This file records what changed, what is left and what was learned.

## Status (2026-12-22)

| Milestone | What | Status |
|---|---|---|
| B1 | Exact keyword search for Japanese, including 1-2 kanji words | Done, not merged; the owner has to try it |
| B2 | Refresh title and `created` when a note is renamed without edits | Done, not merged; the owner has to try it |
| B3 | Date filters in the CLI, TUI and MCP server | Done, not merged or independently reviewed; the owner has to try it |
| B4a | Relevance evaluation (`scripts/eval_search.py`) | Done, not merged or independently reviewed; needs about 40 queries labelled by the owner |
| B4b | A ranking boost from `[[links]]` | Not started. Waits for a baseline from B4a |
| — | Cross-encoder reranker | Postponed: ~250 ms per search (estimate) against ~6 ms today |

## Implemented changes

One row per change, added when its milestone closes. "Tests" holds the real result, including failures and anything that could not be run.

| Date | Milestone | Change | Before | After | Tests | What the owner should try | Commit |
|---|---|---|---|---|---|---|---|
| 2026-12-22 | B1 | Exact keyword search for Japanese (`chunks_cjk`, schema 3) | A Japanese word was found by keyword only at the start of a run of text | Words of 1, 2 or more characters match anywhere, alone or mixed with Spanish/English; result excerpts highlight them | 108 passed, 1 skipped (needs the real model); baseline 89 passed, 1 skipped. Not run: real model, real vault, Windows | Open the app (the first start rebuilds the whole index once, ~80 s or more), then search 雨, 漢字, 日本語の勉強 and a mixed query | `e987fdf` |
| 2026-12-22 | B1, after an independent review | Japanese and Latin matches are ranked separately | In mixed queries, Spanish matches could push out every Japanese one ("京都 viaje", "京都 de"); this was a regression of `e987fdf`. A broken character (lone surrogate) in a query raised an error, also before B1 | Both scripts reach the top results, and a note with both comes first. Spanish/English results still identical to before B1 | 122 passed, 1 skipped (needs the real model). 4 new tests, all seen failing on the old code | Search a Japanese word together with a Spanish one | `6a18d0c` |
| 2026-12-22 | B2 | Renames refresh the note's title, headings, keywords and `created` | They stayed as before the rename until the note was edited | Updated within seconds, with nothing re-embedded; if the file was locked, the next rescan finishes it | 118 passed, 1 skipped (needs the real model). Not run: real model, real vault, Windows, iCloud | With the app open, rename a note in Obsidian, wait ~3 s and search for the new title | `cd19342` |
| 2026-12-22 | B3 | Date filters by last edit: `--since`/`--until`, `/date`, and `since`/`until` in the MCP tools | No date filters. Folder and tag filters ran after the best 40 or so chunks were chosen, and could miss matches. `/recent` ignored the tag filter | Every filter chooses the notes before ranking. `/recent` follows the folder, tag and date. Folder names match in any case. Unfiltered results are identical | 188 passed, 1 skipped (needs the real model). Not run: real model, real vault, Windows, iCloud | `/date 7d`, `/date 2026-11` and `/date off` in the app; `vaultsearch search "…" --since 7d`; ask Claude Desktop what you edited this week | `a90afa4`, `7321a7a` |
| 2026-12-22 | B4a | A script that measures relevance and compares two variants of the search | Only speed was measured | recall@10, MRR and nDCG@10 over labelled queries, and which queries got better or worse. The ranking itself didn't change | 200 passed, 1 skipped (needs the real model). Metrics checked against cases worked out by hand. Not run: real model, real labels | Label a few queries in a text file outside the repo (format at the top of the script) and run it | `ec808b5` |

## Decisions

- **2026-12-22, dates:** a note's date is its last edit, whoever made it. Notes written by Claude count like any other, and no folder is excluded.
- **2026-12-22, order:** searches with text keep ranking by relevance; date-only listings show the latest edit first.

## Memory

Found by reading the code at `625e83a`, not by running it:

- Text above a note's first heading uses the title as its heading, so its chunk hash depends on the title. Anything that changes titles must match chunks under the old one, or they get re-embedded.
- `Indexer.rel` resolves symlinks. Take titles from it, not from the original path, or a link and its target look like endless renames.
- `backlinks` compares raw link text, so it misses links that include a folder.
- `scripts/bench_search.py` measures speed and `scripts/eval_search.py` relevance. The second needs about 40 labelled queries, which stay out of the repo. To test a ranking idea, add it to its `VARIANTS` and compare it with `hybrid` before making it the default.
- SQLite's trigram tokenizer cannot match queries under 3 characters, so B1 uses a separate FTS5 table with one character per token.
- BM25 scores from two FTS5 tables can't be added or compared: rarity is measured within each table. Fuse rankings instead.
- The hash embedder only sees words between spaces, so it can't judge hybrid results for Japanese. Check those with the real model.
- Python's `\w` includes `_` but FTS5 treats it as a separator, and FTS5 keeps カ and ガ apart while `text.fold` does not. Watch both when comparing text with indexed terms.
- In containers, benchmark with `OPENBLAS_NUM_THREADS=1`: threaded KNN added up to 8 ms of noise.
- **Pending, the owner's check on Windows:** whether iCloud sync changes the modification time of notes. If it does, date filters show the day of the sync, not of the edit. To check: edit a note on another device, let it sync, and compare the "edited" date in `/recent` with the real one.
