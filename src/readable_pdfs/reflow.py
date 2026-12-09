"""Step 3: turn the verbatim IR into a light-novel-shaped book structure. Pure, deterministic, no LLM.

Only layout changes here: sentences are never altered or dropped, only regrouped.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

import pysbd

from .schema import Block, Paper

MAX_SENTENCES = 2
MAX_WORDS = 60

TOKEN_RE = re.compile(r"\[\[(ref|fn):([^\]]+)\]\]")
MATH_RE = re.compile(r"\$[^$]+\$")
BOLD_RE = re.compile(r"\*\*[^*\n]{1,200}\*\*")
ITALIC_RE = re.compile(r"\*[^*\n]{1,200}\*")
MENTION_RE = re.compile(r"\b(Fig(?:ure)?s?\.?|Tables?)\s*(\d+)", re.IGNORECASE)

_segmenter = pysbd.Segmenter(language="en", clean=False)


# ---------------------------------------------------------------- inline text

def _protect(text: str) -> tuple[str, list[str]]:
    """Replace tokens / math / italics with private-use placeholders so the sentence splitter can't break them."""
    saved: list[str] = []

    def keep(m: re.Match) -> str:
        saved.append(m.group(0))
        return f"{len(saved) - 1}"

    for rx in (MATH_RE, TOKEN_RE, BOLD_RE, ITALIC_RE):
        text = rx.sub(keep, text)
    return text, saved


def _restore(text: str, saved: list[str]) -> str:
    # Nested placeholders (e.g. a token inside italics) need repeated passes.
    for _ in range(3):
        text = re.sub(r"(\d+)", lambda m: saved[int(m.group(1))], text)
    return text


def split_sentences(text: str) -> list[str]:
    protected, saved = _protect(text)
    sents: list[str] = []
    for s in (s.strip() for s in _segmenter.segment(protected)):
        if not s:
            continue
        # A "sentence" starting in lowercase follows an abbreviation the splitter misread ("spp.", "e.g.", "cf.").
        if sents and re.match(r"[a-z]", s):
            sents[-1] = f"{sents[-1]} {s}"
        else:
            sents.append(s)
    return [_restore(s, saved) for s in sents]


def group_sentences(sents: list[str], max_sentences: int = MAX_SENTENCES, max_words: int = MAX_WORDS) -> list[str]:
    groups: list[list[str]] = []
    words = 0
    for s in sents:
        n = len(s.split())
        if groups and len(groups[-1]) < max_sentences and words + n <= max_words:
            groups[-1].append(s)
            words += n
        else:
            groups.append([s])
            words = n
    return [" ".join(g) for g in groups]


def inline_html(text: str) -> str:
    """Escape and convert inline markup: *italic*, $math$, [[ref:..]], [[fn:..]]."""
    protected, saved = _protect(text)
    out = html.escape(protected, quote=False)

    def conv(piece: str) -> str:
        m = TOKEN_RE.fullmatch(piece)
        if m:
            kind, val = m.groups()
            if kind == "ref":
                first = re.split(r"[,\-–\s]", val)[0]
                return f'<sup class="cite"><a href="#ref-{html.escape(first)}">{html.escape(val)}</a></sup>'
            return f'<sup class="fnref"><a href="#fn-{_slug(val)}">{html.escape(val)}</a></sup>'
        if MATH_RE.fullmatch(piece):
            return f'<span class="math">\\({html.escape(piece[1:-1], quote=False)}\\)</span>'
        if BOLD_RE.fullmatch(piece):
            return f"<strong>{inline_html(piece[2:-2])}</strong>"
        if ITALIC_RE.fullmatch(piece):
            return f"<em>{inline_html(piece[1:-1])}</em>"
        return html.escape(piece, quote=False)

    return re.sub(r"(\d+)", lambda m: conv(saved[int(m.group(1))]), out)


def _slug(s: str) -> str:
    return "".join(c if c.isalnum() else f"x{ord(c):x}" for c in s)


# ---------------------------------------------------------------- book model

@dataclass
class Item:
    kind: str                     # p | scene | figure | table | equation
    html: str = ""
    block: Block | None = None
    src: str | None = None        # figure image path (relative to book html)


@dataclass
class Chapter:
    label: str                    # "Synopsis", "Prologue", "Chapter 1", "Afterword", ...
    title: str = ""
    anchor: str = ""
    items: list[Item] = field(default_factory=list)
    footnotes: list[Block] = field(default_factory=list)


@dataclass
class Book:
    paper: Paper
    chapters: list[Chapter]
    references: list[Block]
    loose_footnotes: list[Block]


def _figkey(kind: str, num: str) -> str:
    return ("table" if kind.lower().startswith("table") else "figure") + ":" + num


def build_book(paper: Paper, figure_src: dict[str, str] | None = None) -> Book:
    figure_src = figure_src or {}
    blocks = paper.blocks

    floats = {_figkey(b.type, b.id or str(i)): b for i, b in enumerate(blocks) if b.type in ("figure", "table")}
    placed: set[str] = set()
    references = [b for b in blocks if b.type == "reference"]
    footnotes = {b.id: b for b in blocks if b.type == "footnote"}
    used_fn: set[str] = set()

    heading_levels = sorted({b.level or 1 for b in blocks if b.type == "heading"})
    top = heading_levels[0] if heading_levels else 1

    chapters: list[Chapter] = []
    abstract = [b for b in blocks if b.type == "abstract"]
    if abstract:
        ch = Chapter("Synopsis", anchor="synopsis")
        for b in abstract:
            ch.items += [Item("p", inline_html(g)) for g in group_sentences(split_sentences(b.text or ""))]
        chapters.append(ch)

    chapter_no = 0
    current: Chapter | None = None

    def ensure_chapter() -> Chapter:
        nonlocal current
        if current is None:
            current = Chapter("Prologue", anchor="prologue")
            chapters.append(current)
        return current

    def place_float(key: str, ch: Chapter) -> None:
        if key in placed or key not in floats:
            return
        b = floats[key]
        placed.add(key)
        if b.type == "figure":
            ch.items.append(Item("figure", block=b, src=figure_src.get(key),
                                 html=inline_html(b.caption or "")))
        else:
            ch.items.append(Item("table", block=b, src=figure_src.get(key),
                                 html=inline_html(b.caption or "")))

    def attach_footnotes(text: str, ch: Chapter) -> None:
        for kind, val in TOKEN_RE.findall(text):
            if kind == "fn" and val in footnotes and val not in used_fn:
                used_fn.add(val)
                ch.footnotes.append(footnotes[val])

    for b in blocks:
        if b.type == "heading":
            if (b.level or 1) <= top:
                chapter_no += 1
                current = Chapter(f"Chapter {chapter_no}", inline_html(b.text or ""), anchor=f"ch{chapter_no}")
                chapters.append(current)
            else:
                ensure_chapter().items.append(Item("scene", inline_html(b.text or "")))
        elif b.type == "paragraph":
            ch = ensure_chapter()
            for g in group_sentences(split_sentences(b.text or "")):
                ch.items.append(Item("p", inline_html(g)))
                attach_footnotes(g, ch)
                for kind, num in MENTION_RE.findall(g):
                    place_float(_figkey(kind, num), ch)
        elif b.type == "equation":
            ensure_chapter().items.append(Item("equation", block=b, html=html.escape(b.latex or "", quote=False)))
        elif b.type in ("figure", "table"):
            # Not mentioned before this point: keep it at its original position.
            place_float(_figkey(b.type, b.id or str(blocks.index(b))), ensure_chapter())
        elif b.type == "acknowledgments":
            ch = Chapter("Afterword", "Acknowledgments", anchor="afterword")
            ch.items += [Item("p", inline_html(g)) for g in group_sentences(split_sentences(b.text or ""))]
            chapters.append(ch)
            current = ch

    loose = [f for k, f in footnotes.items() if k not in used_fn]
    return Book(paper=paper, chapters=chapters, references=references, loose_footnotes=loose)
