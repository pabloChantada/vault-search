"""Exact keyword search for Japanese, which has no spaces for the tokenizer to split on."""
import unicodedata

import pytest

from vaultsearch.core import Config, Engine
from vaultsearch.core.search import _cjk_query, _fts_query
from vaultsearch.core.text import cjk_index_text, query_words, snippet

NOTES = {
    "Weather": "明日は雨です。傘を持っていく。",
    "Study": "毎日、日本語の勉強をしている。",
    "Scattered": "日記を書く。本を読む。語る。",  # 日, 本 and 語, but never 日本語
    "Split": "東京。都市の話。",  # 京 and 都 only meet across a full stop
    "Kyoto": "京都へ行きたい。",
    "Tech": "新しいPython入門とコンピューターの本。第3章を読んだ。",
    "Trees": "Un árbol binario y una función.",
}


@pytest.fixture
def ja(tmp_path):
    vault = tmp_path / "ja"
    vault.mkdir()
    for name, body in NOTES.items():
        (vault / f"{name}.md").write_text(body + "\n", encoding="utf-8")
    engine = Engine(Config(vault=vault.resolve(), db_path=tmp_path / "ja.db", embedder="hash"))
    engine.start(watch=False, background=False)
    engine.searcher.embedder = None  # keyword search alone: what matches is exactly what FTS found
    yield engine
    engine.stop()


def found(engine, query):
    return {h.title for h in engine.searcher.search(query, limit=20)}


@pytest.mark.parametrize(
    ("query", "notes"),
    [
        ("雨", {"Weather"}),  # one kanji
        ("京都", {"Kyoto"}),  # two, and not "東京。都市"
        ("日本語", {"Study"}),  # three, and not the note with the three kanji apart
        ("日本語の勉強", {"Study"}),
        ("勉強の日本語", {"Study"}),  # not written like this anywhere: its words still match
        ("コンピューター", {"Tech"}),
        ("している", {"Study"}),
        ("食べる", set()),
        ("第3章", {"Tech"}),
        ("第4章", set()),
    ],
)
def test_japanese_words_match_exactly(ja, query, notes):
    assert found(ja, query) == notes


def test_mixed_queries_match_both_scripts(ja):
    assert found(ja, "雨 arbol") == {"Weather", "Trees"}
    assert found(ja, "Python入門") == {"Tech"}
    assert found(ja, "python入") == {"Tech"}  # case folds as in the rest of the index


def test_a_note_matching_both_scripts_ranks_first(ja):
    vault = ja.cfg.vault
    (vault / "Both.md").write_text("La función del 京都.\n", encoding="utf-8")
    ja.indexer.sync_all()
    assert ja.searcher.search("京都 función", limit=5)[0].title == "Both"


def test_decomposed_and_halfwidth_kana_match(ja):
    note = ja.cfg.vault / "Kana.md"
    note.write_text(unicodedata.normalize("NFD", "ガラスとデータ") + "\n", encoding="utf-8")
    ja.indexer.sync_all()
    assert found(ja, "ガラス") == {"Kana"}
    assert found(ja, "ﾃﾞｰﾀ") == {"Kana"}
    assert found(ja, "カラス") == set()  # カ and ガ are different letters, not an accent apart


def test_titles_and_headings_are_searched(ja):
    (ja.cfg.vault / "猫の写真.md").write_text("# 旅行\nNothing else.\n", encoding="utf-8")
    ja.indexer.sync_all()
    assert found(ja, "猫") == found(ja, "写真") == found(ja, "旅行") == {"猫の写真"}


def test_an_underscore_separates_words(ja):
    (ja.cfg.vault / "東京_都市.md").write_text("Nothing else.\n", encoding="utf-8")
    ja.indexer.sync_all()
    assert found(ja, "京都") == {"Kyoto"}
    assert found(ja, "都市") == {"Split", "東京_都市"}
    assert "東京_都市" in found(ja, "東京_都市")


def test_edits_and_deletes_reach_the_japanese_index(ja):
    note = ja.cfg.vault / "Weather.md"
    note.write_text("明日は雪です。\n", encoding="utf-8")
    ja.indexer.index_file(note)
    assert found(ja, "雨") == set()
    assert found(ja, "雪") == {"Weather"}
    note.unlink()
    ja.indexer.remove_file(note)
    assert found(ja, "雪") == set()
    rows = ja.store.db.execute("SELECT COUNT(*) FROM chunks_cjk WHERE rowid NOT IN (SELECT id FROM chunks)")
    assert rows.fetchone()[0] == 0


def test_latin_text_stays_out_of_the_japanese_index(ja):
    assert cjk_index_text("Un árbol binario") == ""
    ids = {r[0] for r in ja.store.db.execute("SELECT rowid FROM chunks_cjk")}
    trees = set(ja.store.existing_chunks("Trees.md").values())
    assert trees and not trees & ids


def test_how_a_query_is_split():
    assert _cjk_query("grafos dirigidos") == ""
    assert _cjk_query("漢字 漢字") == '"漢 字"'
    # The whole run, then the kanji and katakana words inside it
    assert _cjk_query("日本語の勉強") == '"日 本 語 の 勉 強" OR "日 本 語" OR "勉 強"'
    # A lone kanji inside a longer word is not searched by itself: 食 would match 食事
    assert _cjk_query("食べる") == '"食 べ る"'
    # Still typing the Latin end of a word: it is a prefix, as everywhere else
    assert _cjk_query("新しいPyth") == '"新 し い Pyth"*'
    assert _fts_query("Python入門") == '"Python"*'
    assert _fts_query("10月") == ""  # "10"* would match every 10, 100 or 1000


def test_highlighting_marks_short_japanese_words():
    assert query_words("雨 de grafos") == ["雨", "grafos"]
    assert query_words("日本語の勉強") == ["日本語の勉強", "日本語", "勉強"]
    text = "x " * 300 + "明日は雨です" + " y" * 300
    assert "雨" in snippet(text, query_words("雨"), 80)
