"""Two processes on one index, as when the TUI and the MCP server are open at once.

Both watch the vault, but only the first to see an edit indexes it: the other finds the index
up to date. What it holds in memory must follow all the same. Two Engines in one process stand
for them: each has its own SQLite connection and its own memory.
"""
import sqlite3
import threading
import time

import pytest

from vaultsearch.core import Config, Engine


@pytest.fixture
def pair(vault, tmp_path):
    engines = []
    for _ in range(2):
        engine = Engine(Config(vault=vault.resolve(), db_path=tmp_path / "shared.db", embedder="hash"))
        engine.start(watch=False, background=False)
        engines.append(engine)
    yield engines
    for engine in engines:
        engine.stop()


def nearest(engine, text, k=50):
    """The notes nearest to `text` by meaning alone, best first."""
    ids = [cid for cid, _ in engine.store.vec_search(engine.searcher.embedder.embed([text])[0], k)]
    rows = engine.store.chunks_by_ids(ids)
    assert len(rows) == len(ids)  # no vectors of chunks that are gone
    return [rows[cid]["path"] for cid in ids]


def assert_in_step(engine):
    stored = {r[0] for r in engine.store.db.execute("SELECT rowid FROM vec_chunks")}
    engine.store.vec_search([1.0] * engine.store.dim, 1)
    assert engine.store._vectors.ids() == stored == {r[0] for r in engine.store.db.execute("SELECT id FROM chunks")}


def write(vault, name, text):
    (vault / name).parent.mkdir(exist_ok=True)
    (vault / name).write_text(text + "\n", encoding="utf-8")
    return vault / name


def test_an_edit_indexed_by_one_reaches_the_other(pair, vault):
    here, there = pair
    assert here.store.suggest_words("zan") == []
    note = write(vault, "Garden/Zanahoria.md", "---\ntags: [huerto]\n---\nzanahoria lluvia [[Kanji]]")
    there.indexer.index_file(note)
    assert here.indexer.sync_all()["new"] == 0  # nothing left for this one to do

    path = "Garden/Zanahoria.md"
    assert nearest(here, "zanahoria lluvia")[0] == path
    # A query with no keyword in the vault, so only the vectors can answer
    for filters in ({}, {"folder": "Garden"}, {"tag": "huerto"}, {"since": "today", "folder": "garden"}):
        assert path in [h.path for h in here.searcher.search("qqqq", limit=30, **filters)]
    assert path in here.store.backlinks("Japanese/Kanji.md")
    assert here.store.suggest_words("zan") == ["zanahoria"]

    write(vault, "Garden/Zanahoria.md", "berenjena viento")
    there.indexer.index_file(note)
    assert nearest(here, "berenjena viento")[0] == path
    assert_in_step(here)


def test_deletes_and_renames_by_one_reach_the_other(pair, vault):
    here, there = pair
    old, new = vault / "Japanese" / "Kanji.md", vault / "Japanese" / "Radicals.md"
    old.rename(new)
    there.indexer.move_file(old, new)
    assert "Japanese/Radicals.md" in nearest(here, "kanji rain") and "Japanese/Kanji.md" not in nearest(here, "kanji")
    new.unlink()
    there.indexer.remove_file(new)
    assert set(nearest(here, "kanji rain")) == {"Journal/2026-11-17.md"}
    assert_in_step(here)


def test_edits_on_both_sides_add_up(pair, vault):
    for i in range(6):
        pair[i % 2].indexer.index_file(write(vault, f"n{i}.md", f"palabra{i} común"))
    pair[0].indexer.index_file(write(vault, "n1.md", "otra cosa"))  # one edits what the other wrote
    for engine in pair:
        assert set(nearest(engine, "común")) >= {f"n{i}.md" for i in range(6)}
        assert_in_step(engine)


def test_only_what_changed_is_read_and_own_writes_read_nothing(pair, vault, monkeypatch):
    here, there = pair
    nearest(here, "kanji")
    monkeypatch.setattr(here.store, "_load_vectors", lambda: pytest.fail("reloaded everything"))
    added = []
    add = here.store._vectors.add
    monkeypatch.setattr(here.store._vectors, "add", lambda cid, emb: added.append(cid) or add(cid, emb))

    there.indexer.index_file(write(vault, "one.md", "una cosa"))
    nearest(here, "kanji")
    assert len(added) == 1
    nearest(here, "kanji")
    assert len(added) == 1  # once

    monkeypatch.setattr(here.store, "_refresh_vectors", lambda: pytest.fail("refreshed after its own write"))
    here.indexer.index_file(write(vault, "two.md", "otra cosa"))
    here.indexer.remove_file(vault / "two.md")
    nearest(here, "kanji")


def test_a_rollback_here_after_a_write_there(pair, vault):
    here, there = pair
    there.indexer.index_file(write(vault, "one.md", "una cosa"))
    with pytest.raises(RuntimeError), here.store._writing():
        here.store.delete_file("Japanese/Kanji.md")
        raise RuntimeError("simulated failure mid-transaction")
    assert {"one.md", "Japanese/Kanji.md"} <= set(nearest(here, "una cosa"))
    assert_in_step(here)


def test_a_rollback_there_changes_nothing_here(pair):
    here, there = pair
    with pytest.raises(RuntimeError), there.store._writing():
        there.store.delete_file("Japanese/Kanji.md")
        assert "Japanese/Kanji.md" in nearest(here, "kanji")  # not committed: this one can't see it
        raise RuntimeError("simulated failure mid-transaction")
    assert "Japanese/Kanji.md" in nearest(here, "kanji")
    assert_in_step(here)


def test_a_write_waits_for_the_other_writer(pair, vault):
    here, _ = pair
    held, other = threading.Event(), sqlite3.connect(here.cfg.db_path, check_same_thread=False)

    def hold():
        other.execute("BEGIN IMMEDIATE")
        held.set()
        time.sleep(0.4)
        other.rollback()

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    assert "Japanese/Kanji.md" in nearest(here, "kanji")  # reading doesn't wait
    here.indexer.index_file(write(vault, "one.md", "una cosa"))
    t.join()
    other.close()
    assert "one.md" in nearest(here, "una cosa")


def test_giving_up_on_a_busy_index_loses_nothing(pair, vault):
    here, _ = pair
    vectors = here.store._vectors
    here.store.db.execute("PRAGMA busy_timeout=50")
    note = write(vault, "one.md", "una cosa")
    other = sqlite3.connect(here.cfg.db_path)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        here.indexer.index_file(note)
    other.rollback()
    other.close()
    assert here.store._vectors is vectors  # nothing was written, so there is nothing to reload
    assert here.indexer.sync_all()["new"] == 1  # the next rescan picks it up
    assert "one.md" in nearest(here, "una cosa")


def test_a_kept_chunk_that_the_other_deletes_meanwhile_comes_back(pair, vault):
    """This one finds a paragraph already indexed, the other indexes a version without it, and
    only then this one writes: the paragraph must not be missing from the index for good."""
    here, there = pair
    note = write(vault, "race.md", "# A\nuno alfa\n\n# B\ndos beta")
    here.indexer.index_file(note)
    write(vault, "race.md", "# A\nuno alfa\n\n# B\ndos beta\n\n# C\ntres gamma")
    prepared = here.indexer._prepare(note)
    final = note.read_text(encoding="utf-8")
    write(vault, "race.md", "# A\nuno alfa")
    there.indexer.index_file(note)
    note.write_text(final, encoding="utf-8")
    here.indexer._flush([prepared])

    for engine in pair:
        texts = {r[0] for r in engine.store.db.execute("SELECT text FROM chunks WHERE path='race.md'")}
        assert texts == {"uno alfa", "dos beta", "tres gamma"}
        orphans = engine.store.db.execute("SELECT COUNT(*) FROM chunks_fts WHERE rowid NOT IN (SELECT id FROM chunks)")
        assert orphans.fetchone()[0] == 0
        assert_in_step(engine)


def test_both_indexing_the_same_vault_at_once(pair, vault):
    for i in range(40):
        write(vault, f"many/n{i}.md", f"# Nota {i}\npalabra{i} común\n\n# Otra\nmás texto {i}")
    errors = []

    def sync(engine):
        try:
            engine.cfg.index_batch_chunks = 4  # many small transactions, to interleave
            engine.indexer.sync_all()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=sync, args=(e,)) for e in pair]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    for engine in pair:
        assert engine.store.stats()["notes"] == 42
        assert set(nearest(engine, "común", k=200)) >= {f"many/n{i}.md" for i in range(40)}
        assert_in_step(engine)


def test_a_kept_chunk_that_moved_to_a_renamed_note_stays_there(pair, vault):
    """This one reads a note, the other indexes its rename, and only then this one writes."""
    here, there = pair
    old = write(vault, "Old.md", "# A\nuno alfa")
    here.indexer.index_file(old)
    old.write_text("# A\nuno alfa\n\n# B\ndos beta\n", encoding="utf-8")
    prepared = here.indexer._prepare(old)
    new = old.rename(vault / "New.md")
    there.indexer.move_file(old, new)
    here.indexer._flush([prepared])

    for engine in pair:
        rows = engine.store.db.execute(
            "SELECT c.path, c.text, k.title FROM chunks c JOIN chunks_fts k ON k.rowid = c.id "
            "WHERE c.text IN ('uno alfa', 'dos beta')"
        )
        assert sorted(tuple(r) for r in rows) == [("New.md", "dos beta", "New"), ("New.md", "uno alfa", "New")]
        assert "Old.md" not in engine.store.file_state()  # the file is gone
        assert_in_step(engine)
