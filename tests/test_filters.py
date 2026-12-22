"""Folder, tag and date filters choose the notes first; ranking then happens among those."""
import asyncio
import json
import os
from datetime import datetime

import pytest

from vaultsearch.core import Config, Engine
from vaultsearch.core.dates import date_range


def edited(path, *when):
    ts = datetime(*when).timestamp()
    os.utime(path, (ts, ts))


@pytest.fixture
def busy(tmp_path):
    """120 notes that all beat one old note for "grafos" and "漢字", by keyword and by meaning."""
    vault = tmp_path / "busy"
    (vault / "Old").mkdir(parents=True)
    for i in range(120):
        note = vault / f"Grafos {i}.md"
        note.write_text("# Grafos 漢字\ngrafos 漢字\n", encoding="utf-8")
        edited(note, 2026, 12, 1, 12)
    old = vault / "Old" / "Needle.md"
    old.write_text("---\ntags: [Átomo]\n---\n" + "other words entirely " * 40 + "grafos y 漢字\n", encoding="utf-8")
    edited(old, 2026, 11, 17, 23, 59, 59)
    engine = Engine(Config(vault=vault.resolve(), db_path=tmp_path / "busy.db", embedder="hash"))
    engine.start(watch=False, background=False)
    yield engine
    engine.stop()


def paths(engine, query, **filters):
    return [h.path for h in engine.searcher.search(query, **filters)]


@pytest.mark.parametrize("query", ["grafos", "漢字", "grafos 漢字"])
@pytest.mark.parametrize("semantic", [True, False])
@pytest.mark.parametrize(
    "filters",
    [{"folder": "Old"}, {"tag": "#átomo"}, {"since": "2026-11", "until": "2026-11"}, {"until": "2026-11-17"},
     {"folder": "Old/", "tag": "ÁTOMO", "since": "2026-11-17", "until": "2026-11-17"}],
)
def test_a_match_is_found_however_low_it_ranks(busy, query, semantic, filters):
    if not semantic:
        busy.searcher.embedder = None
    assert "Old/Needle.md" not in paths(busy, query, limit=30)  # outranked by everything else
    assert paths(busy, query, **filters) == ["Old/Needle.md"]


def test_nearest_vectors_come_from_the_filtered_notes(busy):
    # No keyword in common, so only the vectors can find it
    assert paths(busy, "zzzz", folder="Old") == ["Old/Needle.md"]


def test_a_filter_nothing_passes_gives_nothing(busy):
    assert paths(busy, "grafos", since="2027") == []
    assert paths(busy, "grafos", folder="Old", since="2026-12") == []
    assert paths(busy, "grafos", folder="Ol") == []  # a folder, not a prefix


def test_folder_names_are_taken_literally(busy):
    vault = busy.cfg.vault
    for name in ("a_b", "axb", "50%"):
        (vault / name).mkdir()
        (vault / name / "n.md").write_text("grafos\n", encoding="utf-8")
    busy.indexer.sync_all()
    assert paths(busy, "grafos", folder="a_b") == ["a_b/n.md"]
    assert paths(busy, "grafos", folder="50%") == ["50%/n.md"]
    assert [r["path"] for r in busy.store.list_files("a_b", 10)] == ["a_b/n.md"]


def test_folder_case_does_not_matter_beyond_ascii(busy):
    vault = busy.cfg.vault
    for name in ("Árbol", "Árboles"):
        (vault / name).mkdir()
        (vault / name / "n.md").write_text("grafos\n", encoding="utf-8")
    busy.indexer.sync_all()
    for folder in ("árbol", "ÁRBOL/", "Árbol"):
        assert paths(busy, "grafos", folder=folder) == ["Árbol/n.md"]
        assert [r["path"] for r in busy.store.list_files(folder, 10)] == ["Árbol/n.md"]


def test_folders_can_be_written_with_backslashes(busy):
    """As Windows writes paths, and as they are copied from Explorer."""
    (busy.cfg.vault / "Old" / "Sub").mkdir()
    (busy.cfg.vault / "Old" / "Sub" / "n.md").write_text("grafos\n", encoding="utf-8")
    busy.indexer.sync_all()
    for folder in ("Old\\Sub", "old\\sub\\", "\\Old\\Sub"):
        assert paths(busy, "grafos", folder=folder) == ["Old/Sub/n.md"]
        assert [r["path"] for r in busy.store.list_files(folder, 10)] == ["Old/Sub/n.md"]


def test_days_are_inclusive_and_text_searches_keep_relevance_order(busy):
    assert paths(busy, "grafos", since="2026-11-18", limit=200, until="2026-12-01").count("Old/Needle.md") == 0
    best = busy.cfg.vault / "Grafos 5.md"
    best.write_text("# Grafos\nneedle grafos grafos\n", encoding="utf-8")
    edited(best, 2026, 11, 1)  # the oldest, at the first instant of the range
    busy.indexer.sync_all()
    assert paths(busy, "needle grafos", since="2026-11-01")[0] == "Grafos 5.md"


def test_the_date_is_the_last_edit_not_the_creation(busy):
    note = busy.cfg.vault / "2020-01-01.md"
    note.write_text("---\ncreated: 2020-01-01\n---\nunicorn\n", encoding="utf-8")
    edited(note, 2026, 10, 5)
    busy.indexer.sync_all()
    assert paths(busy, "unicorn", since="2026-10-05", until="2026-10-05") == ["2020-01-01.md"]
    assert paths(busy, "unicorn", since="2020", until="2020") == []


def test_listings_show_the_latest_edit_first(busy):
    start, end = date_range("2026-11", "2026-12")
    rows = busy.store.list_files(None, 200, since=start, until=end)
    assert len(rows) == 121 and rows[-1]["path"] == "Old/Needle.md"
    assert [r["path"] for r in busy.store.list_files("Old", 5, tag="átomo", until=end)] == ["Old/Needle.md"]


def test_a_bad_date_is_an_error_not_an_empty_result(busy):
    with pytest.raises(ValueError, match="soon"):
        busy.searcher.search("grafos", since="soon")


# ---------- front ends ----------
def test_cli_filters_by_date(busy, capsys):
    from vaultsearch.cli.commands import cmd_search
    from vaultsearch.cli.main import build_parser, main

    args = build_parser().parse_args(["search", "grafos", "--since", "2026-11", "--until", "2026-11-17"])
    cmd_search(busy.cfg, args.query, args.limit, args.folder, args.tag, sync=False, since=args.since, until=args.until)
    out = capsys.readouterr().out
    assert "Old/Needle.md" in out and "1 result " in out

    with pytest.raises(SystemExit) as e:  # before opening anything
        main(["--vault", str(busy.cfg.vault), "search", "grafos", "--since", "soon"])
    assert e.value.code == 2
    assert "soon" in capsys.readouterr().err


def test_cli_prompt_keeps_the_dates_it_started_with(busy, monkeypatch):
    from vaultsearch.cli import commands, main

    seen = {}
    monkeypatch.setattr(commands, "cmd_search", lambda *a, **kw: seen.update(kw))
    today = f"{datetime.now():%Y-%m-%d}"
    main.main(["--vault", str(busy.cfg.vault), "search", "--since", "today", "--until", today])
    assert (seen["since"], seen["until"]) == (today, today)  # or it would fail after midnight


def test_mcp_tools_filter_by_date(busy, monkeypatch):
    from vaultsearch.mcp_server import server

    monkeypatch.setattr(server, "Engine", lambda cfg: busy)
    monkeypatch.setattr(busy, "start", lambda **kw: None)
    mcp = server.build_server(busy.cfg)

    def call(tool, **args):
        result = asyncio.run(mcp.call_tool(tool, args))
        while not hasattr(result, "text"):  # the shape depends on the mcp version
            result = result.content if hasattr(result, "content") else result[0]
        return json.loads(result.text)

    november = {"since": "2026-11", "until": "2026-11"}
    assert [r["path"] for r in call("search_vault", query="grafos", **november)["results"]] == ["Old/Needle.md"]
    assert [r["path"] for r in call("list_notes", **november)] == ["Old/Needle.md"]
    assert "soon" in call("search_vault", query="grafos", since="soon")["error"]
    assert "soon" in call("list_notes", until="soon")["error"]


def test_a_note_edited_before_1970_can_be_listed(busy, monkeypatch, capsys):
    """NTFS keeps such times, and Windows can't turn them into local dates (`fromtimestamp` fails)."""
    from vaultsearch.cli.commands import cmd_status
    from vaultsearch.mcp_server import server

    os.utime(busy.cfg.vault / "Old" / "Needle.md", (-52_056_000, -52_056_000))  # 1968-05-08, noon UTC
    busy.indexer.sync_all()
    monkeypatch.setattr(server, "Engine", lambda cfg: busy)
    monkeypatch.setattr(busy, "start", lambda **kw: None)
    result = asyncio.run(server.build_server(busy.cfg).call_tool("list_notes", {"folder": "Old"}))
    while not hasattr(result, "text"):  # the shape depends on the mcp version
        result = result.content if hasattr(result, "content") else result[0]
    assert [r["modified"][:10] for r in json.loads(result.text)] == ["1968-05-08"]

    monkeypatch.setattr("vaultsearch.cli.commands._open_engine", lambda *a: busy)
    busy.store.db.execute("DELETE FROM files WHERE path != 'Old/Needle.md'")
    cmd_status(busy.cfg)
    assert "08 May" in capsys.readouterr().out
