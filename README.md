# readable_pdfs

Scientific papers are written for print: two dense columns, tiny type, long paragraphs, figures pages away from where
they're discussed. On a phone that means endless pinch-zooming and sideways scrolling.

`readable_pdfs` turns a paper into a small-page, phone-friendly PDF that reads like a light novel: one column, big
type, short 1–2 sentence paragraphs, sections as chapters, figures placed right after their first mention, glossary
terms and citations as tappable notes. **Every original word is kept**: the text is only re-laid out, never
summarized or rewritten, and each conversion is checked word by word against the source.

## Install

Needs Python 3.12+ and git.

```
git clone https://github.com/rshz3028/readable_pdfs.git
cd readable_pdfs
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate      # macOS / Linux
pip install -e .
python -m playwright install chromium
```

(`python -m playwright install chromium` downloads the headless browser used to typeset the PDF; on Linux you may also
need `python -m playwright install-deps chromium`.)

## Use

```
in/    put PDFs here
out/   readable versions appear here:  out/<name>.novel.pdf   (working files + report in out/<name>/)
done/  each source PDF is moved here once its readable version is written
```

1. Drop one or more PDFs into `in/`.
2. With the virtual environment active, run `rpdf inbox` in this folder
   (or double-click `process_inbox.bat` on Windows / run `./process_inbox.sh` on macOS/Linux).
3. Copy `out/<name>.novel.pdf` to your phone and read. The original is now in `done/`.

If a PDF fails, it stays in `in/` and the error is printed; the others are still processed.
Each run prints coverage numbers and a `check:` line for anything that looks wrong; details are in
`out/<name>/report.md` (word coverage, and every piece of text left out of the book: running heads,
page numbers, figure labels, cover sheets).

Options: `--size phone|b6|a5` (default `phone`, 90×160 mm; `b6` is a paperback-sized page, `a5` for tablets),
`--strict` (leave a PDF in `in/` when its checks flag problems), `--engine text|api` (see below),
`--in/--out/--done DIR`.

## How the text is read: two engines

| engine | needs | works for |
|---|---|---|
| `text` (default without a key) | nothing | born-digital PDFs (anything you can select text in): most journal PDFs |
| `api` (default when `ANTHROPIC_API_KEY` is set) | an Anthropic API key | everything, including scanned papers |

The **text** engine reads the PDF's own text layer and decides everything from typography and position, so it
works on any paper without per-paper tweaks: body font, columns (reading order by XY-cut), headings and run-in
headings, superscript citations → linked references, soft vs. real hyphens, figures (images + vector drawings +
their labels, paired with "Figure N" captions), shaded boxes, margin glossary notes (become footnotes linked to the
term), running heads/footers, repository cover sheets, the numbered reference list, acknowledgements.

**Scanned PDFs** (no selectable text) can't use the text engine; `rpdf` says so and leaves the file in `in/`. Either
set `ANTHROPIC_API_KEY` and run again, or use a Claude Code session:
1. `rpdf pages paper.pdf` rasterizes pages to `out/paper/pages/*.model.png`.
2. Ask Claude Code to transcribe each page into `out/paper/chunks/pNN.json` (shape: `CHUNK_SCHEMA` in `schema.py`,
   rules: `SYSTEM` in `extract.py`; `"continues": true` on a block that carries on from the previous page).
3. `rpdf convert paper.pdf` merges the chunks and builds the book (no API call).

## Single files

```
rpdf convert paper.pdf                  # -> out/paper/paper.novel.pdf
rpdf convert paper.pdf --size a5     # bigger pages, e.g. for a tablet
rpdf convert paper.pdf --engine api --reextract   # redo with Claude even if a transcription is cached
```

Claude transcriptions (`api` / chunks) are cached in `out/<paper>/ir.json`; text-layer extraction is redone every run
(it takes seconds), so improvements to the extractor apply automatically.

## Contributing: when the output has a problem

Install the test tools with `pip install -e ".[dev]"`. Look at `out/<name>/report.md` first. Then fix the cause **in the code, as a general rule**, not for one paper:
- text-layer extraction rules: `src/readable_pdfs/textlayer.py`
- paragraph / sentence regrouping: `src/readable_pdfs/reflow.py`
- look of the book: `src/readable_pdfs/templates/`

Add a regression test for the case (see `tests/test_textlayer.py`, which builds a synthetic paper), run `pytest`, then
`rpdf convert done/<name>.pdf` to re-check the paper that showed the problem.

## How it works
1. **Rasterize** pages (pypdfium2) at the exact size Claude processes, so figure boxes map back pixel-accurately.
2. **Extract** to a verbatim JSON IR (`out/<paper>/ir.json`): from the text layer (PyMuPDF), or with Claude
   (one call per 12 pages).
3. **Reflow** (deterministic): sentence split (pysbd) → short paragraphs, sections → chapters, figures placed after
   their first mention.
4. **Render**: Jinja2 HTML → Chromium PDF (Playwright), KaTeX for math (vendored, offline).
5. **Verify**: word-by-word check source PDF → IR → HTML → PDF text; `report.md` lists coverage and everything excluded.

`pytest` runs all tests without API calls or network access.
