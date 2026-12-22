"""Which notes link to which (core/links.py), and what the backlinks that come from it."""
import asyncio
import json
import sqlite3

import pytest

from vaultsearch.core.links import LinkGraph


# ---------- the graph itself ----------
def test_links_resolve_to_indexed_notes():
    g = LinkGraph([
        ("Kanji.md", []),
        ("Japanese/Kanji.md", []),
        ("Japanese/deep/N5.md", []),
        ("v1.2.md", []),
        ("a.md", ["kanji"]),  # any case; the shortest path wins
        ("b.md", ["Japanese/Kanji"]),  # a folder picks the other one
        ("c.md", ["deep/n5.md", "v1.2"]),  # the end of a path, an extension, a dot in the name
        ("d.md", ["Gone", "Journal/Kanji", "graph.png"]),  # nothing in the index
    ])
    assert g.backlinks("Kanji.md") == ["a.md"]
    assert g.backlinks("Japanese/Kanji.md") == ["b.md"]
    assert g.backlinks("Japanese/deep/N5.md") == g.backlinks("v1.2.md") == ["c.md"]
    assert g.neighbours("d.md") == frozenset()
    assert g.backlinks("Unknown.md") == []


def test_neighbours_go_both_ways_and_leave_the_note_out():
    g = LinkGraph([("a.md", ["b", "a", "B", "folder/b"]), ("folder/b.md", ["c"]), ("c.md", [])])
    assert g.neighbours("folder/b.md") == {"a.md", "c.md"}
    assert g.neighbours("a.md") == {"folder/b.md"}
    assert g.backlinks("a.md") == []  # its link to itself
    assert g.backlinks("folder/b.md") == ["a.md"]  # once, however many times it links


# ---------- in the store ----------
def write(engine, name, body):
    note = engine.cfg.vault / name
    note.parent.mkdir(exist_ok=True)
    note.write_text(body + "\n", encoding="utf-8")
    engine.indexer.index_file(note)
    return note


@pytest.fixture
def linked(engine):
    engine.start(watch=False, background=False)
    assert engine.store.backlinks("Japanese/Kanji.md") == ["Journal/2026-11-17.md"]  # the graph is in memory now
    return engine


def test_backlinks_find_links_with_a_folder(linked):
    write(linked, "Plan.md", "See [[Japanese/Kanji#N5|the kanji]].")
    assert linked.store.backlinks("Japanese/Kanji.md") == ["Journal/2026-11-17.md", "Plan.md"]


def test_every_write_reaches_the_graph(linked):
    store, kanji = linked.store, "Japanese/Kanji.md"
    plan = write(linked, "Plan.md", "[[Kanji]]")
    assert "Plan.md" in store.backlinks(kanji)
    write(linked, "Plan.md", "no link")  # edited
    assert "Plan.md" not in store.backlinks(kanji)
    write(linked, "Plan.md", "[[Kanji]]")
    linked.indexer.remove_file(plan)  # deleted
    assert "Plan.md" not in store.backlinks(kanji)

    root = write(linked, "Kanji.md", "A shorter path takes the link over.")
    assert store.backlinks(kanji) == [] and store.backlinks("Kanji.md") == ["Journal/2026-11-17.md"]
    moved = root.with_name("Radicals.md")
    root.rename(moved)
    linked.indexer.move_file(root, moved)  # renamed: the link goes back to the other one
    assert store.backlinks("Radicals.md") == [] and store.backlinks(kanji) == ["Journal/2026-11-17.md"]


def test_a_rolled_back_write_leaves_the_graph_as_it_was(linked):
    store = linked.store
    with pytest.raises(RuntimeError), store._writing():
        store.delete_file("Journal/2026-11-17.md")
        assert store.backlinks("Japanese/Kanji.md") == []  # read in the middle of the transaction
        raise RuntimeError("simulated failure mid-transaction")
    assert store.backlinks("Japanese/Kanji.md") == ["Journal/2026-11-17.md"]


def test_writes_from_another_process_reach_the_graph(linked):
    """The TUI and the MCP server can share an index, and only one of them indexes each edit."""
    other = sqlite3.connect(linked.cfg.db_path)
    with other:
        other.execute("UPDATE files SET links = '[]'")
    other.close()
    assert linked.store.backlinks("Japanese/Kanji.md") == []


def test_the_graph_is_not_built_until_it_is_needed(engine):
    engine.start(watch=False, background=False)
    engine.searcher.search("kanji")
    assert engine.store._links is None


def test_read_note_lists_the_backlinks_of_that_very_note(linked, monkeypatch):
    from vaultsearch.mcp_server import server

    write(linked, "Kanji.md", "Same name, another folder.")  # [[Kanji]] means this one now
    write(linked, "Plan.md", "[[Japanese/Kanji]]")
    monkeypatch.setattr(server, "Engine", lambda cfg: linked)
    monkeypatch.setattr(linked, "start", lambda **kw: None)
    mcp = server.build_server(linked.cfg)

    def backlinks(path):
        result = asyncio.run(mcp.call_tool("read_note", {"path": path}))
        while not hasattr(result, "text"):  # the shape depends on the mcp version
            result = result.content if hasattr(result, "content") else result[0]
        return json.loads(result.text)["backlinks"]

    assert backlinks("Japanese/Kanji.md") == ["Plan.md"]
    assert backlinks("Kanji.md") == ["Journal/2026-11-17.md"]
