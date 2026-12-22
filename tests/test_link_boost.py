"""The optional bonus for notes linked to the best results (see Searcher._boost_linked)."""
import pytest

from vaultsearch.core import Config, Engine
from vaultsearch.core.search import LINK_BONUS, LINK_BONUS_MAX, Searcher


@pytest.fixture
def ranked(tmp_path):
    """Notes that match "grafos" ever less, each longer than the one before."""
    vault = tmp_path / "ranked"
    vault.mkdir()
    for i in range(12):
        (vault / f"n{i:02}.md").write_text("grafos " + f"relleno{i} " * (i + 1) * 3 + "\n", encoding="utf-8")
    (vault / "elsewhere.md").write_text("[[n00]] sin nada en común\n", encoding="utf-8")
    engine = Engine(Config(vault=vault.resolve(), db_path=tmp_path / "ranked.db", embedder="hash"))
    engine.start(watch=False, background=False)
    yield engine
    engine.stop()


def link(engine, source, *targets):
    note = engine.cfg.vault / f"{source}.md"
    note.write_text(note.read_text(encoding="utf-8") + "".join(f"\n[[{t}]]" for t in targets), encoding="utf-8")
    engine.indexer.index_file(note)


def scores(engine, boost, **kw):
    found = Searcher(engine.store, None, link_boost=boost).search("grafos", limit=20, **kw)
    return {h.title: h.score for h in found}


@pytest.mark.parametrize("backwards", [False, True])
def test_a_note_linked_to_a_top_result_moves_up(ranked, backwards):
    link(ranked, *(("n00", "n09") if backwards else ("n09", "n00")))
    off, on = scores(ranked, False), scores(ranked, True)
    assert on["n09"] == pytest.approx(off["n09"] + LINK_BONUS)
    assert list(on).index("n09") < list(off).index("n09")
    assert list(on)[0] == list(off)[0]


def test_the_bonus_is_capped_and_small(ranked):
    link(ranked, "n09", "n00", "n01", "n02", "n03", "n04")
    off, on = scores(ranked, False), scores(ranked, True)
    assert on["n09"] == pytest.approx(off["n09"] + LINK_BONUS_MAX)
    # A match in one ranking never beats one that is first in two
    assert LINK_BONUS_MAX < 1 / 60 / 4


def test_links_never_add_or_remove_results(ranked):
    link(ranked, "n09", "n00")
    assert set(scores(ranked, True)) == set(scores(ranked, False))
    assert "elsewhere" not in scores(ranked, True)  # linked to the best result, but no match
    assert set(scores(ranked, True, since="2000")) == set(scores(ranked, False))


def test_links_between_low_results_do_not_count(ranked):
    before = list(scores(ranked, False))
    link(ranked, before[9], before[10])
    assert scores(ranked, True) == scores(ranked, False)


def test_the_boost_is_off_unless_the_setting_turns_it_on(vault, tmp_path, monkeypatch):
    monkeypatch.delenv("VAULTSEARCH_LINK_BOOST", raising=False)
    assert Config.from_env(str(vault), str(tmp_path / "x.db")).link_boost is False
    for value, on in (("1", True), ("on", True), ("TRUE", True), ("0", False), ("off", False), ("", False)):
        monkeypatch.setenv("VAULTSEARCH_LINK_BOOST", value)
        assert Config.from_env(str(vault), str(tmp_path / "x.db")).link_boost is on

    for on in (False, True):
        engine = Engine(Config(vault=vault.resolve(), db_path=tmp_path / f"{on}.db", embedder="hash", link_boost=on))
        engine.open()
        assert engine.searcher.link_boost is on
        engine.stop()
        again = Engine(engine.cfg)  # an existing index opens its searcher another way
        again.open()
        assert again.searcher.link_boost is on
        again.stop()
