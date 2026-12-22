"""An index rebuilt by another version, or with another model, under a process that has it open."""
import asyncio
import json
import logging
import time

import pytest

from vaultsearch.core import Config, Engine
from vaultsearch.core import store as store_mod
from vaultsearch.core.errors import IndexReplacedError
from vaultsearch.core.store import Store


@pytest.fixture
def cfg(vault, tmp_path):
    return Config(vault=vault.resolve(), db_path=tmp_path / "shared.db", embedder="hash", debounce_s=0.1)


@pytest.fixture
def running(cfg):
    engine = Engine(cfg)
    engine.start(watch=False, background=False)
    yield engine
    engine.stop()


def rebuild(cfg, monkeypatch, how):
    """What another process does to the index when it opens it."""
    if how == "schema":
        monkeypatch.setattr(store_mod, "SCHEMA_VERSION", "999")
        Store(cfg.db_path, 256, "hash").db.close()
        monkeypatch.undo()
    else:
        Store(cfg.db_path, 8, "another-model").db.close()


@pytest.mark.parametrize("how", ["schema", "model"])
def test_an_outdated_process_stops_writing(running, cfg, vault, monkeypatch, how):
    rebuild(cfg, monkeypatch, how)
    note = vault / "new.md"
    note.write_text("una cosa\n", encoding="utf-8")
    store = running.store
    for write in (
        lambda: running.indexer.index_file(note),
        lambda: running.indexer.remove_file(vault / "Japanese" / "Kanji.md"),
        lambda: store.rename_file("a.md", "b.md"),
        lambda: store.touch_file("a.md", 1.0, 1),
        running.indexer.sync_all,
    ):
        with pytest.raises(IndexReplacedError, match="[Rr]estart"):
            write()
    assert not store.db.in_transaction
    assert store.db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0


def test_an_outdated_process_does_not_search_with_old_vectors(running, cfg, monkeypatch):
    assert running.searcher.search("kanji")
    rebuild(cfg, monkeypatch, "model")
    for _ in range(2):  # not only the first time
        with pytest.raises(IndexReplacedError):
            running.searcher.search("kanji")


def test_a_rebuild_that_ends_up_with_the_same_settings_is_noticed(running, cfg, monkeypatch):
    """Chunk ids start again after a rebuild, so equal ids no longer mean equal vectors."""
    rebuild(cfg, monkeypatch, "model")
    Store(cfg.db_path, 256, "hash").db.close()  # and back
    with pytest.raises(IndexReplacedError):
        running.store.vec_search([1.0] * 256, 5)


def test_opening_the_same_index_again_disturbs_nobody(running, cfg, vault):
    again = Engine(cfg)
    again.start(watch=False, background=False)
    note = vault / "new.md"
    note.write_text("una cosa\n", encoding="utf-8")
    assert running.indexer.index_file(note) == "new"
    assert running.searcher.search("una cosa")[0].path == "new.md"
    again.stop()


def test_an_index_from_before_the_build_id_keeps_working(running, cfg):
    running.store.db.execute("DELETE FROM meta WHERE key='build'")
    running.store.db.commit()
    notes = running.store.stats()["notes"]
    again = Store(cfg.db_path, 256, "hash")
    assert again.stats()["notes"] == notes  # not rebuilt
    again.touch_file("a.md", 1.0, 1)
    again.db.close()


def test_the_watcher_says_it_once_and_stops(running, cfg, vault, monkeypatch, caplog):
    running.start_watching()
    rebuild(cfg, monkeypatch, "schema")
    with caplog.at_level(logging.INFO, logger="vaultsearch"):
        for i in range(3):
            (vault / f"new{i}.md").write_text("una cosa\n", encoding="utf-8")
            time.sleep(0.8)
    said = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(said) == 1 and "estart" in said[0].getMessage() and said[0].exc_info is None


def test_mcp_answers_with_the_reason(running, cfg, monkeypatch):
    from vaultsearch.mcp_server import server

    monkeypatch.setattr(server, "Engine", lambda cfg: running)
    monkeypatch.setattr(running, "start", lambda **kw: None)
    mcp = server.build_server(cfg)
    rebuild(cfg, monkeypatch, "model")
    result = asyncio.run(mcp.call_tool("search_vault", {"query": "kanji"}))
    while not hasattr(result, "text"):  # the shape depends on the mcp version
        result = result.content if hasattr(result, "content") else result[0]
    assert "estart" in json.loads(result.text)["error"]


def test_the_tui_shows_the_reason_and_stays_open(cfg, monkeypatch):
    from vaultsearch.tui.app import VaultSearchApp

    async def scenario():
        app = VaultSearchApp(cfg)
        async with app.run_test(size=(140, 44)) as pilot:
            for _ in range(50):
                await pilot.pause(0.1)
                if app.state == "ready":
                    break
            rebuild(cfg, monkeypatch, "model")
            await pilot.press(*"kanji")
            await pilot.pause(0.6)
            assert "estart" in app.state
            app.run_command("/reindex")
            await pilot.pause(0.6)
            assert app.is_running and "estart" in app.state
            await pilot.press("ctrl+q")

    asyncio.run(scenario())
