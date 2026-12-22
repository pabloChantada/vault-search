"""Resolving [[links]] and ![[embeds]] (core/links.py)."""
import unicodedata

from vaultsearch.core.chunker import parse_note
from vaultsearch.core.links import LinkGraph, VaultFiles


def test_links_resolve_by_name_folder_and_extension(vault):
    files = VaultFiles(vault, (".obsidian",))
    assert files.note("Kanji") == vault / "Japanese" / "Kanji.md"
    assert files.note("kanji") == vault / "Japanese" / "Kanji.md"  # case doesn't matter
    assert files.note("Japanese/Kanji") == vault / "Japanese" / "Kanji.md"
    assert files.note("Kanji.md") == vault / "Japanese" / "Kanji.md"
    assert files.note("Journal/Kanji") is None  # the folder part must match
    assert files.note("workspace") is None  # ignored folders stay out


def test_shortest_path_wins_and_new_files_are_found(vault):
    (vault / "Japanese" / "deep").mkdir()
    (vault / "Japanese" / "deep" / "Kanji.md").write_text("other", encoding="utf-8")
    files = VaultFiles(vault, stale_s=0)
    assert files.note("Kanji") == vault / "Japanese" / "Kanji.md"
    (vault / "att.png").write_bytes(b"")
    assert files.resolve("att.png") == vault / "att.png"  # missed once, so the index is rebuilt


def test_accents_match_however_they_are_encoded(tmp_path):
    decomposed = unicodedata.normalize("NFD", "Árbol")  # as macOS and iCloud may name the file
    (tmp_path / f"{decomposed}.md").write_text("x", encoding="utf-8")
    files = VaultFiles(tmp_path)
    assert files.note("árbol") == files.note(decomposed) == tmp_path / f"{decomposed}.md"


def test_relative_links_start_at_the_note_they_are_in(tmp_path):
    for rel in ("K.md", "a/K.md", "a/b/K.md", "a/b/from.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x", encoding="utf-8")
    files, source = VaultFiles(tmp_path), tmp_path / "a" / "b" / "from.md"
    assert files.note("./K", source) == tmp_path / "a" / "b" / "K.md"
    assert files.note("../k.md", source) == tmp_path / "a" / "K.md"
    assert files.note("../../K", source) == tmp_path / "K.md"
    assert files.note("../../../K", source) is None  # outside the vault
    assert files.note("../b/Gone", source) is None
    assert files.note("../K") is None  # relative to what?


def test_a_link_in_a_table_escapes_its_alias():
    note = parse_note("| [[Kanji\\|k]] | [[Folder/Rain#N5\\|r]] | [[Plain|p]] |", "t")
    assert note.links == ["Folder/Rain", "Kanji", "Plain"]


def test_links_stored_before_with_a_backslash_still_resolve():
    g = LinkGraph([("a/K.md", []), ("a/b/from.md", ["K\\", "../K"]), ("top.md", ["../K"])])
    assert g.backlinks("a/K.md") == ["a/b/from.md"]
