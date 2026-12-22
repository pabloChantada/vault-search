# Progress and working memory

> For the owner and for agents. Read it when a session starts and update it when a milestone closes.
> How things work is in `architecture.md`, measurements are in `performance.md`. This file records what changed, what is left and what was learned.

## Status (2026-12-22)

| Milestone | What | Status |
|---|---|---|
| B1 | Exact keyword search for Japanese, including 1-2 kanji words | Done and reviewed; pending the owner's test on Windows |
| B2 | Refresh title and `created` when a note is renamed without edits | Done and reviewed; pending the owner's test on Windows |
| B3 | Date filters in the CLI, TUI and MCP server | Done and reviewed; pending the owner's test on Windows |
| B4a | Relevance evaluation (`scripts/eval_search.py`) | Done and reviewed; pending the owner's test on Windows and about 40 queries labelled by the owner |
| B4b | A ranking boost from `[[links]]` | Implemented and reviewed, but **off by default**. Whether it helps is unknown until there are labelled queries |
| — | Cross-encoder reranker | Postponed: ~250 ms per search (estimate) against ~6 ms today |

## Implemented changes

One row per change, added when its milestone closes. Test results before the Windows row come from the Linux container. "Tests" holds the real result, including failures and anything that could not be run.

| Date | Milestone | Change | Before | After | Tests | What the owner should try | Commit |
|---|---|---|---|---|---|---|---|
| 2026-12-22 | B1 | Exact keyword search for Japanese (`chunks_cjk`, schema 3) | A Japanese word was found by keyword only at the start of a run of text | Words of 1, 2 or more characters match anywhere, alone or mixed with Spanish/English; result excerpts highlight them | 108 passed, 1 skipped (needs the real model); baseline 89 passed, 1 skipped. Not run: real model, real vault, Windows | Open the app (the first start rebuilds the whole index once, ~80 s or more), then search 雨, 漢字, 日本語の勉強 and a mixed query | `e987fdf` |
| 2026-12-22 | B1, after an independent review | Japanese and Latin matches are ranked separately | In mixed queries, Spanish matches could push out every Japanese one ("京都 viaje", "京都 de"); this was a regression of `e987fdf`. A broken character (lone surrogate) in a query raised an error, also before B1 | Both scripts reach the top results, and a note with both comes first. Spanish/English results still identical to before B1 | 122 passed, 1 skipped (needs the real model). 4 new tests, all seen failing on the old code | Search a Japanese word together with a Spanish one | `6a18d0c` |
| 2026-12-22 | B2 | Renames refresh the note's title, headings, keywords and `created` | They stayed as before the rename until the note was edited | Updated within seconds, with nothing re-embedded; if the file was locked, the next rescan finishes it | 118 passed, 1 skipped (needs the real model). Not run: real model, real vault, Windows, iCloud | With the app open, rename a note in Obsidian, wait ~3 s and search for the new title | `cd19342` |
| 2026-12-22 | B3 | Date filters by last edit: `--since`/`--until`, `/date`, and `since`/`until` in the MCP tools | No date filters. Folder and tag filters ran after the best 40 or so chunks were chosen, and could miss matches. `/recent` ignored the tag filter | Every filter chooses the notes before ranking. `/recent` follows the folder, tag and date. Folder names match in any case. Unfiltered results are identical | 188 passed, 1 skipped (needs the real model). Not run: real model, real vault, Windows, iCloud | `/date 7d`, `/date 2026-11` and `/date off` in the app; `vaultsearch search "…" --since 7d`; ask Claude Desktop what you edited this week | `a90afa4`, `7321a7a` |
| 2026-12-22 | B4a | A script that measures relevance and compares two variants of the search | Only speed was measured | recall@10, MRR and nDCG@10 over labelled queries, and which queries got better or worse. The ranking itself didn't change | 200 passed, 1 skipped (needs the real model). Metrics checked against cases worked out by hand. Not run: real model, real labels | Label a few queries in a text file outside the repo (format at the top of the script) and run it | `ec808b5` |
| 2026-12-22 | B3 and B4a, after an independent review | Five fixes | A range with "today" could close the app after midnight. Clearing the filters left the old listing on screen. `árbol` didn't find the folder `Árbol`. `2026-11-01..` was read as one day. Labels starting with `#` were skipped in silence | Ranges are fixed when typed, listings refresh, folders match in any case, open ranges work, and only `# ` starts a comment | 228 passed, 1 skipped (needs the real model); every fix had a failing test first | `/date 2026-11-01..`, then `ctrl+p` → *Search everything* | `4b390e7`, `283de03` |
| 2026-12-22 | B4b | A link graph, backlinks built on it, and an optional link boost | Backlinks missed links with a folder, and mixed up notes with the same name. A delete inside a rename could not be rolled back | Backlinks understand folders, and count only the note a link resolves to. The boost is off by default, and without it results are identical | Same run as above. Not run: real model, real vault, Windows | The comparison below | `8bc9063`, `6b8550f`, `8231064` |
| 2026-12-22 | Shared index | The app and the MCP server follow each other's edits | Only the one that indexed an edit found it by meaning; the other needed a restart. If both wrote a note at once, a paragraph could go missing from the index until the next edit. Older than B1 | Each search applies what the other changed (~2 ms after an edit) | 238 passed, 1 skipped (needs the real model); also checked with two real processes on Linux. Not run: real model, real vault, Windows | With the app and Claude Desktop both open, edit a note and search for its new text, by meaning, in both | `bc0c514` |
| 2026-12-22 | Final review | Four fixes | An outdated process went on writing to, or searching, an index rebuilt under it. A note renamed at the same time by the other process could keep old text. Links in tables (`[[Kanji\\|k]]`), relative links (`[[../K]]`) and accents encoded another way (NFD) didn't resolve | It stops and asks to be restarted. The chunk stays with the renamed note. Those links resolve, also in indexes already built | 253 passed, 1 skipped (needs the real model); every fix had a failing test first. Not run: real model, real vault, Windows, iCloud | The update steps below; a link inside a table | `dae5cd5`, `5be10f0`, `42f8e1b`, `3e5ae31` |
| 2026-12-22 | Outdated-index message | Three small fixes | After another process rebuilt the index, an open `vaultsearch search` ended in a traceback, `vaultsearch watch` stayed open without watching, and the MCP tools `list_notes` and `read_note` could answer with part of the notes | The first two print the reason and exit with code 1. The MCP tools answer with the same error as `search_vault`. The TUI and the MCP server stay open, as before | 257 passed, 1 skipped (needs the real model); four new tests failed first. Not run: real model, real vault, Windows, iCloud | Nothing special: it only shows if two versions share an index | `da4a14f` |
| 2026-12-22 | Windows | First run on Windows 11 (Python 3.14, watchdog 7.1), on temp folders only. Five fixes | 1 test failed: watchdog 7.1 on Windows hands events over only after the vault has been quiet for 1 s, so a file rewritten more often (Obsidian's `workspace.json`, iCloud syncing) held back every edit. Renaming `Note.md` to `note.md` re-embedded the note and listed it twice until the next rescan. `--folder Japanese\N5` found nothing. One note edited before 1970 broke `vaultsearch status`, `/recent` and `list_notes`. An image no app could open closed the TUI | Edits are indexed while other files keep changing. A case-only rename moves the row, embedding nothing. Backslashes work in folder filters. Old dates are shown. The image gives a notice | On Windows: 262 passed, 1 skipped (needs the real model); the failing test and the new watcher test 20 out of 20 runs in a row; every fix had a failing test first. Checked by hand and fine: an exclusively locked file is skipped and picked up by the next rescan, a 436-character path, a vault path typed in another case, folder case renames, deletes, links with `\`, and `vaultsearch serve` (initialize, tools, exit when stdin closes). `os.startfile` reviewed by reading only. Not run: real model, real vault, iCloud, Claude Desktop | Rename a note changing only its case; with Obsidian open, edit a note and search for it within ~3 s | `7628b4c`, `5d30ec9`, `b72e812`, `691a961`, `d7132e6` |

## Owner's acceptance

- **2026-12-22:** the owner tried this branch on their PC and reports that everything seems to work. Japanese search was not tried; the owner accepts it on the strength of the tests.
- Not reported either way: whether iCloud sync changes modification times.

## Before updating from `main`

1. Quit the app **and Claude Desktop** (also from the tray icon) before installing this branch. Claude Desktop runs its own vaultsearch server: an old one keeps indexing edits without the Japanese index, and the new version then takes those notes for up to date.
2. The first start rebuilds the index (about as long as the first time).
3. If it already happened, or some notes don't show up: quit both, delete the index and start again. It's `<vault>-<hash>.db` in `C:\Users\<you>\.vaultsearch\`, with its `-wal` and `-shm` files; `vaultsearch status` prints the path. The notes are not touched.

Later changes of format are safer: an outdated process now stops writing and asks to be restarted.

## For the owner: does the link boost help?

1. Create a text file **outside the repo**, for example `C:\Users\you\labels.txt`. Write each query on its own line and, indented below it, the notes that should come up:

   ```
   how was I studying kanji
       Japanese/Review method.md
       Japanese/Kanji.md
   recruiter offer
       Journal/2026-11-17.md
   ```

   Paths start at the vault's root. A line that starts with `# ` is a comment.
2. Aim for about 40 queries you'd really type: names, questions, Spanish, English and Japanese. Choose the notes from memory or by browsing, **not by copying what vaultsearch returns**, or today's ranking will look perfect.
3. Run `uv run python scripts/eval_search.py --vault "<vault>" --labels "<file>" --variants hybrid links`.
4. Look at nDCG@10 and at the list of queries that changed. A few queries more or less can be chance: the boost is worth turning on only if it helps clearly more queries than it hurts.
5. To try it in the app, set `VAULTSEARCH_LINK_BOOST=1`.

## Decisions

- **2026-12-22, dates:** a note's date is its last edit, whoever made it. Notes written by Claude count like any other, and no folder is excluded.
- **2026-12-22, order:** searches with text keep ranking by relevance; date-only listings show the latest edit first.

## Memory

Found by reading the code at `625e83a`, not by running it:

- Text above a note's first heading uses the title as its heading, so its chunk hash depends on the title. Anything that changes titles must match chunks under the old one, or they get re-embedded.
- `Indexer.rel` resolves symlinks. Take titles from it, not from the original path, or a link and its target look like endless renames.
- The app and the MCP server share one index. Anything a process keeps in memory must be checked with `Store._data_version`, and anything read before a write may be gone by the time it's written (`Store.write_notes`).
- The map (`viz/map3d.py`) still resolves links by name alone, ignoring folders. It could use `Store.link_graph`.
- `scripts/bench_search.py` measures speed and `scripts/eval_search.py` relevance. The second needs about 40 labelled queries, which stay out of the repo. To test a ranking idea, add it to its `VARIANTS` and compare it with `hybrid` before making it the default.
- SQLite's trigram tokenizer cannot match queries under 3 characters, so B1 uses a separate FTS5 table with one character per token.
- BM25 scores from two FTS5 tables can't be added or compared: rarity is measured within each table. Fuse rankings instead.
- The hash embedder only sees words between spaces, so it can't judge hybrid results for Japanese. Check those with the real model.
- Python's `\w` includes `_` but FTS5 treats it as a separator, and FTS5 keeps カ and ガ apart while `text.fold` does not. Watch both when comparing text with indexed terms.
- On Windows, watchdog 7.1 returns events only after the folder has been quiet for the observer's timeout, so `VaultWatcher` sets it to 0.2 s. Windows also can't turn times before 1970 into dates: use `dates.local_time`, not `datetime.fromtimestamp`.
- In containers, benchmark with `OPENBLAS_NUM_THREADS=1`: threaded KNN added up to 8 ms of noise.
- **Pending, the owner's check on Windows:** whether iCloud sync changes the modification time of notes. If it does, date filters show the day of the sync, not of the edit. To check: edit a note on another device, let it sync, and compare the "edited" date in `/recent` with the real one.
