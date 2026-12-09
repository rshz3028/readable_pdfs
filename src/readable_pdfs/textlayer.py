"""Alternative step 2: build the IR straight from the PDF's embedded text layer, with no LLM.

Works for born-digital papers (most journal PDFs). Scanned PDFs have no text layer and still need Claude.
Everything is decided from typography and position, so the rules apply to any paper:

- body font      = the (font, size) holding the most characters; it defines "normal" text
- cover pages    = pages whose fonts do not occur on body pages (repository cover sheets etc.) -> excluded
- headers/footers= text in the top/bottom margin band -> excluded
- figures        = clusters of images and vector drawings (+ their short labels); paired with "Figure N" captions
- boxes          = shaded backgrounds that contain text paragraphs ("Box 1 | ...") -> moved before the next heading
- side notes     = narrow blocks in the outer margin (glossary terms) -> footnotes linked to the term's first use
- reading order  = recursive XY-cut, columns first
- superscripts   = citation numbers -> [[ref:..]], symbols -> [[fn:..]], isotopes -> Unicode superscripts
- hyphenation    = soft hyphens (U+00AD) at line ends are dropped, real hyphens are kept
- references     = the sequentially numbered list in the small font after the body
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

from .schema import Block, Excluded, Meta, Paper

SUP_MAP = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")
SUB_MAP = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
SUP_BACK = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
CAPTION_RE = re.compile(r"^\s*(Figure|Fig\.?|Table)\s*(\d+[A-Za-z]?)\b", re.I)
BOX_RE = re.compile(r"^\s*Box\s*(\d+)\b", re.I)
REF_START_RE = re.compile(r"^\s*\[?(\d{1,3})[.\]]?[\s\t]")
BACK_MATTER = re.compile(r"^(acknowledge?ments?|competing (financial )?interests?( statement)?|funding|author contributions|"
                         r"further information|data availability|supplementary information|conflicts? of interest)\b", re.I)
REFS_HEADING = re.compile(r"^(references( and notes)?|literature cited|bibliography|notes)\s*$", re.I)
ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii", "xiv", "xv",
         "xvi", "xvii", "xviii", "xix", "xx"]


# ---------------------------------------------------------------- low-level text model

@dataclass
class Span:
    text: str
    size: float
    font: str
    flags: int
    bbox: tuple

    @property
    def bold(self) -> bool:
        return bool(self.flags & 16) or bool(re.search(r"bold|black|heavy|semibold", self.font, re.I))

    @property
    def italic(self) -> bool:
        return bool(self.flags & 2) or bool(re.search(r"italic|oblique|-it\b|it$", self.font, re.I))


@dataclass
class Line:
    page: int
    block: int
    spans: list[Span]
    bbox: tuple
    role: str = ""                 # assigned later
    sup: list[bool] = field(default_factory=list)
    sub: list[bool] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def size(self) -> float:      # dominant size (by chars)
        c = Counter()
        for s, sp in zip(self.spans, self.sup):
            if not sp:
                c[round(s.size, 1)] += len(s.text.strip())
        return c.most_common(1)[0][0] if c else round(self.spans[0].size, 1)

    @property
    def x0(self): return self.bbox[0]
    @property
    def y0(self): return self.bbox[1]
    @property
    def x1(self): return self.bbox[2]
    @property
    def y1(self): return self.bbox[3]


def _norm(t: str) -> str:
    t = t.replace("\u2011", "-").replace("\t", " ").replace("\u2002", " ").replace("\u2003", " ")
    return t.replace("\xa0", " ").replace("\u2009", " ").replace("\u200a", " ").replace("\ufffe", "\xad").replace("\r", " ").replace("\n", " ")


def _read_lines(page: pymupdf.Page, pno: int) -> list[Line]:
    """Lines of the page; lines of one block that share a baseline are merged (e.g. '12.' + reference text)."""
    out: list[Line] = []
    d = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    for bi, b in enumerate(d["blocks"]):
        rows: list[Line] = []
        for l in b.get("lines", []):
            spans = [Span(_norm(s["text"]), s["size"], s["font"], s["flags"], tuple(s["bbox"]))
                     for s in l["spans"] if s["text"]]
            if not spans or not "".join(s.text for s in spans).strip():
                continue
            if l["dir"][0] < 0.9:          # rotated text (axis labels) -> keep as its own line
                rows.append(Line(pno, bi, spans, tuple(l["bbox"])))
                continue
            bb = tuple(l["bbox"])
            if rows and abs(rows[-1].y1 - bb[3]) < 2.5 and bb[0] >= rows[-1].x1 - 1 and bb[0] - rows[-1].x1 < 20:
                r = rows[-1]
                r.spans += spans
                r.bbox = (min(r.x0, bb[0]), min(r.y0, bb[1]), max(r.x1, bb[2]), max(r.y1, bb[3]))
            else:
                rows.append(Line(pno, bi, spans, bb))
        out += rows
    out.sort(key=lambda l: (round(l.y1), l.x0))
    merged: list[Line] = []
    for ln in out:
        m = merged[-1] if merged else None
        if m and m.block != ln.block and abs(m.y1 - ln.y1) < 1.5 and 0 <= ln.x0 - m.x1 < 0.5 * ln.spans[0].size \
                and abs(m.spans[-1].size - ln.spans[0].size) < 1:
            gap_space = [Span(" ", ln.spans[0].size, ln.spans[0].font, 0, ln.spans[0].bbox)] \
                if not m.text.endswith(" ") and not ln.text.startswith(" ") else []
            m.spans += gap_space + ln.spans
            m.bbox = _union(m.bbox, ln.bbox)
        else:
            merged.append(ln)
    for ln in merged:
        _mark_scripts(ln)
    return merged


def _mark_scripts(ln: Line) -> None:
    main = max((s.size for s in ln.spans if s.text.strip()), default=ln.spans[0].size)
    base = statistics.median([s.bbox[3] for s in ln.spans if abs(s.size - main) < 0.3] or [ln.y1])
    ln.sup, ln.sub = [], []
    for s in ln.spans:
        small = s.size < 0.72 * main
        is_sup = bool(s.flags & 1) or (small and s.bbox[3] < base - 0.3 * main)
        is_sub = small and not is_sup and s.bbox[3] > base + 0.1 * main
        ln.sup.append(is_sup)
        ln.sub.append(is_sub)


# ---------------------------------------------------------------- inline markup

def _sup_markup(text: str, prev: str, nxt: str) -> str:
    t = text.strip()
    if not t:
        return text
    if re.fullmatch(r"[\d,–\-\s]+", t):
        if prev and not prev[-1].isspace() and not (nxt[:1].isalnum()):
            val = re.sub(r"\s+", "", t).replace("–", "-")
            return f"[[ref:{val}]]"
        return t.translate(SUP_MAP)                      # isotope (13C), exponent (m2)
    if re.fullmatch(r"[*†‡§¶#a-z]{1,2}", t) and prev and not prev[-1].isspace():
        return f"[[fn:{t}]]"
    return t.translate(SUP_MAP)


def runs_to_markup(runs: list[tuple[str, str]]) -> str:
    """runs: (text, style) with style in {'', 'i', 'b', 'sup', 'sub'} -> IR inline markup."""
    out: list[str] = []
    i = 0
    while i < len(runs):
        text, style = runs[i]
        if style in ("sup", "sub"):
            prev = "".join(out)
            nxt = runs[i + 1][0] if i + 1 < len(runs) else ""
            out.append(_sup_markup(text, prev, nxt) if style == "sup" else text.strip().translate(SUB_MAP))
            i += 1
            continue
        j = i
        buf = ""
        while j < len(runs) and runs[j][1] == style:
            buf += runs[j][0]
            j += 1
        if style in ("i", "b") and sum(c.isalnum() for c in buf) >= (2 if style == "i" else 1):
            lead = buf[:len(buf) - len(buf.lstrip())]
            trail = buf[len(buf.rstrip()):]
            core = buf.strip().replace("*", "∗")
            mark = "*" if style == "i" else "**"
            out.append(f"{lead}{mark}{core}{mark}{trail}")
        else:
            out.append(buf)
        i = j
    s = "".join(out)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\*\*?\s*\*\*?", lambda m: m.group(0) if m.group(0).strip("* ") else " ", s) if "* *" in s else s
    return s.strip()


def line_runs(ln: Line, bold: bool = False) -> list[tuple[str, str]]:
    runs = []
    for s, sp, sb in zip(ln.spans, ln.sup, ln.sub):
        if sp:
            runs.append((s.text, "sup"))
        elif sb:
            runs.append((s.text, "sub"))
        elif s.italic:
            runs.append((s.text, "i"))
        elif bold and s.bold:
            runs.append((s.text, "b"))
        else:
            runs.append((s.text, ""))
    return runs


def join_lines(lines: list[Line], bold: bool = False, keep_hyphen=None) -> list[tuple[str, str]]:
    """Concatenate lines into runs, undoing line-break hyphenation.

    keep_hyphen(left_word, right_word) decides whether a plain '-' at a line end is a real hyphen
    (default: keep it). Soft hyphens (U+00AD) are always removed.
    """
    runs: list[tuple[str, str]] = []
    for ln in lines:
        r = line_runs(ln, bold)
        if runs:
            # find the last textual run
            k = len(runs) - 1
            while k > 0 and runs[k][1] in ("sup", "sub") and not runs[k][0].strip():
                k -= 1
            t, st = runs[k]
            stripped = t.rstrip(" ")
            if stripped.endswith("\xad"):
                runs[k] = (stripped[:-1], st)
            elif stripped.endswith("-") and stripped == t and r and r[0][0][:1].islower():
                left = re.findall(r"[\w-]+$", stripped[:-1])
                right = re.findall(r"^[\w-]+", r[0][0])
                if keep_hyphen is not None and left and right and not keep_hyphen(left[0], right[0]):
                    runs[k] = (stripped[:-1], st)      # line-break hyphen
            elif stripped.endswith(("-", "–", "/")) and stripped == t and runs[k][1] not in ("sup",):
                pass                                   # real hyphen / dash at line end: join without space
            elif not t.endswith(" ") and not stripped.endswith("@"):
                runs.append((" ", ""))
        runs += r
    return [(t.replace("\xad", ""), st) for t, st in runs]


# ---------------------------------------------------------------- geometry helpers

def _union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _grow(r, d):
    return (r[0] - d, r[1] - d, r[2] + d, r[3] + d)


def _hits(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _inside(inner, outer, tol=2.0) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def _area(r):
    return max(0, r[2] - r[0]) * max(0, r[3] - r[1])


def _cluster(rects: list[tuple], gap: float) -> list[tuple]:
    rects = list(rects)
    changed = True
    while changed:
        changed = False
        out: list[tuple] = []
        for r in rects:
            for k, o in enumerate(out):
                if _hits(_grow(r, gap), o):
                    out[k] = _union(o, r)
                    changed = True
                    break
            else:
                out.append(r)
        rects = out
    return rects


def xy_cut(lines: list[Line], min_vgap: float = 4.0, min_hgap: float = 6.0) -> list[Line]:
    """Reading order: split into columns where possible, else into horizontal bands, recursively."""
    if len(lines) <= 1:
        return list(lines)
    for axis in ("x", "y"):
        lo, hi = (0, 2) if axis == "x" else (1, 3)
        iv = sorted(lines, key=lambda l: l.bbox[lo])
        groups, cur, reach = [], [iv[0]], iv[0].bbox[hi]
        for ln in iv[1:]:
            if ln.bbox[lo] - reach >= (min_vgap if axis == "x" else min_hgap):
                groups.append(cur)
                cur = []
            cur.append(ln)
            reach = max(reach, ln.bbox[hi])
        groups.append(cur)
        if len(groups) > 1:
            return [l for g in groups for l in xy_cut(g, min_vgap, min_hgap)]
    return sorted(lines, key=lambda l: (round(l.y0), l.x0))


# ---------------------------------------------------------------- the extractor

@dataclass
class _Float:
    kind: str            # figure | box | sidenote | footnote
    page: int
    y: float
    blocks: list[Block]
    plain: str = ""


class TextLayerExtractor:
    def __init__(self, pdf_path, model_sizes: dict[int, list[int]] | None = None):
        self.doc = pymupdf.open(str(pdf_path))
        self.model_sizes = model_sizes or {}
        self.pages = [_read_lines(p, i + 1) for i, p in enumerate(self.doc)]
        self.excluded: list[Excluded] = []
        self.warnings: list[str] = []

    # -- document-level statistics
    def _stats(self):
        c = Counter()
        for lines in self.pages:
            for ln in lines:
                for s, sp in zip(ln.spans, ln.sup):
                    if not sp:
                        c[(s.font, round(s.size, 1))] += len(s.text.strip())
        if not c:
            raise ValueError("This PDF has no text layer (scanned?). Use the Claude engine: set ANTHROPIC_API_KEY "
                             "or transcribe it in a Claude Code session.")
        (self.body_font, self.body_size), _ = c.most_common(1)[0]
        fam = lambda f: re.split(r"[-,+]", f)[0]  # noqa: E731
        body_pages = [i for i, lines in enumerate(self.pages)
                      if sum(len(s.text) for ln in lines for s in ln.spans if s.font == self.body_font) > 100]
        fams = {fam(s.font) for i in body_pages for ln in self.pages[i] for s in ln.spans}
        self.article = []
        for i, lines in enumerate(self.pages):
            tot = sum(len(s.text) for ln in lines for s in ln.spans) or 1
            ok = sum(len(s.text) for ln in lines for s in ln.spans if fam(s.font) in fams) / tot
            self.article.append(i in body_pages or (ok > 0.5 and tot > 1))
        body_x0 = [ln.x0 for lines in self.pages for ln in lines
                   if abs(ln.size - self.body_size) < 0.3 and len(ln.text) > 30]
        self.body_left = sorted(body_x0)[len(body_x0) // 20] if body_x0 else 0
        self.first = next(i for i, a in enumerate(self.article) if a)
        self.soft_breaks = sum(1 for lines in self.pages for ln in lines if ln.text.rstrip().endswith("\xad"))
        self.vocab = Counter(w.lower() for lines in self.pages for ln in lines
                             for w in re.findall(r"\w+(?:-\w+)*", ln.text.replace("\xad", "")))

    def _jl(self, lines: list[Line], bold: bool = False):
        return join_lines(lines, bold, self._keep_hyphen)

    def _keep_hyphen(self, left: str, right: str) -> bool:
        """Is a plain '-' at a line end a real hyphen (True) or a word break (False)?"""
        if self.soft_breaks >= 5:          # this PDF marks word breaks with soft hyphens: '-' is real
            return True
        joined, hyph = (left + right).lower(), f"{left}-{right}".lower()
        if self.vocab[hyph] > self.vocab[joined]:
            return True
        if self.vocab[joined]:
            return False
        return left[:1].isupper() or left[-1:].isdigit() or right[:1].isdigit()

    def is_body(self, ln: Line) -> bool:
        return abs(ln.size - self.body_size) <= 0.6

    # -- per page: classify every line
    def _page(self, i: int, page: pymupdf.Page, lines: list[Line]) -> tuple[list[Line], list[_Float]]:
        W, H = page.rect.width, page.rect.height
        pno = i + 1
        floats: list[_Float] = []

        if not self.article[i]:
            txt = " ".join(ln.text for ln in lines).strip()
            if txt:
                self.excluded.append(Excluded(page=pno, text=txt[:300] + (" ..." if len(txt) > 300 else ""),
                                              reason="not part of the article (cover sheet / other document)"))
            return [], []

        # header / footer bands
        rest = []
        for ln in lines:
            if (ln.y1 < 0.075 * H or ln.y0 > 0.93 * H) and not self.is_body(ln) or ln.y1 < 0.055 * H or ln.y0 > 0.96 * H:
                self.excluded.append(Excluded(page=pno, text=ln.text.strip(), reason="running head / footer"))
            else:
                rest.append(ln)
        lines = rest

        # shaded boxes: filled backgrounds that contain several text lines
        drawings = page.get_drawings()
        boxes = []
        for d in drawings:
            r = tuple(d["rect"])
            if d.get("fill") and _area(r) > 0.03 * W * H and r[2] - r[0] < 0.97 * W and r[1] > 0.04 * H:
                inside = [ln for ln in lines if _inside(ln.bbox, r)]
                if sum(len(ln.text) for ln in inside) > 200:
                    boxes.append(r)

        # figure regions: images + drawings, minus page furniture and box backgrounds
        rects = [tuple(im["bbox"]) for im in page.get_image_info()]
        for d in drawings:
            r = tuple(d["rect"])
            if any(abs(r[0] - b[0]) < 1 and abs(r[1] - b[1]) < 1 and abs(r[2] - b[2]) < 1 for b in boxes):
                continue
            rects.append(r)
        rects = [r for r in rects if _area(r) > 0 and r[2] - r[0] < 0.97 * W and r[3] > 0.06 * H and r[1] < 0.95 * H
                 and not (r[3] - r[1] < 2 and r[2] - r[0] > 0.25 * W)]        # rules under captions
        regions = [r for r in _cluster(rects, 6) if _area(r) > 0.012 * W * H and r[2] - r[0] > 25 and r[3] - r[1] > 25]
        # a region that is mostly running text is not a figure (e.g. a framed table of text) -> keep text
        has_img = [tuple(im["bbox"]) for im in page.get_image_info() if _area(tuple(im["bbox"])) > 400]
        regions = [r for r in regions
                   if sum(len(ln.text) for ln in lines if _hits(ln.bbox, r) and len(ln.text.split()) > 7) < 200]

        captions: list[list[Line]] = []
        cap_ids = set()
        by_block: dict[int, list[Line]] = {}
        for ln in lines:
            by_block.setdefault(ln.block, []).append(ln)
        for bid, bl in by_block.items():
            if CAPTION_RE.match(bl[0].text) and not any(_inside(bl[0].bbox, b) for b in boxes):
                captions.append(bl)
                cap_ids.add(bid)
        # captions may continue in the next block straight below
        for cap in captions:
            last = cap[-1]
            for bid, bl in by_block.items():
                if bid in cap_ids or bl[0] in cap:
                    continue
                if abs(bl[0].x0 - cap[0].x0) < 4 and 0 <= bl[0].y0 - last.y1 < last.y1 - last.y0 + 2 \
                        and abs(bl[0].size - cap[0].size) < 0.3:
                    cap += bl
                    cap_ids.add(bid)
                    last = cap[-1]
        cap_lines = {id(l) for c in captions for l in c}

        # grow regions with their labels (short non-body lines next to / inside the graphic)
        long_blocks = {ln.block for ln in lines if len(ln.text.split()) > 6}

        def label(ln):
            return id(ln) not in cap_lines and (not self.is_body(ln) or len(ln.text.split()) <= 3) \
                and len(ln.text.split()) <= 6 and ln.block not in long_blocks
        for _ in range(3):
            grown = []
            for r in regions:
                for ln in lines:
                    if label(ln) and _hits(_grow(r, 10), ln.bbox) or _inside(ln.bbox, r, 1):
                        if id(ln) not in cap_lines:
                            r = _union(r, ln.bbox)
                grown.append(r)
            regions = _cluster(grown, 4)
        # mostly-text frames and small image-less decorations are not figures
        regions = [r for r in regions
                   if sum(_area(ln.bbox) for ln in lines if _inside(ln.bbox, r) and id(ln) not in cap_lines)
                   < 0.35 * _area(r)
                   and (any(_hits(r, im) for im in has_img) or _area(r) > 0.04 * W * H)]
        in_fig = {id(ln) for ln in lines for r in regions if _inside(ln.bbox, r, 1) and id(ln) not in cap_lines}

        # pair captions with regions
        used = set()
        fig_blocks: list[tuple[float, Block, tuple | None]] = []
        for cap in captions:
            m = CAPTION_RE.match(cap[0].text)
            kind = "table" if m.group(1).lower().startswith("tab") else "figure"
            cb = (min(l.x0 for l in cap), cap[0].y0, max(l.x1 for l in cap), cap[-1].y1)
            best, bd = None, 1e9
            for k, r in enumerate(regions):
                if k in used or any(_inside(r, b) for b in boxes):
                    continue
                if r[0] > cb[2] or r[2] < cb[0]:
                    dist = 200 + min(abs(r[1] - cb[3]), abs(cb[1] - r[3]))
                else:
                    dist = max(0, cb[1] - r[3]) if r[3] <= cb[1] + 5 else max(0, r[1] - cb[3]) + 50
                if dist < bd:
                    best, bd = k, dist
            if best is not None:
                used.add(best)
            text = runs_to_markup(self._jl(cap, bold=True))
            fig_blocks.append((cb[1], Block(type=kind, page=pno, id=m.group(2), caption=text,
                                            bbox=self._px(pno, regions[best], page) if best is not None else None),
                               regions[best] if best is not None else None))
        for k, r in enumerate(regions):
            if k not in used and not any(_inside(r, b) for b in boxes):
                fig_blocks.append((r[1], Block(type="figure", page=pno, id=f"p{pno}.{k + 1}", caption="",
                                               bbox=self._px(pno, r, page)), r))
        for y, b, r in fig_blocks:
            floats.append(_Float("figure", pno, y, [b]))
        for ln in lines:
            if id(ln) in in_fig:
                ln.role = "figtext"
        figtext = [ln.text.strip() for ln in lines if ln.role == "figtext"]
        if figtext:
            self.excluded.append(Excluded(page=pno, text=" · ".join(figtext), reason="text inside figure graphics"))
        for ln in lines:
            if id(ln) in cap_lines:
                ln.role = "caption"

        # boxes -> heading + paragraphs (+ figures inside)
        for b in boxes:
            bl = [ln for ln in lines if _inside(ln.bbox, b) and not ln.role]
            for ln in bl:
                ln.role = "box"
            if not bl:
                continue
            ordered = xy_cut(bl)
            title_lines = [ordered[0]] if BOX_RE.match(ordered[0].text) else []
            title = runs_to_markup(self._jl(title_lines)) if title_lines else "Box"
            blocks = [Block(type="heading", page=pno, level=9, text=title.replace("**", ""))]
            for para in self._paragraphs([ln for ln in ordered if ln not in title_lines]):
                blocks.append(Block(type="paragraph", page=pno, text=runs_to_markup(self._jl(para))))
            m = BOX_RE.match(title)
            label_ = f"Box {m.group(1)}" if m else "Box"
            for k, r in enumerate(regions):
                if _inside(r, b, 3) and k not in used:
                    blocks.append(Block(type="figure", page=pno, id=label_, caption=f"{label_} (figure)",
                                        bbox=self._px(pno, r, page)))
            floats.append(_Float("box", pno, b[1], blocks))

        # outer-margin side notes (glossary)
        side_blocks: dict[int, list[Line]] = {}
        for ln in lines:
            if not ln.role:
                side_blocks.setdefault(ln.block, []).append(ln)
        side_blocks = {bid: bl for bid, bl in side_blocks.items()
                       if all(l.x1 < self.body_left - 4 for l in bl) and self.body_left > 0.15 * W
                       and not REF_START_RE.match(bl[0].text)
                       and not any(_hits(_grow(r, 15), l.bbox) for r in regions for l in bl)}
        for bid, bl in side_blocks.items():
            for ln in bl:
                ln.role = "side"
            plain = runs_to_markup(self._jl(bl)).replace("*", "")
            plain = re.sub(r"^([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", lambda m: m.group(1).translate(SUP_BACK) + " ", plain)
            floats.append(_Float("sidenote", pno, bl[0].y0, [self._sidenote(bl, pno)], plain=plain))

        flow = [ln for ln in lines if not ln.role]
        return xy_cut(flow), floats

    def _sidenote(self, bl: list[Line], pno: int) -> Block:
        first, rest = bl[0], bl[1:]
        distinct = rest and (first.size > rest[0].size + 0.2 or first.spans[0].font != rest[0].spans[0].font
                             or first.spans[0].bold != rest[0].spans[0].bold)
        if distinct:
            term = first.text.strip()
            return Block(type="footnote", page=pno, id=term,
                         text=f"*{term}*: " + runs_to_markup(self._jl(rest)))
        return Block(type="footnote", page=pno, id="", text=runs_to_markup(self._jl(bl)))

    def _px(self, pno, r, page) -> list[float]:
        mw, mh = self.model_sizes.get(pno, [page.rect.width, page.rect.height])
        sx, sy = mw / page.rect.width, mh / page.rect.height
        return [round(r[0] * sx), round(r[1] * sy), round(r[2] * sx), round(r[3] * sy)]

    def _paragraphs(self, lines: list[Line]) -> list[list[Line]]:
        """Split ordered lines into paragraphs: first-line indent or a vertical gap starts a new one."""
        paras: list[list[Line]] = []
        col_left = None
        prev = None
        for ln in lines:
            new_col = prev is None or ln.page != prev.page or ln.y0 < prev.y0 - 2 or abs(ln.x0 - prev.x0) > 40
            if new_col:
                same_col = [l.x0 for l in lines if l.page == ln.page and abs(l.x0 - ln.x0) < 40]
                col_left = min(same_col)
            indent = ln.x0 - col_left > 0.6 * ln.size
            gap = (not new_col) and ln.y0 - prev.y1 > 0.55 * ln.size
            head = self._is_heading_line(ln)
            into_head = prev is not None and head and not self._is_heading_line(prev)
            out_of_head = prev is not None and self._is_heading_line(prev) and (
                not (ln.spans[0].bold and ln.spans[0].text.strip())
                or ln.spans[0].font != prev.spans[-1].font or abs(ln.size - prev.size) > 0.15)
            size_change = prev is not None and abs(ln.size - prev.size) > 0.5
            if not paras or indent or gap or into_head or out_of_head or size_change:
                paras.append([ln])
            elif new_col and prev is not None and re.search(r"[.!?:]['’”)]?\s*$", prev.text) and \
                    self._is_heading_line(ln):
                paras.append([ln])
            else:
                paras[-1].append(ln)
            prev = ln
        return paras

    def _is_heading_line(self, ln: Line) -> bool:
        t = ln.text.strip()
        return bool(t) and all(s.bold for s in ln.spans if s.text.strip()) and len(t.split()) <= 15

    # -- whole document
    def extract(self) -> Paper:
        self._stats()
        flow: list[Line] = []
        floats: list[_Float] = []
        page_start: dict[int, int] = {}
        for i, page in enumerate(self.doc):
            fl, ft = self._page(i, page, self.pages[i])
            page_start[i + 1] = len(flow)
            flow += fl
            floats += ft

        meta, flow = self._meta(flow, floats)
        blocks, refs, back = self._structure(flow)

        # side notes: link glossary terms to their first use in the text
        notes = [b for f in floats if f.kind == "sidenote" for b in f.blocks]
        for n, b in enumerate(notes):
            term = b.id or ""
            b.id = ROMAN[n] if n < len(ROMAN) else f"n{n + 1}"
            if term:
                self._link_term(blocks, term, b.id, b.page)

        # figures go in at the start of their page's text (reflow moves them to their first mention);
        # boxes go just before the next heading after their page starts, so they never split a paragraph.
        out: list[Block] = []
        figs = sorted((f for f in floats if f.kind == "figure"), key=lambda f: (f.page, f.y))
        boxes = sorted((f for f in floats if f.kind == "box"), key=lambda f: (f.page, f.y))
        pending_boxes: list[_Float] = []
        for b in blocks:
            while figs and figs[0].page <= b.page:
                out += figs.pop(0).blocks
            while boxes and boxes[0].page <= b.page:
                pending_boxes.append(boxes.pop(0))
            if b.type == "heading" and pending_boxes:
                for bx in pending_boxes:
                    out += bx.blocks
                pending_boxes = []
            out.append(b)
        for bx in pending_boxes + boxes:
            out += bx.blocks
        for f in figs:
            out += f.blocks
        # box headings sit one level below the lowest section level
        levels = [b.level for b in out if b.type == "heading" and b.level != 9]
        for b in out:
            if b.type == "heading" and b.level == 9:
                b.level = max(levels or [1]) + (0 if len(set(levels)) > 1 else 1)
        out += notes + refs + back
        return Paper(meta=meta, blocks=out, excluded=self.excluded,
                     page_sizes={k: v for k, v in self.model_sizes.items()})

    def _link_term(self, blocks: list[Block], term: str, fid: str, page: int) -> None:
        words = [re.escape(w) for w in re.split(r"[\s\-\u2011]+", term.strip()) if w]
        rx = re.compile(r"(?<![\w*])" + r"[\s\-\u2011]+".join(words) + r"s?(?![\w])", re.I)
        order = sorted(blocks, key=lambda b: (abs(b.page - page) > 1, b.page < page - 1))
        for b in order:
            if b.type != "paragraph" or not b.text:
                continue
            m = rx.search(b.text)
            if m:
                end = m.end()
                b.text = b.text[:end] + f"[[fn:{fid}]]" + b.text[end:]
                return

    def _meta(self, flow: list[Line], floats) -> tuple[Meta, list[Line]]:
        first = self.first + 1
        fp = [ln for ln in flow if ln.page == first]
        md = self.doc.metadata or {}
        title_lines: list[Line] = []
        if fp:
            big = max(ln.size for ln in fp)
            if big >= 1.4 * self.body_size:
                title_lines = [ln for ln in fp if abs(ln.size - big) < 0.5]
        title = " ".join(ln.text.strip() for ln in sorted(title_lines, key=lambda l: l.y0)) or md.get("title") or "Untitled"
        title = re.sub(r"\s+", " ", title.replace("\xad", ""))
        used = {id(l) for l in title_lines}
        authors: list[str] = []
        if title_lines:
            ty = max(l.y1 for l in title_lines)
            cand = [ln for ln in fp if id(ln) not in used and 0 <= ln.y0 - ty < 60 and not self.is_body(ln)
                    and not ln.text.strip().lower().startswith("abstract")]
            if cand:
                blk = cand[0].block
                al = [ln for ln in cand if ln.block == blk]
                used |= {id(l) for l in al}
                txt = " ".join("".join(s.text for s, sp in zip(l.spans, l.sup) if not sp) for l in al)
                authors = [a.strip() for a in re.split(r",\s*|\s+and\s+|\s*&\s*", txt) if a.strip()]
        if title_lines:   # journal banners printed above the title
            top = min(l.y0 for l in title_lines)
            for ln in fp:
                if ln.y1 <= top and id(ln) not in used:
                    used.add(id(ln))
                    self.excluded.append(Excluded(page=first, text=ln.text.strip(), reason="journal banner above title"))
        flow = [ln for ln in flow if id(ln) not in used]

        # side notes on the first page are affiliations / correspondence, not glossary
        aff: list[str] = []
        for f in [f for f in floats if f.kind == "sidenote" and f.page == first]:
            floats.remove(f)
            for b in f.blocks:
                for part in [f.plain]:
                    part = re.sub(r"\s*(doi:\s*\S+|Published online.*)$", "", part.strip())
                    if part:
                        aff.append(part)
        alltext = " ".join(ln.text for ln in self.pages[self.first]) + " " + (md.get("subject") or "")
        doi = re.search(r"\b(10\.\d{4,9}/[^\s;,)]+)", alltext)
        date = re.search(r"(Published online|Received|Accepted|Published)[:\s]+(\d{1,2} \w+ \d{4})", alltext)
        year = re.search(r"\b(19|20)\d{2}\b", (date.group(0) if date else "") + " " + (md.get("subject") or "")
                         + " " + (md.get("creationDate") or "")[2:6])
        journal = (md.get("subject") or "").split(",")[0].strip() or None
        meta = Meta(title=title, authors=authors, affiliations=aff, journal=journal,
                    year=year.group(0) if year else None, doi=doi.group(1).rstrip(".") if doi else None,
                    dates=re.sub(r"\s+", " ", date.group(0)) if date else None)
        return meta, flow

    def _structure(self, flow: list[Line]) -> tuple[list[Block], list[Block], list[Block]]:
        blocks: list[Block] = []
        refs: list[Block] = []
        back: list[Block] = []
        mode = "body"            # body | refs | back
        ref_lines: list[tuple[str, int, list[Line]]] = []
        expect = 1
        back_kind = None

        paras = self._paragraphs(flow)
        # Paragraph splitting by indent does not apply inside the reference list; handle refs line by line.
        for para in paras:
            text0 = para[0].text.strip()
            small = para[0].size < 0.9 * self.body_size

            if mode != "refs" and REFS_HEADING.match(text0) and self._is_heading_line(para[0]):
                mode = "refs"
                expect = 1
                para = para[1:]
                if not para:
                    continue
            if mode == "body" and small and REF_START_RE.match(text0) and int(REF_START_RE.match(text0).group(1)) == 1:
                mode = "refs"
                expect = 1
            if mode in ("refs", "back") and self._is_heading_line(para[0]) and BACK_MATTER.match(text0):
                mode = "back"
                back_kind = "ack" if text0.lower().startswith("acknowledg") else "other"
                head = para[0]
                rest = para[1:]
                if back_kind == "other":
                    back.append(Block(type="heading", page=head.page, level=2, text=text0[:1] + text0[1:].lower()
                                      if text0.isupper() else text0))
                if rest:
                    back.append(Block(type="acknowledgments" if back_kind == "ack" else "paragraph",
                                      page=rest[0].page, text=runs_to_markup(self._jl(rest))))
                continue
            if mode == "refs":
                for ln in para:
                    m = REF_START_RE.match(ln.text)
                    if m and int(m.group(1)) == expect:
                        ref_lines.append((m.group(1), ln.page, [ln]))
                        expect += 1
                    elif ref_lines:
                        ref_lines[-1][2].append(ln)
                    else:
                        self.warnings.append(f"p{ln.page}: unplaced line before first reference: {ln.text[:60]}")
                continue
            if mode == "back":
                if back and back[-1].type in ("paragraph", "acknowledgments") \
                        and not re.search(r"[.!?]['’”)]?$", back[-1].text or ""):
                    back[-1].text = _join_text(back[-1].text, runs_to_markup(self._jl(para)))
                else:
                    back.append(Block(type="acknowledgments" if back_kind == "ack" and not back else "paragraph",
                                      page=para[0].page, text=runs_to_markup(self._jl(para))))
                continue

            # body
            if text0.lower().startswith("abstract") and not any(b.type == "abstract" for b in blocks):
                t = runs_to_markup(self._jl(para))
                t = re.sub(r"^\**abstract\**\s*[|:.—–-]?\s*", "", t, flags=re.I)
                blocks.append(Block(type="abstract", page=para[0].page, text=t))
                continue
            if self._is_heading_line(para[0]) and len(para) <= 3 and all(self._is_heading_line(l) for l in para):
                italic = para[0].spans[0].italic
                head = re.sub(r"\s+", " ", " ".join(l.text.strip() for l in para).replace("\xad", ""))
                blocks.append(Block(type="heading", page=para[0].page, level=2 if italic else 1,
                                    text=head.rstrip(".") if italic else head))
                continue
            runs = self._jl(para)
            # run-in heading: leading bold (or bold-italic) text ending in a period
            lead = ""
            k = 0
            first_spans = [s for l in para for s in l.spans]
            while k < len(first_spans) and (first_spans[k].bold or not first_spans[k].text.strip()):
                lead += first_spans[k].text
                k += 1
            lead = lead.replace("\xad", "")
            if lead.strip().endswith(".") and 1 <= len(lead.split()) <= 20 and k < len(first_spans):
                head = re.sub(r"\s+", " ", lead).strip().rstrip(".")
                blocks.append(Block(type="heading", page=para[0].page, level=2, text=head))
                body = runs_to_markup(self._jl(_drop_spans(para, k)))
                if body:
                    blocks.append(Block(type="paragraph", page=para[0].page, text=body))
                continue
            text = runs_to_markup(runs)
            prev = blocks[-1] if blocks else None
            continues = (prev is not None and prev.type == "paragraph" and not self._starts_new(para)
                         and not re.search(r"[.!?:]['’”)]?(\[\[[^\]]+\]\])*$", prev.text or ""))
            if continues:
                prev.text = _join_text(prev.text, text)
            else:
                blocks.append(Block(type="paragraph", page=para[0].page, text=text))

        for num, pg, lines in ref_lines:
            t = runs_to_markup(self._jl(lines))
            t = re.sub(r"^\s*\[?\d{1,3}[.\]]?\s*", "", t)
            refs.append(Block(type="reference", page=pg, id=num, text=t))
        return blocks, refs, back

    def _starts_new(self, para: list[Line]) -> bool:
        """A paragraph whose first line is indented relative to its column (computed in _paragraphs)."""
        ln = para[0]
        col = [l.x0 for l in self.pages[ln.page - 1] if abs(l.x0 - ln.x0) < 40 and abs(l.size - ln.size) < 0.6]
        return bool(col) and ln.x0 - min(col) > 0.6 * ln.size


def _drop_spans(para: list[Line], k: int) -> list[Line]:
    """Copy of the paragraph's lines without its first k spans (a run-in heading)."""
    out = []
    for ln in para:
        n = min(k, len(ln.spans))
        k -= n
        if n < len(ln.spans):
            out.append(Line(ln.page, ln.block, ln.spans[n:], ln.bbox, ln.role, ln.sup[n:], ln.sub[n:]))
    return out


def _join_text(a: str, b: str) -> str:
    if a.endswith(("-", "–", "/")):
        return a + b
    return f"{a} {b}"


def extract_textlayer(pdf_path, model_sizes: dict[int, list[int]] | None = None) -> tuple[Paper, list[str]]:
    ex = TextLayerExtractor(pdf_path, model_sizes)
    paper = ex.extract()
    return paper, ex.warnings
