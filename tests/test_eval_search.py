"""The relevance evaluation: metrics against cases worked out by hand, then the whole script."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def ev(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))  # it shares code with bench_search.py
    spec = importlib.util.spec_from_file_location("eval_search", SCRIPTS / "eval_search.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_metrics_of_a_partly_right_ranking(ev):
    # Relevant notes at ranks 2 and 4; a third one, z, is never found
    got = ev.score(["a", "b", "c", "d"], {"b", "d", "z"})
    assert got["recall@10"] == pytest.approx(2 / 3)
    assert got["MRR"] == pytest.approx(1 / 2)
    # DCG 1/log2(3) + 1/log2(5) = 0.63093 + 0.43068; the ideal is 1 + 0.63093 + 0.5
    assert got["nDCG@10"] == pytest.approx(1.06161 / 2.13093, abs=1e-5)


def test_metrics_of_perfect_and_useless_rankings(ev):
    assert ev.score(["a", "b", "x"], {"a", "b"}) == {"recall@10": 1, "MRR": 1, "nDCG@10": 1}
    assert ev.score(["x", "y"], {"a"}) == {"recall@10": 0, "MRR": 0, "nDCG@10": 0}
    assert ev.score([], {"a"}) == {"recall@10": 0, "MRR": 0, "nDCG@10": 0}


def test_only_the_first_ten_count_except_for_mrr(ev):
    others = [f"x{i}" for i in range(10)]
    assert ev.score([*others, "a"], {"a"}) == {"recall@10": 0, "MRR": pytest.approx(1 / 11), "nDCG@10": 0}
    # With 12 relevant notes the first ten can't hold them all, yet no order would be better
    relevant = [f"r{i}" for i in range(12)]
    got = ev.score(relevant, set(relevant))
    assert got["recall@10"] == pytest.approx(10 / 12) and got["nDCG@10"] == pytest.approx(1)


def test_order_matters_to_ndcg_but_not_to_recall(ev):
    first, last = ev.score(["a", "x", "y"], {"a"}), ev.score(["x", "y", "a"], {"a"})
    assert first["recall@10"] == last["recall@10"] == 1
    assert last["nDCG@10"] == pytest.approx(0.5)  # 1/log2(4)
    assert last["MRR"] == pytest.approx(1 / 3)


def test_a_note_counts_once_at_its_best_chunk(ev):
    assert ev.notes_in_order(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


def test_reading_the_labels(ev, tmp_path):
    f = tmp_path / "labels.txt"
    f.write_text("# comment\nkanji compounds\n    Japanese/Kanji.md\n\tJournal/2026-11-17.md\n\n"
                 "漢字\n  Japanese\\Kanji.md\n", encoding="utf-8-sig")  # a BOM and \ as Windows writes them
    assert ev.read_labels(f) == [
        ("kanji compounds", {"Japanese/Kanji.md", "Journal/2026-11-17.md"}),
        ("漢字", {"Japanese/Kanji.md"}),
    ]


def test_only_a_hash_and_a_space_make_a_comment(ev, tmp_path):
    f = tmp_path / "labels.txt"
    f.write_text("#\n# a comment\n#work meetings\n  #1 goal.md\n  # another comment\n", encoding="utf-8")
    assert ev.read_labels(f) == [("#work meetings", {"#1 goal.md"})]


@pytest.mark.parametrize(
    ("text", "problem"),
    [("a query\n", "a query"), ("  Note.md\n", "line 1"), ("", "no queries"), ("q\n  A.md\nq\n  B.md\n", "twice")],
)
def test_labels_with_mistakes_are_refused(ev, tmp_path, text, problem):
    f = tmp_path / "labels.txt"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=problem):
        ev.read_labels(f)


def test_comparing_two_variants(ev, vault, tmp_path, capsys):
    labels = tmp_path / "labels.txt"
    labels.write_text("rain\n  Japanese/Kanji.md\nrecruiter offer\n  Journal/2026-11-17.md\n"
                      "nothing like it\n  Japanese/Kanji.md\n", encoding="utf-8")
    ev.main(["--vault", str(vault), "--db", str(tmp_path / "real.db"), "--embedder", "hash",
             "--labels", str(labels), "--variants", "keyword", "hybrid", "--json"])
    res = json.loads(capsys.readouterr().out)

    assert not (tmp_path / "real.db").exists()  # evaluated in a copy
    assert res["variants"] == ["keyword", "hybrid"] and len(res["queries"]) == 3
    unmatched = res["queries"][2]  # no word of it is in the vault: only the vectors return anything
    assert unmatched["keyword"]["recall@10"] == 0 and unmatched["hybrid"]["recall@10"] == 1
    assert res["mean"]["keyword"]["recall@10"] == pytest.approx(2 / 3)
    assert res["mean"]["hybrid"]["recall@10"] == 1
    assert res["better"] == 1 and res["worse"] == 0 and res["same"] == 2


def test_labels_for_missing_notes_or_inside_the_repo_are_refused(ev, vault, tmp_path, capsys):
    labels = tmp_path / "labels.txt"
    labels.write_text("rain\n  Japanese/Gone.md\n", encoding="utf-8")
    base = ["--vault", str(vault), "--db", str(tmp_path / "x.db"), "--embedder", "hash", "--labels"]
    with pytest.raises(SystemExit):
        ev.main([*base, str(labels)])
    assert "Japanese/Gone.md" in capsys.readouterr().err  # a typo would pass for a bad ranking

    with pytest.raises(SystemExit):
        ev.main([*base, str(SCRIPTS / "labels.txt")])
    assert "outside" in capsys.readouterr().err
