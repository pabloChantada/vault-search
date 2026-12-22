"""Single-file SQLite store: metadata + FTS5 (keywords) + sqlite-vec (vectors)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import threading
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import sqlite_vec

from .errors import IndexReplacedError
from .links import LinkGraph
from .text import WORD_RE, cjk_index_text, fold
from .vectors import VectorIndex

SCHEMA_VERSION = "3"  # 2: files.created; 3: chunks_cjk

# A term in more than this share of the chunks counts as common (see Store.common_terms)
COMMON_TERM_SHARE = 0.2
# Below this many chunks every search is fast anyway, and shares are too noisy to judge by
COMMON_TERM_MIN_CHUNKS = 200
# When another process has added more than this share of the chunks, reading every vector again
# is faster than fetching the new ones one by one
RELOAD_SHARE = 0.25
# Longer "words" are mostly runs of Japanese text (no spaces to split on): no use as suggestions
SUGGEST_MAX_CHARS = 24


def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _note_filter(
    folder: str | None, tag: str | None, since: float | None, until: float | None
) -> tuple[str, list[str | float]]:
    """A WHERE clause over `files f`, with its parameters, for the filters that are set.

    `folder` includes its subfolders, and matches in any case. `since` and `until` bound the last edit: [since, until).
    """
    where: list[str] = []
    params: list[str | float] = []
    # Stored paths use "/"; on Windows folders are often written or pasted with "\", which
    # Obsidian doesn't allow in names
    if folder and (folder := folder.replace("\\", "/").strip("/")):
        # Not LIKE: it only ignores case in ASCII, and gives % and _ a meaning
        where.append("instr(py_lower(f.path), ?) = 1")
        params.append(folder.lower() + "/")
    if tag and (tag := tag.lstrip("#")):
        where.append("EXISTS (SELECT 1 FROM json_each(f.tags) WHERE py_lower(value) = ?)")
        params.append(tag.lower())
    if since is not None:
        where.append("f.mtime >= ?")
        params.append(since)
    if until is not None:
        where.append("f.mtime < ?")
        params.append(until)
    return " AND ".join(where) or "1", params


@dataclass
class NoteRecord:
    """Everything needed to (re)write one note's rows."""

    path: str
    mtime: float
    size: int
    file_hash: str
    title: str
    tags: list[str]
    links: list[str]
    keep: dict[int, tuple[int, str, str, str]]  # chunk_id -> (ordinal, heading, text, hash) of chunks we keep
    new: list[tuple[int, str, str, str, list[float]]]  # (ordinal, heading, text, hash, embedding)
    created: float = 0.0  # when the note was written (frontmatter, daily-note title or file birth time)


class Store:
    def __init__(self, db_path: Path, dim: int, model_id: str):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)
        # SQLite's lower() only knows ASCII, and tags and folders may have accents
        self.db.create_function("py_lower", 1, str.lower, deterministic=True)
        self.db.execute("PRAGMA journal_mode=WAL")
        # With WAL, NORMAL only skips the fsync on each commit: a power cut can lose the last
        # transactions but never corrupts the file, and the index can always be rebuilt.
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        # The watcher and the MCP server / TUI read and write from different threads
        self.lock = threading.RLock()
        self.dim = dim
        # In-memory copy of vec_chunks for fast KNN, loaded on the first search and kept
        # in step with every write after that (see vectors.py)
        self._vectors: VectorIndex | None = None
        self._vectors_version = 0  # the data version they were last checked against
        self._common: tuple[int, frozenset[str]] | None = None  # (chunk count, terms)
        self._in_write = False  # inside _writing (guarded by the lock)
        self._links: tuple[int, LinkGraph] | None = None  # (data version, graph), see link_graph
        self._surface: dict[str, str] = {}  # indexed term -> the word as written ("arbol" -> "árbol")
        self._init_schema(model_id)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """A write transaction. Writes update the in-memory vectors as they go, so if the
        transaction rolls back, drop that copy and let the next search reload it. The link graph
        is dropped either way: one note can change where the links of others go.

        Nested calls (`rename_file` calls `delete_file`) join the outer transaction: leaving
        an inner `with self.db` would commit it halfway.

        IMMEDIATE takes SQLite's write lock at the start, so what a write reads can't be changed
        by another process before it commits. If another one is writing, this waits (up to 5 s).
        If another one has rebuilt the index for its own version or model, this raises
        IndexReplacedError: writing on would leave notes half indexed for it.
        """
        with self.lock:
            if self._in_write:
                try:
                    yield
                finally:
                    self._links = None
                return
            self.db.execute("BEGIN IMMEDIATE")
            self._in_write = True
            try:
                with self.db:
                    self.check_not_replaced()
                    yield
            except BaseException:
                self._vectors = None
                raise
            finally:
                self._in_write = False
                self._links = None

    def _read_meta(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self.db.execute("SELECT key, value FROM meta")}

    def check_not_replaced(self) -> None:
        """IndexReplacedError if another process has rebuilt the index since this one opened it."""
        with self.lock:
            if self._read_meta() != self._meta:
                raise IndexReplacedError

    @staticmethod
    def existing_dim(db_path: Path, model_id: str) -> int | None:
        """The vector size of the index at `db_path`, if there is one this version and this
        model can use as it is (opening it then rebuilds nothing). Reads without writing."""
        if not db_path.is_file():
            return None
        try:
            db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
            try:
                meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
            finally:
                db.close()
        except sqlite3.Error:
            return None
        if meta.get("schema") != SCHEMA_VERSION or meta.get("model") != model_id:
            return None
        dim = meta.get("dim", "")
        return int(dim) if dim.isdigit() else None

    # ---------- schema ----------
    def _init_schema(self, model_id: str) -> None:
        with self.lock, self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            meta = self._read_meta()
            wanted = {"schema": SCHEMA_VERSION, "model": model_id, "dim": str(self.dim)}
            if meta and any(meta.get(k) != v for k, v in wanted.items()):
                # Embedding model or schema changed: rebuild from scratch
                for t in ("vec_chunks", "chunks_cjk", "chunks_fts", "chunks", "files"):
                    self.db.execute(f"DROP TABLE IF EXISTS {t}")
                self.db.execute("DELETE FROM meta")
            self.db.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS files(
                    path TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL,
                    hash TEXT NOT NULL,
                    title TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    links TEXT NOT NULL DEFAULT '[]',
                    created REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS chunks(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE ON UPDATE CASCADE,
                    ordinal INTEGER NOT NULL,
                    heading TEXT NOT NULL,
                    text TEXT NOT NULL,
                    hash TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    title, heading, text, tokenize='unicode61 remove_diacritics 2'
                );
                -- Only the words with Japanese, one character per token (see text.cjk_index_text).
                -- Apart from chunks_fts so that they don't affect its scores or its vocabulary.
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_cjk USING fts5(
                    title, heading, text, tokenize='unicode61 remove_diacritics 2'
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(
                    embedding float[{self.dim}] distance_metric=cosine
                );
                """
            )
            self.db.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", list(wanted.items())
            )
            # Tells this build of the index from a later one, even with the same settings
            self.db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('build', ?)", (uuid.uuid4().hex,))
            self._meta = self._read_meta()  # see check_not_replaced

    # ---------- files ----------
    def file_state(self) -> dict[str, tuple[float, int, str]]:
        """(mtime, size, title) of every note, by path."""
        with self.lock:
            rows = self.db.execute("SELECT path, mtime, size, title FROM files")
            return {r["path"]: (r["mtime"], r["size"], r["title"]) for r in rows}

    def hash_and_title(self, path: str) -> tuple[str, str] | None:
        with self.lock:
            r = self.db.execute("SELECT hash, title FROM files WHERE path=?", (path,)).fetchone()
            return (r["hash"], r["title"]) if r else None

    def touch_file(self, path: str, mtime: float, size: int) -> None:
        with self._writing():
            self.db.execute("UPDATE files SET mtime=?, size=? WHERE path=?", (mtime, size, path))

    def existing_chunks(self, path: str) -> dict[str, int]:
        with self.lock:
            return {r["hash"]: r["id"] for r in self.db.execute("SELECT id, hash FROM chunks WHERE path=?", (path,))}

    def write_notes(self, records: list[NoteRecord]) -> list[str]:
        """Write several notes in a single transaction (one commit instead of one per note).

        Returns the notes to index again: another process deleted some of the chunks they were
        going to keep, or moved them to a renamed note, after the record was made. They are stored as out of date.
        """
        with self._writing():
            return [rec.path for rec in records if not self._write_note(rec)]

    def _write_note(self, rec: NoteRecord) -> bool:
        """False if some of the chunks to keep are gone (see `write_notes`)."""
        path, title, keep = rec.path, rec.title, rec.keep
        self.db.execute(
            """INSERT INTO files(path, mtime, size, hash, title, tags, links, created) VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, hash=excluded.hash,
               title=excluded.title, tags=excluded.tags, links=excluded.links, created=excluded.created""",
            (path, rec.mtime, rec.size, rec.file_hash, title, json.dumps(rec.tags), json.dumps(rec.links), rec.created),
        )
        old_ids = [r["id"] for r in self.db.execute("SELECT id FROM chunks WHERE path=?", (path,))]
        for cid in old_ids:
            if cid not in keep:
                self._delete_chunk(cid)
        # The note may have been renamed: that changes the title in FTS, and the heading (and so
        # the hash) of the text above the first heading
        complete = True
        for cid, (ordinal, heading, text, chash) in keep.items():
            updated = self.db.execute(
                "UPDATE chunks SET ordinal=?, heading=?, text=?, hash=? WHERE id=? AND path=?",
                (ordinal, heading, text, chash, cid, path),
            )
            if not updated.rowcount:
                complete = False
                continue
            self._delete_keywords(cid)
            self._add_keywords(cid, title, heading, text)
        for ordinal, heading, text, chash, emb in rec.new:
            cur = self.db.execute(
                "INSERT INTO chunks(path, ordinal, heading, text, hash) VALUES (?,?,?,?,?)",
                (path, ordinal, heading, text, chash),
            )
            cid = cur.lastrowid
            self._add_keywords(cid, title, heading, text)
            self.db.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (cid, _pack(emb)))
            if self._vectors is not None:
                self._vectors.add(cid, emb)
        if not complete:
            self.db.execute("UPDATE files SET mtime=0, hash='' WHERE path=?", (path,))
        return complete

    def _add_keywords(self, cid: int, title: str, heading: str, text: str) -> None:
        self.db.execute(
            "INSERT INTO chunks_fts(rowid, title, heading, text) VALUES (?,?,?,?)", (cid, title, heading, text)
        )
        cjk = [cjk_index_text(s) for s in (title, heading, text)]
        if any(cjk):
            self.db.execute("INSERT INTO chunks_cjk(rowid, title, heading, text) VALUES (?,?,?,?)", (cid, *cjk))

    def _delete_keywords(self, cid: int) -> None:
        self.db.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
        self.db.execute("DELETE FROM chunks_cjk WHERE rowid=?", (cid,))

    def _delete_chunk(self, cid: int) -> None:
        self.db.execute("DELETE FROM chunks WHERE id=?", (cid,))
        self._delete_keywords(cid)
        self.db.execute("DELETE FROM vec_chunks WHERE rowid=?", (cid,))
        if self._vectors is not None:
            self._vectors.remove(cid)

    def delete_file(self, path: str) -> None:
        with self._writing():
            for r in self.db.execute("SELECT id FROM chunks WHERE path=?", (path,)).fetchall():
                self._delete_chunk(r["id"])
            self.db.execute("DELETE FROM files WHERE path=?", (path,))

    def rename_file(self, old: str, new: str) -> bool:
        """Move a note without re-embedding anything. Returns False if it was not indexed.

        Only the path changes here: indexing the note at its new path refreshes its title.
        """
        with self._writing():
            if not self.db.execute("SELECT 1 FROM files WHERE path=?", (old,)).fetchone():
                return False
            if self.db.execute("SELECT 1 FROM files WHERE path=?", (new,)).fetchone():
                self.delete_file(new)
            # ON UPDATE CASCADE moves the chunks too
            self.db.execute("UPDATE files SET path=? WHERE path=?", (new, old))
            return True

    # ---------- search ----------
    def chunk_ids(
        self, folder: str | None = None, tag: str | None = None, since: float | None = None, until: float | None = None
    ) -> list[int]:
        """The chunks of the notes that pass every filter (see `_note_filter`)."""
        where, params = _note_filter(folder, tag, since, until)
        with self.lock:
            # As one JSON array: reading thousands of rows one by one takes several times longer
            row = self.db.execute(
                f"SELECT json_group_array(id) FROM chunks WHERE path IN (SELECT f.path FROM files f WHERE {where})",
                params,
            ).fetchone()
            return json.loads(row[0])

    def fts_search(
        self, match_expr: str, k: int, table: str = "chunks_fts", only: list[int] | None = None
    ) -> list[tuple[int, float]]:
        """The k best chunks of `table` (chunks_fts or chunks_cjk) as (chunk id, BM25 score),
        best (lowest) first. `only` limits the search to those chunk ids."""
        # The + keeps SQLite from running the MATCH once per id
        among = "" if only is None else "AND +rowid IN (SELECT value FROM json_each(?)) "
        ids = [] if only is None else [json.dumps(only)]
        with self.lock:
            try:
                rows = self.db.execute(
                    # bm25 weights: title 3, heading 2, body 1
                    f"SELECT rowid, bm25({table}, 3.0, 2.0, 1.0) AS s FROM {table} "
                    f"WHERE {table} MATCH ? {among}ORDER BY s LIMIT ?",
                    (match_expr, *ids, k),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
            return [(r["rowid"], r["s"]) for r in rows]

    def vec_search(self, emb: list[float], k: int, only: list[int] | None = None) -> list[tuple[int, float]]:
        """The k chunks nearest to `emb` as (chunk id, cosine distance), nearest first.
        `only` limits the search to those chunk ids."""
        with self.lock:
            return self._current_vectors().search(emb, k, only)

    def _data_version(self) -> int:
        """Changes when another connection (the TUI's, the MCP server's) commits to the index, and
        never because of this one. Reading it takes a few microseconds."""
        return self.db.execute("PRAGMA data_version").fetchone()[0]

    def _current_vectors(self) -> VectorIndex:
        """The in-memory vectors, loaded if needed and in step with what others have written.
        IndexReplacedError if another process has rebuilt the index: its chunk ids start again."""
        version = self._data_version()  # before reading: a later commit then shows as another version
        if self._vectors is None or version != self._vectors_version:
            self.check_not_replaced()
        if self._vectors is None:
            self._vectors = self._load_vectors()
        elif version != self._vectors_version:
            self._refresh_vectors()
        self._vectors_version = version
        return self._vectors

    def _refresh_vectors(self) -> None:
        """Apply the chunks that another process added and removed. Comparing ids is enough: they
        are never reused (AUTOINCREMENT), and a chunk's embedding never changes."""
        stored = set(json.loads(self.db.execute("SELECT json_group_array(id) FROM chunks").fetchone()[0]))
        known = self._vectors.ids()
        added = stored - known
        if len(added) > RELOAD_SHARE * len(stored):
            self._vectors = self._load_vectors()
            return
        for cid in known - stored:
            self._vectors.remove(cid)
        for cid in added:
            row = self.db.execute("SELECT embedding FROM vec_chunks WHERE rowid=?", (cid,)).fetchone()
            if row is not None:  # None: deleted since the ids were read
                self._vectors.add(cid, struct.unpack(f"{self.dim}f", row["embedding"]))

    def _load_vectors(self) -> VectorIndex:
        rows = self.db.execute("SELECT rowid, embedding FROM vec_chunks")
        return VectorIndex.from_rows(self.dim, ((r["rowid"], r["embedding"]) for r in rows))

    def common_terms(self) -> frozenset[str]:
        """Indexed terms found in more than COMMON_TERM_SHARE of the chunks ("de", "the"...).

        Recomputed (~40 ms) only once the number of chunks has moved by more than 5%.
        """
        with self.lock:
            n = self.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            if n < COMMON_TERM_MIN_CHUNKS:
                return frozenset()
            if self._common is None or abs(n - self._common[0]) > 0.05 * self._common[0]:
                self._ensure_vocab()
                rows = self.db.execute("SELECT term FROM temp.chunks_vocab WHERE doc > ?", (COMMON_TERM_SHARE * n,))
                self._common = (n, frozenset(r["term"] for r in rows))
            return self._common[1]

    def _ensure_vocab(self) -> None:
        # A TEMP table: a per-connection view over the FTS index's terms, not a schema change
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.chunks_vocab USING fts5vocab(main, chunks_fts, row)")

    def suggest_words(self, prefix: str, limit: int = 5) -> list[str]:
        """Words in the vault that start with `prefix`, the ones in most chunks first.

        Accents and case are ignored when matching, and each word comes back as it's most
        often written in the notes ("arb" -> "árbol"). Common words, numbers and the prefix
        itself are left out. Typing must never wait on the indexer: whenever it holds the
        lock, this gives up and returns what it has.
        """
        folded = fold(prefix)
        if len(folded) < 2 or not self.lock.acquire(timeout=0.02):
            return []
        try:
            common = self.common_terms()
            self._ensure_vocab()
            rows = self.db.execute(
                "SELECT term FROM temp.chunks_vocab WHERE term > ? AND term < ? ORDER BY doc DESC LIMIT ?",
                (folded, folded + "􏿿", limit * 4),
            ).fetchall()
        finally:
            self.lock.release()
        terms = [t for (t,) in rows if t not in common and not t.isdigit() and len(t) <= SUGGEST_MAX_CHARS]
        words = []
        for term in terms[:limit]:
            # One term at a time (~5 ms the first time), so a search never waits long behind this
            written = self._surface.get(term) or self._as_written(term)
            if written is None:
                break
            words.append(written)
        return words

    def _as_written(self, term: str) -> str | None:
        """How `term` (lowercased, accents stripped by the tokenizer) is most often written in
        the notes: people skip accents now and then, so one occurrence isn't enough. None if
        the lock is busy."""
        if not self.lock.acquire(timeout=0.02):
            return None
        try:
            rows = self.db.execute(
                "SELECT title, heading, text FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 60", (f'"{term}"',)
            ).fetchall()
        finally:
            self.lock.release()
        forms = Counter(w.lower() for r in rows for w in WORD_RE.findall(" ".join(r)) if fold(w) == term)
        written = forms.most_common(1)[0][0] if forms else term
        if len(self._surface) > 10_000:
            self._surface.clear()
        self._surface[term] = written
        return written

    def warm(self) -> None:
        """Load what searches keep in memory now (~100 ms), so the first search doesn't pay for it."""
        with self.lock:
            self._current_vectors()
        self.common_terms()

    def chunks_by_ids(self, ids: list[int]) -> dict[int, sqlite3.Row]:
        if not ids:
            return {}
        with self.lock:
            q = ",".join("?" * len(ids))
            rows = self.db.execute(
                f"SELECT c.id, c.path, c.ordinal, c.heading, c.text, f.title, f.tags, f.mtime "
                f"FROM chunks c JOIN files f ON f.path = c.path WHERE c.id IN ({q})",
                ids,
            ).fetchall()
            return {r["id"]: r for r in rows}

    def list_files(
        self,
        folder: str | None,
        limit: int,
        tag: str | None = None,
        since: float | None = None,
        until: float | None = None,
    ) -> list[sqlite3.Row]:
        """The notes that pass every filter (see `_note_filter`), the last edited first."""
        where, params = _note_filter(folder, tag, since, until)
        with self.lock:
            return self.db.execute(
                f"SELECT f.path, f.title, f.tags, f.mtime FROM files f WHERE {where} ORDER BY f.mtime DESC LIMIT ?",
                (*params, limit),
            ).fetchall()

    def link_graph(self) -> LinkGraph:
        """Which notes link to which, kept in memory until a note is written, renamed or deleted."""
        with self.lock:
            version = self._data_version()
            if self._links is None or self._links[0] != version:
                rows = self.db.execute("SELECT path, links FROM files")
                self._links = (version, LinkGraph((r["path"], json.loads(r["links"])) for r in rows))
            return self._links[1]

    def backlinks(self, path: str) -> list[str]:
        """The notes that link to the one at `path`, sorted."""
        return self.link_graph().backlinks(path)

    def notes(self) -> list[sqlite3.Row]:
        """Every note's metadata, ordered by path."""
        with self.lock:
            return self.db.execute(
                "SELECT path, title, tags, links, mtime, created FROM files ORDER BY path"
            ).fetchall()

    def embedding_fingerprint(self) -> str:
        """A digest that changes exactly when some note's chunks (and so its embeddings) change.

        Edits that keep every chunk, like touching a file or changing only its tags, leave it as is.
        """
        h = hashlib.sha1()
        with self.lock:
            for r in self.db.execute("SELECT path, hash FROM chunks ORDER BY path, hash"):
                h.update(f"{r['path']}\0{r['hash']}\n".encode())
        return h.hexdigest()

    def note_embeddings(self) -> tuple[list[sqlite3.Row], dict[str, list[bytes]]]:
        """All notes plus their chunks' packed float32 embeddings, grouped by note path."""
        with self.lock:
            files = self.notes()
            paths = {r["id"]: r["path"] for r in self.db.execute("SELECT id, path FROM chunks")}
            vecs: dict[str, list[bytes]] = {}
            for r in self.db.execute("SELECT rowid, embedding FROM vec_chunks"):
                if (p := paths.get(r["rowid"])) is not None:
                    vecs.setdefault(p, []).append(r["embedding"])
            return files, vecs

    def stats(self) -> dict:
        with self.lock:
            return {
                "notes": self.db.execute("SELECT COUNT(*) FROM files").fetchone()[0],
                "chunks": self.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
            }
