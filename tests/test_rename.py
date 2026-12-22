"""Renaming a note updates everything that comes from its title, and embeds nothing."""
import os
from datetime import datetime

import pytest

BODY = "Intro above any heading.\n\n# Section\nSome text about grafos.\n"


@pytest.fixture
def indexed(engine):
    engine.start(watch=False, background=False)
    return engine


def add(engine, name, body=BODY):
    note = engine.cfg.vault / f"{name}.md"
    note.write_text(body, encoding="utf-8")
    engine.indexer.index_file(note)
    return note


def rename(engine, note, name):
    """Rename as the watcher does it; returns the new path and the texts embedded meanwhile."""
    dest = note.with_name(f"{name}.md")
    embedded = []
    embed = engine.indexer.embedder.embed
    engine.indexer.embedder.embed = lambda texts: embedded.extend(texts) or embed(texts)
    try:
        note.rename(dest)
        engine.indexer.move_file(note, dest)
    finally:
        engine.indexer.embedder.embed = embed
    return dest, embedded


def row(engine, path):
    return engine.store.db.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()


def fts(engine, query, table="chunks_fts"):
    sql = f"SELECT rowid FROM {table} WHERE {table} MATCH ?"
    return {r[0] for r in engine.store.db.execute(sql, (query,))}


def test_title_and_keywords_follow_a_rename(indexed):
    note = add(indexed, "Zanahoria")
    ids = set(indexed.store.existing_chunks("Zanahoria.md").values())
    _, embedded = rename(indexed, note, "Berenjena 茄子")

    assert embedded == []
    assert set(indexed.store.existing_chunks("Berenjena 茄子.md").values()) == ids
    assert row(indexed, "Berenjena 茄子.md")["title"] == "Berenjena 茄子"
    assert row(indexed, "Zanahoria.md") is None
    assert fts(indexed, "title:berenjena") == ids
    assert fts(indexed, "zanahoria") == set()  # nor in the heading of the text above any heading
    assert fts(indexed, '"茄 子"', "chunks_cjk") == ids
    assert {h.title for h in indexed.searcher.search("berenjena", limit=1)} == {"Berenjena 茄子"}


def test_the_index_after_a_rename_is_the_one_a_rebuild_gives(indexed):
    note = add(indexed, "Old")
    dest, _ = rename(indexed, note, "New")
    sql = "SELECT ordinal, heading, text, hash FROM chunks WHERE path='New.md' ORDER BY ordinal"
    renamed = [tuple(r) for r in indexed.store.db.execute(sql)]
    created = row(indexed, "New.md")["created"]
    indexed.indexer.remove_file(dest)
    indexed.indexer.index_file(dest)
    assert renamed == [tuple(r) for r in indexed.store.db.execute(sql)]
    assert created == row(indexed, "New.md")["created"]


def test_created_follows_a_date_in_the_title(indexed):
    note = add(indexed, "Draft")
    os.utime(note, (1_700_000_000, 1_700_000_000))
    dest, embedded = rename(indexed, note, "2025-03-04")
    assert row(indexed, "2025-03-04.md")["created"] == datetime(2025, 3, 4).timestamp()
    rename(indexed, dest, "Draft again")
    assert row(indexed, "Draft again.md")["created"] != datetime(2025, 3, 4).timestamp()
    assert embedded == []


def test_an_empty_note_is_found_by_its_new_title(indexed):
    note = add(indexed, "Before", "")
    _, embedded = rename(indexed, note, "After")
    assert embedded == []
    assert indexed.searcher.search("after", limit=1)[0].text == "After"
    assert fts(indexed, "before") == set()


def test_editing_and_renaming_at_once_embeds_only_the_edit(indexed):
    note = add(indexed, "Old")
    note.write_text(BODY + "\n# Extra\nA new paragraph.\n", encoding="utf-8")
    _, embedded = rename(indexed, note, "New")
    assert len(embedded) == 1 and "A new paragraph." in embedded[0]


def test_an_edit_after_a_rename_embeds_only_the_edit(indexed):
    dest, _ = rename(indexed, add(indexed, "Old"), "New")
    dest.write_text(BODY + "\n# Extra\nA new paragraph.\n", encoding="utf-8")
    _, embedded = rename(indexed, dest, "Newer")
    assert len(embedded) == 1


def test_chunks_that_become_equal_are_kept_once(indexed):
    note = add(indexed, "Old", "Same text.\n\n# New\nSame text.\n")
    dest, embedded = rename(indexed, note, "New")
    assert embedded == [] and len(indexed.store.existing_chunks("New.md")) == 1
    # ...and the other way round, the second one has to be embedded: there is no vector for it
    _, embedded = rename(indexed, dest, "Other")
    assert len(embedded) == 1 and len(indexed.store.existing_chunks("Other.md")) == 2


def test_the_rescan_finishes_a_rename_whose_file_was_locked(indexed, monkeypatch):
    """iCloud can lock the note just as it's renamed: the move is recorded, reading it fails."""
    note = add(indexed, "Old")
    dest = note.with_name("New.md")
    note.rename(dest)
    with monkeypatch.context() as m:
        m.setattr(type(dest), "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError()))
        indexed.indexer.move_file(note, dest)
    assert row(indexed, "New.md")["title"] == "Old"
    assert indexed.indexer.sync_all()["updated"] == 1
    assert row(indexed, "New.md")["title"] == "New"
    assert indexed.indexer.sync_all()["updated"] == 0


def test_a_link_to_a_note_does_not_look_like_a_rename(indexed):
    note = add(indexed, "Target")
    try:
        note.with_name("Alias.md").symlink_to(note)
    except OSError:
        pytest.skip("no permission to create symlinks")  # Windows without developer mode
    indexed.indexer.sync_all()
    for _ in range(2):
        assert indexed.indexer.sync_all()["updated"] == 0
    assert row(indexed, "Target.md")["title"] == "Target"


def test_a_rename_that_only_changes_case(indexed):
    """On Windows and macOS `Note.md` still opens after it became `note.md`, so it seems to exist."""
    note = add(indexed, "Zanahoria")
    ids = set(indexed.store.existing_chunks("Zanahoria.md").values())
    _, embedded = rename(indexed, note, "zanahoria")

    assert embedded == []
    assert [n["path"] for n in indexed.store.notes()].count("zanahoria.md") == 1
    assert row(indexed, "Zanahoria.md") is None
    assert row(indexed, "zanahoria.md")["title"] == "zanahoria"
    assert set(indexed.store.existing_chunks("zanahoria.md").values()) == ids
