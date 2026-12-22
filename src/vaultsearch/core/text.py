"""Small text helpers shared by the CLI and the TUI."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator

import frontmatter

WORD_RE = re.compile(r"\w+", re.UNICODE)

# Japanese (and Chinese) text, which has no spaces between words
_HAN = "\u3005-\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f"  # with 々, 〆 and 〇
_HIRAGANA = "\u3041-\u3096\u309d-\u309f"
_KATAKANA = "\u30a1-\u30fa\u30fd-\u30ff\u31f0-\u31ff\uff66-\uff9f"
_LONG = "\u30fc"  # ー, which lengthens the vowel before it
_CJK = _HAN + _HIRAGANA + _KATAKANA + _LONG
_CJK_CHAR_RE = re.compile(f"[{_CJK}]")
_CJK_RUN_RE = re.compile(f"[{_CJK}\u3099\u309a]+")  # with the combining (han)dakuten
_CJK_WORD_RE = re.compile(f"[{_HAN}]{{2,}}|[{_KATAKANA}][{_KATAKANA}{_LONG}]+")
# A private-use character that notes don't contain. The tokenizer indexes it like a letter.
CJK_BREAK = "\ue000"

_WIKILINK_RE = re.compile(r"!?\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


def fold(word: str) -> str:
    """Lowercase and strip diacritics, as the FTS5 tokenizer does to the terms it indexes."""
    return "".join(c for c in unicodedata.normalize("NFKD", word.lower()) if not unicodedata.combining(c))


def _normalize_cjk(text: str) -> str:
    """Write kana and kanji one way: "か" + a combining mark is "が", and half-width "ｶ" is "カ"."""
    return _CJK_RUN_RE.sub(lambda m: unicodedata.normalize("NFKC", m.group()), text)


def _words(text: str) -> Iterator[str]:
    """The words of `text`. Those with Japanese also end at "_", which FTS5 takes for a separator:
    otherwise "東京_都市" would be indexed as if it contained "京都"."""
    for word in WORD_RE.findall(_normalize_cjk(text)):
        if _CJK_CHAR_RE.search(word):
            yield from filter(None, word.split("_"))
        else:
            yield word


def spell_out(word: str) -> str:
    """`word` with every Japanese character on its own: "Python入門" -> "Python 入 門"."""
    return " ".join(_CJK_CHAR_RE.sub(r" \g<0> ", word).split())


def cjk_index_text(text: str) -> str:
    """The words of `text` that contain Japanese, spelled out for the FTS index ("" if none).

    A phrase of single characters then matches a word of any length exactly. CJK_BREAK between
    words keeps a phrase from matching across punctuation or a line break.
    """
    if not _CJK_CHAR_RE.search(text):
        return ""
    return f" {CJK_BREAK} ".join(spell_out(w) for w in _words(text) if _CJK_CHAR_RE.search(w))


def split_query(query: str) -> tuple[list[str], list[str]]:
    """The words of `query` as (words without Japanese, words with it).

    Japanese isn't split into words, so a run like "日本語の勉強" is followed by the kanji and
    katakana words inside it ("日本語", "勉強"), which may be all that a note has. Only those of
    2+ characters: the 食 of "食べる" alone would match "食事". Latin parts ("Python入門") join the
    first list; bare numbers ("10月") don't, as they'd match any other number that starts so.
    """
    plain: list[str] = []
    japanese: list[str] = []
    for word in _words(query):
        if not _CJK_CHAR_RE.search(word):
            plain.append(word)
            continue
        japanese += [word, *_CJK_WORD_RE.findall(word)]
        plain += [w for w in _CJK_CHAR_RE.sub(" ", word).split() if not w.isdigit()]
    return plain, list(dict.fromkeys(japanese))


def ends_in_cjk(word: str) -> bool:
    return _CJK_CHAR_RE.match(word[-1:]) is not None


def query_words(query: str) -> list[str]:
    """Words worth highlighting in results (skips very short ones, except in Japanese)."""
    plain, japanese = split_query(query)
    return japanese + [w for w in plain if len(w) > 2]


def snippet(text: str, words: list[str], width: int = 320) -> str:
    """A one-line excerpt of `text`, centred near the first matching word."""
    flat = " ".join(text.split())
    if len(flat) <= width:
        return flat
    low = flat.lower()
    found = [low.find(w.lower()) for w in words if low.find(w.lower()) >= 0]
    pos = min(found) if found else 0
    start = max(0, pos - width // 3)
    end = min(len(flat), start + width)
    return ("…" if start else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


def _bold_link(m: re.Match) -> str:
    return f"**{m.group(2) or m.group(1)}**"


def preview_markdown(raw: str, wikilink: Callable[[re.Match], str] = _bold_link) -> str:
    """Make a note renderable by a plain Markdown viewer.

    Frontmatter becomes a line of tags. [[wikilinks]] and ![[embeds]] go through `wikilink`
    (group 1: the target, group 2: the alias, if any; the match starts with "!" for an embed),
    which by default sets them in bold.
    """
    try:
        post = frontmatter.loads(raw)
        body, meta = post.content, post.metadata
    except Exception:
        body, meta = raw, {}
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [t for t in re.split(r"[,\s]+", tags) if t]
    body = _WIKILINK_RE.sub(wikilink, body)
    head = ("`" + "`  `".join(f"#{str(t).lstrip('#')}" for t in tags) + "`\n\n") if tags else ""
    return head + body
