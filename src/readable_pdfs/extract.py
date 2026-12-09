"""Step 1: one Claude call per page-chunk turns page images into the verbatim IR (schema.Paper)."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import anthropic

from .schema import CHUNK_SCHEMA, Block, Excluded, Meta, Paper

MODEL = "claude-opus-5-5"
CHUNK_PAGES = 12

SYSTEM = """You are a meticulous scientific-document transcriber. You convert page images of a \
scientific paper into structured JSON. Your output is used to re-typeset the paper, so it must be \
a COMPLETE and VERBATIM transcription: never summarize, paraphrase, shorten, correct, modernize, or \
skip anything that belongs to the paper.

Rules:
- Transcribe text exactly as printed, word for word, including numbers, units, symbols and punctuation.
- Only these normalizations are allowed: join words hyphenated across a line break (keep real \
hyphens such as "self-maintaining"); restore correct reading order across columns and around \
figures; drop line breaks inside paragraphs.
- Ligatures/special glyphs -> normal Unicode characters. Use Unicode for Greek letters and symbols \
in running text. Italic text may be wrapped in *asterisks*. Inline math that cannot be written \
in plain Unicode goes in $...$ (LaTeX). Display equations become "equation" blocks with LaTeX.
- Inline citation markers (e.g. superscripts, or "(12)" / "(3-5)" / "(3, 7)" in Science style) are \
replaced by tokens: [[ref:12]], [[ref:3-5]], [[ref:3,7]]. Footnote markers (*, †, a, b ...) become \
[[fn:*]] etc. Do not tokenize ordinary parenthesized numbers that are not citations.
- Block types, in reading order: "heading" (level 1 = main section, 2 = subsection, 3 = lower; the \
paper title itself goes in meta, not as a heading), "abstract", "paragraph", "figure", "table", \
"equation", "footnote" (author notes / footnotes, id = its marker), "reference" (one per entry \
of the reference/notes list, id = its number, text = the entry verbatim WITHOUT the leading number), \
"acknowledgments".
- Section headings that run into the paragraph (run-in headings) become a separate heading block.
- "figure" and "table" blocks: id = the figure/table number, caption = full caption verbatim, \
bbox = [x0, y0, x1, y1] absolute PIXEL coordinates of the figure/table graphic INCLUDING any text \
inside the graphic, but EXCLUDING the caption, in the page image it appears on (sizes are given). \
For tables also transcribe all cells into rows (first row = header). For figures, any text that is \
part of the graphic (axis labels, legends) does not need to be transcribed.
- Place each figure/table block at the point in reading order where it appears on the page.
- "page" = the page number in this document (as labelled before each image), not the journal page number.
- "continues" = true ONLY for the first block of this chunk when it is a paragraph continuing a \
paragraph that started on the previous page chunk; otherwise false.
- Put in "excluded" (with page and a short reason) every piece of printed text you leave out of \
blocks: running headers/footers, journal page numbers, text belonging to a DIFFERENT article that \
shares the page, advertisements, publisher boilerplate. Transcribe excluded text verbatim too, \
except advertisements/neighbouring articles may be shortened to their first sentence with "...".
- meta: title, authors, affiliations, journal, year, volume/pages, doi, received/accepted dates as \
printed. Fill meta only if this chunk contains the paper's first page; otherwise meta = null.
- Unused fields are null."""


def _content_for_chunk(pages: list[dict], has_first: bool, total: int) -> list[dict]:
    lo, hi = pages[0]["page"], pages[-1]["page"]
    content: list[dict] = [{
        "type": "text",
        "text": (f"This document has {total} pages. Below are pages {lo}-{hi}. "
                 + ("" if has_first else "The paper began on an earlier page; meta must be null. ")),
    }]
    for p in pages:
        w, h = p["model_size"]
        content.append({"type": "text", "text": f"--- Page {p['page']} (image {w}x{h} px) ---"})
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": "image/png",
            "data": base64.standard_b64encode(Path(p["model"]).read_bytes()).decode()}})
        if p["text"]:
            content.append({"type": "text", "text":
                            f"Embedded text layer of page {p['page']} (may have column-order or OCR errors; "
                            f"use it to verify spelling and numbers):\n{p['text']}"})
    content.append({"type": "text", "text": f"Transcribe pages {lo}-{hi} into the JSON schema now."})
    return content


def _call(client: anthropic.Anthropic, content: list[dict]) -> dict:
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        system=SYSTEM,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": CHUNK_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    ) as stream:
        msg = stream.get_final_message()
    u = msg.usage
    print(f"  model={msg.model} stop={msg.stop_reason} in={u.input_tokens} out={u.output_tokens}", file=sys.stderr)
    if msg.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined the request: {getattr(msg, 'stop_details', None)}")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Output hit max_tokens; lower CHUNK_PAGES and retry.")
    text = next(b.text for b in msg.content if b.type == "text")
    return json.loads(text)


def _join(prev: str, nxt: str) -> str:
    """Join text split across a page/chunk boundary; a trailing hyphen before a lowercase letter is a line-break hyphen."""
    if prev.endswith("-") and nxt[:1].islower():
        return prev[:-1] + nxt
    return f"{prev} {nxt}"


def merge_chunks(chunks: list[dict], page_sizes: dict[int, list[int]]) -> Paper:
    """Merge per-chunk JSON (CHUNK_SCHEMA shape) into one Paper, joining blocks flagged `continues`."""
    meta: Meta | None = None
    blocks: list[Block] = []
    excluded: list[Excluded] = []
    for data in chunks:
        if data.get("meta") and meta is None:
            meta = Meta(**data["meta"])
        for raw in data["blocks"]:
            b = Block(**raw)
            if b.continues and b.type in ("paragraph", "reference", "footnote"):
                # The text being continued may sit before floats (figures, tables, footnotes) on the page.
                i = len(blocks) - 1
                while i >= 0 and blocks[i].type in ("figure", "table", "footnote") and blocks[i].type != b.type:
                    i -= 1
                if i >= 0 and blocks[i].type == b.type:
                    blocks[i].text = _join(blocks[i].text or "", b.text or "")
                    continue
            b.continues = False
            blocks.append(b)
        excluded.extend(Excluded(**e) for e in data.get("excluded", []))
    return Paper(meta=meta or Meta(title="Untitled"), blocks=blocks, excluded=excluded, page_sizes=page_sizes)


def extract(pages: list[dict], client: anthropic.Anthropic | None = None,
            chunk_pages: int = CHUNK_PAGES) -> Paper:
    client = client or anthropic.Anthropic()
    chunks = []
    total = len(pages)
    for start in range(0, total, chunk_pages):
        chunk = pages[start:start + chunk_pages]
        print(f"Extracting pages {chunk[0]['page']}-{chunk[-1]['page']} ...", file=sys.stderr)
        chunks.append(_call(client, _content_for_chunk(chunk, start == 0, total)))
    return merge_chunks(chunks, {p["page"]: p["model_size"] for p in pages})
