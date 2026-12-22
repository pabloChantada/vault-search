"""Resolve [[wikilinks]] and ![[embeds]] to files, by the rules Obsidian uses in the usual cases.

Obsidian links by name, not path: `[[Kanji]]` is whichever `Kanji.md` is in the vault, and
`![[graph.png]]` whichever `graph.png` (the attachments folder is just a convention). A link
that includes a folder (`[[Japanese/Kanji]]`) is matched against the end of the path, and one
that starts with `./` or `../` is relative to the note it's in. When several files share a
name, the one with the shortest path wins. Obsidian doesn't document that case, so there it
may open another one.
"""
from __future__ import annotations

import os
import posixpath
import threading
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path

NOTE_EXT = ".md"
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif"})


def _names(target: str, default_ext: str) -> list[str]:
    """The file names a link may stand for: `[[Kanji]]` means `Kanji.md`, and so may `[[v1.2]]`."""
    target = target.strip().rstrip("\\")  # in a table the alias is escaped: [[Kanji\|k]]
    if default_ext and Path(target).suffix.lower() != default_ext:
        return [target + default_ext, target]
    return [target]


def _key(path: str) -> str:
    """What two spellings of a path have in common: case doesn't matter, nor whether an accent
    is a character of its own (NFD, as macOS and iCloud may name files) or not (NFC)."""
    return unicodedata.normalize("NFC", path).lower()


class PathIndex:
    """Vault-relative paths by file name, to find the one a link points at."""

    def __init__(self, paths: Iterable[str] = ()):
        self._by_name: dict[str, list[str]] = {}  # key of the file name -> paths, the shortest first
        for path in paths:
            self._by_name.setdefault(_key(path.rsplit("/", 1)[-1]), []).append(path)
        for same_name in self._by_name.values():
            same_name.sort(key=lambda p: (p.count("/"), len(p), p))

    def find(self, target: str, source: str | None = None) -> str | None:
        """The path `target` points at. `source` is the note it's in, for relative links."""
        target = _key(target.strip().replace("\\", "/")).lstrip("/")
        relative = target.startswith(("./", "../"))
        if relative:
            if source is None:
                return None
            target = posixpath.normpath(posixpath.join(posixpath.dirname(_key(source)), target))
        candidates = self._by_name.get(target.rsplit("/", 1)[-1], [])
        if relative:
            candidates = [p for p in candidates if _key(p) == target]
        elif "/" in target:  # a partial path: it must match the end of the file's path
            candidates = [p for p in candidates if ("/" + _key(p)).endswith("/" + target)]
        return candidates[0] if candidates else None


class LinkGraph:
    """Which indexed notes link to which. Links to anything else, or to the note itself, are left out."""

    def __init__(self, notes: Iterable[tuple[str, list[str]]]):
        """`notes`: every note's path and the targets of its links, as written."""
        notes = list(notes)
        index = PathIndex(path for path, _ in notes)
        self._to: dict[str, set[str]] = {}
        self._from: dict[str, set[str]] = {}
        for path, targets in notes:
            for target in targets:
                found = next((p for name in _names(target, NOTE_EXT) if (p := index.find(name, path))), None)
                if found and found != path:
                    self._to.setdefault(path, set()).add(found)
                    self._from.setdefault(found, set()).add(path)

    def backlinks(self, path: str) -> list[str]:
        """The notes that link to `path`, sorted."""
        return sorted(self._from.get(path, ()))

    def neighbours(self, path: str) -> frozenset[str]:
        """The notes that `path` links to, or that link to it."""
        return frozenset(self._to.get(path, ())) | self._from.get(path, frozenset())


class VaultFiles:
    """An index of the vault's files by name, rebuilt lazily when a lookup misses."""

    def __init__(self, vault: Path, ignore_dirs: tuple[str, ...] = (), stale_s: float = 30.0):
        self.vault = vault
        self.ignore_dirs = set(ignore_dirs)
        self.stale_s = stale_s
        self._index = PathIndex()
        self._built = 0.0
        self._lock = threading.Lock()

    def _build(self) -> None:
        paths: list[str] = []
        for root, dirs, files in os.walk(self.vault):
            dirs[:] = [d for d in dirs if d not in self.ignore_dirs and not d.startswith(".")]
            rel_root = os.path.relpath(root, self.vault).replace(os.sep, "/")
            paths += files if rel_root == "." else [f"{rel_root}/{f}" for f in files]
        self._index, self._built = PathIndex(paths), time.monotonic()

    def resolve(self, target: str, default_ext: str = "", source: Path | None = None) -> Path | None:
        """The file a link points at, or None. `default_ext` is tried when the link has none
        (`[[Kanji]]` means `Kanji.md`). `source` is the note the link is in."""
        inside = source is not None and source.is_relative_to(self.vault)
        rel_source = source.relative_to(self.vault).as_posix() if inside else None
        names = _names(target, default_ext)
        with self._lock:
            if not self._built:
                self._build()
            for attempt in range(2):
                for name in names:
                    if (rel := self._index.find(name, rel_source)) is not None:
                        return self.vault / rel
                # >=, not >: Windows' clock ticks every ~16 ms, so with stale_s=0 the gap can read as 0
                if attempt == 0 and time.monotonic() - self._built >= self.stale_s:
                    self._build()  # maybe the file is new: look again once, then give up
                else:
                    break
        return None

    def note(self, target: str, source: Path | None = None) -> Path | None:
        return self.resolve(target, NOTE_EXT, source)
