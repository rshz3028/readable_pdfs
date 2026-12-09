"""Step 5: prove nothing was lost between the IR and the rendered output."""

from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter
from pathlib import Path

from .reflow import MATH_RE, TOKEN_RE
from .schema import Paper

# letters and digits are separate tokens, so "soil25" (superscript citation) == "soil 25" == "soil [[ref:25]]"
WORD_RE = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


def _norm_ir_text(s: str) -> str:
    s = MATH_RE.sub(" ", s)
    s = TOKEN_RE.sub(lambda m: f" {m.group(2)} ", s)
    return s.replace("*", " ")


def words(s: str) -> Counter:
    s = unicodedata.normalize("NFKC", s).replace("\xad", "")
    return Counter(w.lower() for w in WORD_RE.findall(s))


def ir_words(paper: Paper) -> Counter:
    m = paper.meta
    parts = [m.title, *m.authors, *m.affiliations, m.journal or "", m.year or "",
             m.volume_pages or "", m.doi or "", m.dates or ""]
    for b in paper.blocks:
        parts += [b.text or "", b.caption or "", b.id if b.type in ("footnote", "reference") else ""]
        for row in b.rows or []:
            parts += row
    return words(_norm_ir_text("\n".join(parts)))


def html_words(html_text: str) -> Counter:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html_text, flags=re.S)
    s = re.sub(r'<span class="math">.*?</span>', " ", s, flags=re.S)
    s = re.sub(r"\\\[.*?\\\]", " ", s, flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return words(html.unescape(s))


def pdf_words(pdf_path: Path) -> Counter:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    return words("\n".join(p.get_textpage().get_text_range() for p in pdf))


def coverage(expected: Counter, got: Counter) -> tuple[float, Counter]:
    missing = expected - got
    total = sum(expected.values())
    return (1 - sum(missing.values()) / total) if total else 1.0, missing


def source_coverage(pdf_path: Path, paper: Paper) -> tuple[float, Counter]:
    """How much of the source PDF's text ended up in the IR or in the excluded list (text-layer PDFs only)."""
    import pymupdf

    skip = {e.page for e in paper.excluded if e.reason.startswith("not part of the article")}
    doc = pymupdf.open(str(pdf_path))
    text = "\n".join(p.get_text("text") for i, p in enumerate(doc) if i + 1 not in skip)
    text = text.replace("\xad\n", "").replace("\ufffe\n", "")
    got = ir_words(paper) + words("\n".join(e.text for e in paper.excluded))
    return coverage(words(text), got)


def report(paper: Paper, html_path: Path, pdf_path: Path | None, figure_count: int, out: Path,
           src_cov: tuple[float, Counter] | None = None, problems: list[str] | None = None) -> dict:
    exp = ir_words(paper)
    cov_html, miss_html = coverage(exp, html_words(html_path.read_text(encoding="utf-8")))
    res = {"words": sum(exp.values()), "html_coverage": cov_html, "html_missing": miss_html}
    if pdf_path and pdf_path.exists():
        res["pdf_coverage"], res["pdf_missing"] = coverage(exp, pdf_words(pdf_path))

    counts = Counter(b.type for b in paper.blocks)
    lines = [f"# Conversion report: {paper.meta.title}", ""]
    if problems:
        lines += ["## Check these", "", *[f"- {p}" for p in problems], ""]
    if src_cov:
        lines.append(f"- Source PDF -> IR word coverage: {src_cov[0]:.2%}"
                     + ("" if not src_cov[1] else f"  (not placed: {dict(src_cov[1].most_common(40))})"))
    lines += [f"- IR words: {res['words']}",
             f"- IR -> HTML word coverage: {cov_html:.2%}" + ("" if not miss_html else f"  (missing: {dict(miss_html.most_common(30))})")]
    if "pdf_coverage" in res:
        lines.append(f"- IR -> PDF text coverage: {res['pdf_coverage']:.2%}"
                     + ("" if not res["pdf_missing"] else f"  (missing: {dict(res['pdf_missing'].most_common(30))})"))
    lines += [f"- Blocks: {dict(counts)}",
              f"- Figure/table images cropped: {figure_count}",
              f"- Equations: {counts.get('equation', 0)} (rendered with KaTeX; not part of the word check)",
              "", f"## Excluded from the book ({len(paper.excluded)} items)", "",
              "Text the extractor judged not to belong to the paper's body. Review it to be sure nothing real was dropped.", ""]
    lines += [f"- p{e.page} — *{e.reason}*: {e.text}" for e in paper.excluded] or ["- (none)"]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return res
