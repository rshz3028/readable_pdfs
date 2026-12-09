"""rpdf inbox                         convert every PDF in in/ -> out/, then move it to done/
rpdf convert paper.pdf [--size b6|phone|a5] [--engine auto|text|api] [--reextract] [--out DIR]
rpdf pages paper.pdf               only rasterize pages (for transcribing inside Claude Code)

Where the transcription (IR) comes from, in order:
  1. out/<paper>/ir.json            (cached Claude transcription; --reextract to redo)
  2. out/<paper>/chunks/*.json      (hand-off from a Claude Code session)
  3. engine "api":  the Claude API  (needs ANTHROPIC_API_KEY)
     engine "text": the PDF's own text layer, no AI needed (born-digital PDFs)
     engine "auto": the API if ANTHROPIC_API_KEY is set, otherwise the text layer
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

from .pages import crop_figure, render_pages
from .reflow import _figkey, build_book
from .render import SIZES, html_to_pdf, render_html
from .schema import Paper
from .verify import report, source_coverage

MIN_COVERAGE = 0.97


def _engine(engine: str) -> str:
    if engine == "auto":
        return "api" if os.environ.get("ANTHROPIC_API_KEY") else "text"
    return engine


def convert(pdf: Path, out_root: Path, size: str, reextract: bool, engine: str = "auto") -> tuple[Path, list[str]]:
    """Returns (output pdf, problems). Problems are things a person should look at; the PDF is still written."""
    out = out_root / pdf.stem
    out.mkdir(parents=True, exist_ok=True)
    pages_dir, figs_dir = out / "pages", out / "figs"
    ir_path = out / "ir.json"
    problems: list[str] = []

    pages = render_pages(pdf, pages_dir)
    model_sizes = {p["page"]: p["model_size"] for p in pages}
    chunk_files = sorted((out / "chunks").glob("*.json"))
    source = "cache"
    src_file = out / "ir.source"
    cached_from = src_file.read_text().strip() if src_file.exists() else "api"
    if ir_path.exists() and not reextract and cached_from != "text":   # text-layer IRs are cheap: always redo
        print(f"Using cached {ir_path} (pass --reextract to rebuild it)", file=sys.stderr)
        paper = Paper.model_validate_json(ir_path.read_text(encoding="utf-8"))
    elif chunk_files and not reextract:
        from .extract import merge_chunks
        print(f"Merging {len(chunk_files)} transcription chunks from {out / 'chunks'}", file=sys.stderr)
        paper = merge_chunks([json.loads(f.read_text(encoding="utf-8")) for f in chunk_files], model_sizes)
        source = "chunks"
    elif _engine(engine) == "api":
        from .extract import extract
        paper = extract(pages)
        source = "api"
    else:
        from .textlayer import extract_textlayer
        print("Reading the PDF's text layer (no AI)", file=sys.stderr)
        paper, warnings = extract_textlayer(pdf, model_sizes)
        problems += warnings
        source = "text"
    if source != "cache":
        ir_path.write_text(paper.model_dump_json(indent=2), encoding="utf-8")
        src_file.write_text(source)

    figs_dir.mkdir(exist_ok=True)
    by_page = {p["page"]: p for p in pages}
    figure_src: dict[str, str] = {}
    for i, b in enumerate(paper.blocks):
        if b.type == "figure" or (b.type == "table" and not b.rows):
            key = _figkey(b.type, b.id or str(i))
            pg = by_page.get(b.page)
            if not pg:
                continue
            name = f"{key.replace(':', '_').replace(' ', '_')}.png"
            crop_figure(pg["hires"], pg["model_size"], b.bbox, figs_dir / name)
            figure_src[key] = f"figs/{name}"

    book = build_book(paper, figure_src)
    html_path = render_html(book, out / f"{pdf.stem}.novel.html", size)
    pdf_path = html_to_pdf(html_path, out / f"{pdf.stem}.novel.pdf")
    src_cov = source_coverage(pdf, paper) if source == "text" else None
    res = report(paper, html_path, pdf_path, len(figure_src), out / "report.md", src_cov, problems)
    print(f"Wrote {pdf_path}", file=sys.stderr)
    print(f"Coverage IR->HTML {res['html_coverage']:.2%}, IR->PDF {res.get('pdf_coverage', 0):.2%}"
          + (f", source->IR {src_cov[0]:.2%}" if src_cov else "")
          + f"; {len(paper.excluded)} excluded items listed in {out / 'report.md'}", file=sys.stderr)
    if res["html_coverage"] < MIN_COVERAGE:
        problems.append(f"only {res['html_coverage']:.1%} of the transcribed words reached the book")
    if src_cov and src_cov[0] < MIN_COVERAGE:
        problems.append(f"only {src_cov[0]:.1%} of the PDF's words were placed (see report.md)")
    if not any(b.type == "paragraph" for b in paper.blocks):
        problems.append("no body paragraphs found")
    return pdf_path, problems


def _unique(path: Path) -> Path:
    n = 1
    cand = path
    while cand.exists():
        n += 1
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
    return cand


def inbox(in_dir: Path, out_dir: Path, done_dir: Path, size: str, engine: str, strict: bool) -> int:
    pdfs = sorted(p for p in in_dir.glob("*") if p.suffix.lower() == ".pdf")
    if not pdfs:
        print(f"Nothing to do: no PDFs in {in_dir}", file=sys.stderr)
        return 0
    done_dir.mkdir(parents=True, exist_ok=True)
    failed = 0
    for pdf in pdfs:
        print(f"\n=== {pdf.name}", file=sys.stderr)
        try:
            out_pdf, problems = convert(pdf, out_dir, size, reextract=False, engine=engine)
        except Exception as e:  # keep going with the other files
            failed += 1
            traceback.print_exc()
            print(f"FAILED: {pdf.name} stays in {in_dir} ({e})", file=sys.stderr)
            continue
        final = out_dir / out_pdf.name
        shutil.copyfile(out_pdf, final)
        for p in problems:
            print(f"  check: {p}", file=sys.stderr)
        if problems and strict:
            failed += 1
            print(f"Not moving {pdf.name} to {done_dir} (--strict and problems found)", file=sys.stderr)
            continue
        dest = _unique(done_dir / pdf.name)
        shutil.move(str(pdf), dest)
        print(f"Done: {final}  (source moved to {dest})", file=sys.stderr)
    print(f"\n{len(pdfs) - failed} of {len(pdfs)} converted.", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="rpdf", description="Re-typeset a scientific paper as a light-novel-style PDF.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    engines = ["auto", "text", "api"]

    c = sub.add_parser("convert", help="convert one PDF")
    c.add_argument("pdf", type=Path)
    c.add_argument("--size", choices=list(SIZES), default="phone")
    c.add_argument("--out", type=Path, default=Path("out"))
    c.add_argument("--engine", choices=engines, default="auto")
    c.add_argument("--reextract", action="store_true", help="ignore cached ir.json / chunks and extract again")

    ib = sub.add_parser("inbox", help="convert every PDF in in/, move each source to done/ when finished")
    ib.add_argument("--in", dest="in_dir", type=Path, default=Path("in"))
    ib.add_argument("--out", type=Path, default=Path("out"))
    ib.add_argument("--done", type=Path, default=Path("done"))
    ib.add_argument("--size", choices=list(SIZES), default="phone")
    ib.add_argument("--engine", choices=engines, default="auto")
    ib.add_argument("--strict", action="store_true", help="leave a PDF in in/ if its quality checks flag problems")

    pg = sub.add_parser("pages", help="rasterize pages at Claude's vision size (for manual transcription)")
    pg.add_argument("pdf", type=Path)
    pg.add_argument("--out", type=Path, default=Path("out"))
    a = ap.parse_args(argv)
    if a.cmd == "pages":
        for p in render_pages(a.pdf, a.out / a.pdf.stem / "pages"):
            print(f"page {p['page']}: {p['model']} ({p['model_size'][0]}x{p['model_size'][1]})")
        return
    if a.cmd == "inbox":
        sys.exit(inbox(a.in_dir, a.out, a.done, a.size, a.engine, a.strict))
    _, problems = convert(a.pdf, a.out, a.size, a.reextract, a.engine)
    for p in problems:
        print(f"  check: {p}", file=sys.stderr)


if __name__ == "__main__":
    main()
