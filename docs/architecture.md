# Architecture

How vaultsearch indexes a vault and answers a query, and why it's built this way. For measurements, see [performance.md](performance.md).

## Overview

Three front ends share one engine:

- the Textual TUI (`vaultsearch`)
- the Rich CLI commands
- the MCP server (`vaultsearch serve`)

The engine (`src/vaultsearch/core/`) has no UI code.

```mermaid
flowchart LR
    subgraph Indexing
        A[Note saved] --> B[watchdog<br/>2 s debounce]
        R[Rescan every 10 min] --> C
        B --> C[Split by heading<br/>and paragraph]
        C --> D{Chunk hash<br/>changed?}
        D -- no --> E[Keep its vector]
        D -- yes --> F[Embed<br/>ONNX, CPU]
    end
    E --> S[(SQLite file<br/>notes, chunks,<br/>FTS5, sqlite-vec)]
    F --> S
    subgraph Search
        Q[Query] --> K[BM25<br/>FTS5]
        Q --> V[KNN<br/>in-memory matrix]
        K --> RRF[Reciprocal<br/>Rank Fusion]
        V --> RRF
        RRF --> H[Top results,<br/>max 2 per note]
    end
    S --> K
    S --> V
```

## Indexing

- **Chunks.** Notes are split by heading and paragraph, up to ~1,200 characters per chunk. Each chunk keeps the heading it sits under.
- **Incremental.** Every chunk is hashed, so editing one paragraph re-embeds only that paragraph. Renaming or moving a note re-embeds nothing: its chunks follow it through `ON UPDATE CASCADE`. The note is parsed again to refresh its title, headings, keywords and creation date, and its chunks are matched under the old title, because text above the first heading is hashed with the title. The kept embeddings were computed with the old title until that text is edited.
- **Batched full builds.** `sync_all` works in two steps:
  - `_prepare` parses and diffs each note.
  - `_flush` gathers new chunks across many notes, sorts them by length and embeds them in one call. Each ONNX batch is padded to its longest text, so sorting keeps the padding low. It then writes them with `Store.write_notes`, one transaction per batch.
- **Watching.** watchdog events are debounced for 2 s. Its observer runs with a 0.2 s timeout: on Windows, watchdog 7.1 hands events over only after the folder has been quiet that long, and with its default of 1 s, Obsidian rewriting `workspace.json` held them back for as long as it kept writing. Cloud-synced folders (iCloud, OneDrive) don't always fire events, so the watcher also does a full rescan every 10 minutes. The rescan only compares modification times, sizes and titles, so it costs almost nothing.
- **Storage.** A single SQLite file holds the notes, the chunks, an FTS5 keyword index (`unicode61`, diacritics removed), a second one for Japanese (see [Search](#search)) and the sqlite-vec vectors (cosine). It lives outside the vault, in `~/.vaultsearch/`. A database inside an iCloud or OneDrive folder would get synced mid-write and eventually corrupted.
- **Several processes, one index.** The TUI and the MCP server can be open at once. Both watch the vault, but whichever indexes an edit first leaves the other nothing to do.
  - What a process holds in memory (the vectors, the link graph) is checked on each use against SQLite's `data_version`, which changes only when *another* connection commits. If it did, the ids in memory are compared with those stored, and only the chunks that differ are applied. That is enough because ids are never reused and a chunk's vector never changes.
  - Writes take SQLite's lock when they start and wait up to 5 s for another writer. Notes are parsed before that, so the other process may have deleted a chunk that this one meant to keep: the note is then indexed again.
- **Schema changes.** Changing the embedding model or bumping `SCHEMA_VERSION` rebuilds the index from scratch. A process that still has the old one open notices, because each write first compares the `meta` table with what it was at opening: it stops writing and asks to be restarted. A search does the same when the index has changed, as its vectors would no longer be the right ones. Versions before this check (up to schema 2) don't, so everything must be closed before updating from them.

## Search

A query runs two searches and merges their rankings.

**BM25 keyword search** (`Store.fts_search`):

- Every word becomes a quoted prefix match, ORed with the others. The prefix stands in for stemming: "árbol" finds "árboles".
- Words found in more than 20% of the chunks are left out ("de", "the"...). Their IDF is close to 0, so they barely move the ranking, but FTS5 would still have to score every row they match. The list comes from the index itself, through a `fts5vocab` TEMP table, so it works in any language without a stopword list.

**Japanese keywords** (`chunks_cjk`, a second FTS5 table):

- `unicode61` splits on spaces and punctuation, so it indexes a whole run of Japanese as one term. `chunks_cjk` holds only the words that contain Japanese, with one character per token, and each word of the query is a phrase of its characters: "漢字" becomes `"漢 字"`. One kanji or ten, a word matches only where its characters appear together, in order. A marker between words stops a phrase from matching across punctuation ("東京。都市" doesn't contain "京都").
- A query like "日本語の勉強" also searches for the kanji and katakana words inside it ("日本語", "勉強"), as few notes have the exact run. Single kanji inside a longer word are left out: the 食 of "食べる" would find "食事".
- Both sides are normalised (NFKC), so half-width katakana and decomposed kana match. カ and ガ stay different letters.
- The two tables give two rankings, fused with the semantic one. Their BM25 scores can't be added: each table judges how rare a word is among its own rows, so 京都 is common among a few Japanese notes even if the vault is mostly in Spanish, and would score close to 0. A chunk that matches in both scripts gets both contributions.
- Common words are always dropped from a query that has Japanese: next to 京都, "de" isn't worth a search.
- **Why not a trigram index:** it can't match queries under 3 characters, and many Japanese words have 1 or 2. **Why a separate table:** spelling out Japanese inside `chunks_fts` would change the length of every mixed chunk, and with it the scores of Spanish and English searches, and would remove Japanese from the suggestions' vocabulary.

**KNN over the embeddings** (`core/vectors.py`):

- Every embedding is held in one normalised float32 matrix, and a search is a single matrix-vector product. It's exact, and gives the same results as sqlite-vec, which stays the store of record.
- The matrix is loaded once when the engine opens. Every `Store` write then updates it in place: adds are O(1), and a removal moves the last row into the gap. If a transaction rolls back, the matrix is dropped and reloaded on the next search.
- An approximate index (IVF, HNSW) would only pay off at around 100k chunks.

**Filters.** Folder, tag and date filters pick the allowed chunks first (`Store.chunk_ids`), and both keyword tables and the KNN rank only among those. Filtering the ranked results instead would lose any match outranked by enough notes outside the filter. Without filters, none of this runs.

- A note's date is its last edit (the file's modification time), whoever made it; `created` is only used by the map. `core/dates.py` turns what the user writes into whole days in local time, both ends included.
- Searches with text keep the order of relevance. Listings (`/recent`, `list_notes`) show the last edited first.
- Folder names match whatever their case, accents included, in searches and in listings.
- In `/date`, a single date moves on with the days ("7d" is always the last 7), but a range is fixed when typed. Otherwise "today 2026-12-22" would end before it starts once the day changes.

**Fusion.** Reciprocal Rank Fusion (k = 60) merges the two rankings without any score tuning. At most 2 chunks per note are kept, so results stay varied.

Embeddings find notes by meaning ("how was I studying" finds "review routine") but are bad at names and exact terms. BM25 is the opposite, which is why both are used.

**Link boost** (`VAULTSEARCH_LINK_BOOST=1`, off by default). After the fusion, a candidate gets 0.001 for each of the 5 best notes it is linked with, in either direction, up to 0.002. For scale, being first in one ranking is worth 0.0167. It only reorders candidates: a link alone never adds a result. It stays off until it proves useful on labelled queries.

**The link graph** (`core/links.py`) resolves every `[[link]]` to an indexed note: any case or accent encoding, the end of a path, or a path relative to the note (`../`). When names repeat, the shortest path wins; Obsidian doesn't document what it does then, so it may choose another. It serves the boost and the backlinks of `read_note`. It's built the first time it's needed, so startup doesn't pay for it, and dropped on every write, because a new note can change where the links of others go.

**Measuring relevance.** `scripts/eval_search.py` scores the ranking on queries labelled by hand (recall@10, MRR, nDCG@10) and compares two variants. Changes to the ranking should be judged with it, on the real model and vault.

## Embeddings

- **Model.** `paraphrase-multilingual-MiniLM-L12-v2`: 384 dimensions, English, Spanish, Japanese and dozens more, runs on CPU with ONNX, needs no API key.
- **Loading.** fastembed downloads the model once, about 220 MB. After that, `OnnxEmbedder` runs it from fastembed's cache with onnxruntime and tokenizers, set up exactly as fastembed sets them up: truncation, padding, special tokens and mean pooling. The vectors are identical, and the model loads in half the time, because importing fastembed alone takes ~1.7 s. If the snapshot is missing or can't be loaded, fastembed is used instead.

## Startup

Startup is part of the speed budget:

- **The TUI draws first.** `core/engine.py` imports the heavy modules (sqlite-vec, numpy, onnxruntime, watchdog) inside `Engine.open`, which runs in a background thread.
- **The index opens before the model.** `Engine.open` opens an existing index before loading the model and sets `keywords_ready`, so keyword searches work right away. Once the model is loaded it sets `ready`, and the TUI re-runs the current query as a hybrid search.
- **The CLI and the MCP server** wait for `ready`.

## The TUI

- **Note reader.** It doesn't use Textual's Markdown widget, which took 250 ms to 4 s per note. `tui/reader.py` renders the note with Rich to lines in a thread, records where each heading starts, and caches the result. The app prefetches the ±5 results around the selection.
- **Links.** Links become click actions, and are also reachable with `f` hints; `backspace` goes back. `core/links.py` resolves them by Obsidian's usual rules (see [the link graph](#search)).
- **Images.** Images are clickable captions, because terminal cells are too coarse for thumbnails. `tui/images.py` shows an image at full resolution in a modal screen through `textual-image`: Sixel on Windows Terminal, the Kitty protocol in Ghostty. Without either protocol, the image opens in the system viewer.
- **Search as you type.** A search waits 80 ms after the last keystroke. Searches run in a worker thread, and stale results are dropped.
- **Word suggestions.** As you type, `Store.suggest_words` looks up the last word's prefix in the FTS5 vocabulary (the same `fts5vocab` TEMP table that finds the common terms) and ranks the matches by how many chunks contain them. It takes ~1 ms.
  - The vocabulary is folded (lowercase, no accents), so each suggestion is shown the way it's most often written in a sample of 60 chunks: "arb" offers "árbol". That costs 5–25 ms the first time and is cached after.
  - Common words, numbers and runs of Japanese text are left out.
  - The lookup runs in a thread and gives up if the indexer holds the lock, so typing never waits.
  - The marked suggestion is the input's ghost text (`→` accepts it). `SearchInput` cycles the mark with `tab` / `shift+tab` (with nothing suggested, `tab` moves the focus as usual), and every word in the line is clickable.

## The vault map

`vaultsearch map` writes a single HTML page (three.js) that draws the vault as a mountain-and-water landscape (山水).

- **Placement.** Each note is the mean of its chunk embeddings, projected with UMAP (cosine), or with PCA when `umap-learn` isn't installed. Related notes form mountains: the more notes a subject has, the higher it stands, and its peaks are the most-linked notes.
- **Layout cache.** Positions are cached in `{db}-layout.json`, keyed by `Store.embedding_fingerprint()`, and the TUI warms that cache in the background. A refit is seeded with the old layout and Procrustes-aligned to it, so notes keep their place.
- **Window.** The map opens in a pywebview (WebView2) window when the `window` extra is installed. Otherwise it opens in a Chromium app-mode window (Edge on Windows), and as a last resort in the browser.
- **Dates.** When a note was written comes from, in order: its frontmatter (`created`, `date`...), a `YYYY-MM-DD` in its title (daily notes), or the file's creation time.
