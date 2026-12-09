"""Intermediate representation (IR) of a paper, produced by extraction and consumed by rendering."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

BlockType = Literal[
    "heading", "paragraph", "figure", "table", "equation",
    "footnote", "reference", "abstract", "acknowledgments",
]


class Block(BaseModel):
    type: BlockType
    page: int
    text: str | None = None          # heading/paragraph/footnote/reference/abstract/acknowledgments text
    level: int | None = None         # heading level (1 = section, 2 = subsection, ...)
    id: str | None = None            # figure/table/footnote/reference id, e.g. "1", "a"
    caption: str | None = None       # figure/table caption (verbatim)
    bbox: list[float] | None = None  # figure/table pixel box [x0, y0, x1, y1] in the page image sent
    rows: list[list[str]] | None = None  # table cells
    latex: str | None = None         # equation
    continues: bool = False          # paragraph continues from the previous chunk (merge)


class Meta(BaseModel):
    title: str
    authors: list[str] = []
    affiliations: list[str] = []
    journal: str | None = None
    year: str | None = None
    volume_pages: str | None = None
    doi: str | None = None
    dates: str | None = None


class Excluded(BaseModel):
    page: int
    text: str
    reason: str


class Paper(BaseModel):
    meta: Meta
    blocks: list[Block]
    excluded: list[Excluded] = []
    page_sizes: dict[int, list[int]] = {}  # page -> [w, h] of the image the bboxes refer to


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


STR = {"type": "string"}
NSTR = _nullable(STR)

# Hand-written JSON schema for structured outputs (every property required, nullable where optional).
BLOCK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "page", "text", "level", "id", "caption", "bbox", "rows", "latex", "continues"],
    "properties": {
        "type": {"type": "string", "enum": list(BlockType.__args__)},
        "page": {"type": "integer"},
        "text": NSTR,
        "level": _nullable({"type": "integer"}),
        "id": NSTR,
        "caption": NSTR,
        "bbox": _nullable({"type": "array", "items": {"type": "number"}}),
        "rows": _nullable({"type": "array", "items": {"type": "array", "items": STR}}),
        "latex": NSTR,
        "continues": {"type": "boolean"},
    },
}

CHUNK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["meta", "blocks", "excluded"],
    "properties": {
        "meta": _nullable({
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "authors", "affiliations", "journal", "year", "volume_pages", "doi", "dates"],
            "properties": {
                "title": STR,
                "authors": {"type": "array", "items": STR},
                "affiliations": {"type": "array", "items": STR},
                "journal": NSTR, "year": NSTR, "volume_pages": NSTR, "doi": NSTR, "dates": NSTR,
            },
        }),
        "blocks": {"type": "array", "items": BLOCK_SCHEMA},
        "excluded": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["page", "text", "reason"],
                "properties": {"page": {"type": "integer"}, "text": STR, "reason": STR},
            },
        },
    },
}
