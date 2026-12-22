import threading
import time


def _wait(cond, timeout: float = 10.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_watcher_picks_up_new_and_deleted_notes(engine, vault):
    engine.start(watch=True, background=True)
    assert engine.synced.wait(10)

    (vault / "Ideas.md").write_text("# Ideas\nAn MCP server for the second brain\n", encoding="utf-8")
    assert _wait(lambda: engine.store.stats()["notes"] == 3)
    assert engine.searcher.search("MCP server")[0].path == "Ideas.md"

    (vault / "Ideas.md").unlink()
    assert _wait(lambda: engine.store.stats()["notes"] == 2)


def test_watcher_updates_the_title_of_a_renamed_note(engine, vault):
    engine.start(watch=True, background=True)
    assert engine.synced.wait(10)

    (vault / "Japanese" / "Kanji.md").rename(vault / "Japanese" / "Radicals.md")
    assert _wait(lambda: any(n["title"] == "Radicals" for n in engine.store.notes()))
    assert {n["path"] for n in engine.store.notes()} == {"Japanese/Radicals.md", "Journal/2026-11-17.md"}


def test_a_note_is_indexed_while_other_files_keep_changing(engine, vault):
    """Obsidian rewrites `.obsidian/workspace.json` all the time, and iCloud touches files as it syncs.

    watchdog 7.1 on Windows holds every event back until the vault has been quiet for its timeout."""
    engine.start(watch=True, background=True)
    assert engine.synced.wait(10)
    stop = threading.Event()

    def churn():
        while not stop.is_set():
            (vault / ".obsidian" / "workspace.json").write_text(str(time.time()), encoding="utf-8")
            stop.wait(0.3)

    t = threading.Thread(target=churn, daemon=True)
    t.start()
    try:
        (vault / "Ideas.md").write_text("# Ideas\nAn MCP server for the second brain\n", encoding="utf-8")
        assert _wait(lambda: engine.store.stats()["notes"] == 3, timeout=6)
    finally:
        stop.set()
        t.join()
