"""Text-layer extractor on a synthetic two-column paper (no API, no network)."""

from pathlib import Path

import pymupdf
import pytest

from readable_pdfs.reflow import split_sentences
from readable_pdfs.textlayer import extract_textlayer, runs_to_markup
from readable_pdfs.verify import source_coverage

W, H = 595, 782
LEFT, MID, RIGHT = 142, 349, 555


def _col(page, x0, x1, y, lines, size=9.2, font="tiro", indent_first=True):
    for k, text in enumerate(lines):
        dx = 12 if (k == 0 and indent_first) else 0
        page.insert_text((x0 + dx, y), text, fontsize=size, fontname=font)
        y += size * 1.2
    return y


def _sup(page, x, y, text):
    page.insert_text((x, y - 3.5), text, fontsize=5.4, fontname="tiro")


@pytest.fixture(scope="module")
def paper_pdf(tmp_path_factory) -> Path:
    doc = pymupdf.open()
    # page 1: banner, title, authors, abstract, body, margin affiliation
    p = doc.new_page(width=W, height=H)
    p.insert_text((LEFT, 30), "JOURNAL OF TESTS 12", fontsize=8, fontname="helv")                    # running head
    p.insert_text((LEFT, 70), "Journal of Tests | published online 1 May 2020", fontsize=9.2, fontname="tiro")
    p.insert_text((LEFT, 110), "A synthetic paper about soil", fontsize=22, fontname="hebo")
    p.insert_text((LEFT, 135), "Ann Author", fontsize=10.5, fontname="helv")
    _sup(p, LEFT + 52, 135, "1")
    p.insert_text((LEFT + 56, 135), ", Bo Writer and Cy Third", fontsize=10.5, fontname="helv")
    p.insert_text((LEFT, 160), "Abstract | Soil is complex and we study it with care.", fontsize=11, fontname="helv")
    p.insert_text((43, 300), "1Department of Soil, Testville.", fontsize=6.5, fontname="helv")
    y = _col(p, LEFT, MID, 200, [
        "The rhizosphere is home to an over\xad",
        "whelming number of microbes and is",
        "a dynamic interface, as described",
    ])
    _sup(p, LEFT + pymupdf.get_text_length("a dynamic interface, as described", "tiro", 9.2) + 0.3, y - 9.2 * 1.2, "1-3")
    p.insert_text((LEFT, y + 14), "Main section", fontsize=9.4, fontname="hebo")
    _col(p, LEFT, MID, y + 28, [
        "Plant roots release many com\xad",
        "pounds into the soil; root-",
        "derived carbon feeds microbes. Some",
        "root-derived carbon is lost.",
    ], indent_first=False)
    # right column: continues + a run-in heading
    _col(p, MID + 6, RIGHT, 200, [
        "Microbes respond to these compounds in",
        "many different ways.",
    ])
    p.insert_text((MID + 6, 240), "Run-in topic.", fontsize=9.2, fontname="tibi")
    p.insert_text((MID + 6 + pymupdf.get_text_length("Run-in topic. ", "tibi", 9.2), 240),
                  "Text after the run-in heading.", fontsize=9.2, fontname="tiro")
    p.insert_text((LEFT, 760), "© 2020 Test Publishers", fontsize=7, fontname="helv")              # footer

    # page 2: figure + caption, margin glossary note, references
    p = doc.new_page(width=W, height=H)
    p.insert_text((LEFT, 30), "JOURNAL OF TESTS 13", fontsize=8, fontname="helv")
    p.draw_rect(pymupdf.Rect(LEFT, 60, RIGHT, 200), color=(0, 0, 0), fill=(0.2, 0.6, 0.3))
    p.draw_rect(pymupdf.Rect(LEFT + 20, 80, LEFT + 120, 180), color=(0, 0, 0), fill=(0.9, 0.2, 0.2))
    p.insert_text((LEFT + 30, 130), "Root", fontsize=7, fontname="helv")                             # figure label
    p.insert_text((LEFT, 215), "Figure 1 | ", fontsize=8.5, fontname="helv")
    x = LEFT + pymupdf.get_text_length("Figure 1 | ", "helv", 8.5)
    p.insert_text((x, 215), "Roots in soil.", fontsize=8.5, fontname="hebo")
    x += pymupdf.get_text_length("Roots in soil.", "hebo", 8.5)
    p.insert_text((x, 215), " A drawing of a root.", fontsize=8.5, fontname="helv")
    p.insert_text((43, 300), "Cultivar", fontsize=7, fontname="hebo")
    p.insert_text((43, 309), "A selected plant variety.", fontsize=6.5, fontname="helv")
    _col(p, LEFT, MID, 260, ["A cultivar can matter for microbes,", "see the figure (FIG. 1) for an", "example."])
    yy = 360
    for n, ref in enumerate(["Smith, A. Roots. Soil J. 1, 1-2 (2001).", "Jones, B. More roots. Soil J. 2, 3-4 (2002).",
                             "Lee, C. Last roots. Soil J. 3, 5-6 (2003)."], 1):
        p.insert_text((LEFT, yy), f"{n}. {ref}", fontsize=6, fontname="helv")
        yy += 8
    p.insert_text((LEFT, yy + 10), "Acknowledgements", fontsize=6, fontname="hebo")
    p.insert_text((LEFT, yy + 18), "We thank the soil.", fontsize=6, fontname="helv")
    path = tmp_path_factory.mktemp("pdf") / "synthetic.pdf"
    doc.save(path)
    return path


@pytest.fixture(scope="module")
def extracted(paper_pdf):
    paper, warnings = extract_textlayer(paper_pdf)
    return paper


def _texts(paper, kind):
    return [b.text for b in paper.blocks if b.type == kind]


def test_meta(extracted):
    m = extracted.meta
    assert m.title == "A synthetic paper about soil"
    assert m.authors == ["Ann Author", "Bo Writer", "Cy Third"]
    assert any("Department of Soil" in a for a in m.affiliations)
    assert _texts(extracted, "abstract") == ["Soil is complex and we study it with care."]


def test_body_hyphenation_citations_and_columns(extracted):
    paras = _texts(extracted, "paragraph")
    first = paras[0]
    assert "overwhelming" in first                       # soft hyphen at line end removed
    assert first.endswith("[[ref:1-3]]")                 # superscript -> citation token
    second = next(p for p in paras if p.startswith("Plant roots"))
    assert "compounds" in second and "root-derived" in second   # real hyphen kept, soft one dropped
    assert "Microbes respond to these compounds in many different ways." in paras


def test_headings(extracted):
    heads = [(b.level, b.text) for b in extracted.blocks if b.type == "heading"]
    assert (1, "Main section") in heads
    assert (2, "Run-in topic") in heads
    assert "Text after the run-in heading." in _texts(extracted, "paragraph")


def test_furniture_is_excluded(extracted):
    reasons = {e.text: e.reason for e in extracted.excluded}
    assert any("JOURNAL OF TESTS" in t for t in reasons)
    assert any("Test Publishers" in t for t in reasons)
    assert any("published online" in t for t in reasons)        # banner above the title
    body = " ".join(_texts(extracted, "paragraph"))
    assert "JOURNAL" not in body and "Root " not in body.replace("Plant roots", "")


def test_figure_caption_and_region(extracted):
    figs = [b for b in extracted.blocks if b.type == "figure"]
    assert len(figs) == 1 and figs[0].id == "1"
    assert figs[0].caption.startswith("Figure 1 | **Roots in soil.**")
    x0, y0, x1, y1 = figs[0].bbox
    assert x0 <= LEFT + 1 and x1 >= RIGHT - 1 and y0 <= 61 and y1 >= 199


def test_glossary_side_note_is_linked(extracted):
    notes = [b for b in extracted.blocks if b.type == "footnote"]
    assert len(notes) == 1 and notes[0].text == "*Cultivar*: A selected plant variety."
    assert any(f"cultivar[[fn:{notes[0].id}]]" in p for p in _texts(extracted, "paragraph"))


def test_references_and_back_matter(extracted):
    refs = [(b.id, b.text) for b in extracted.blocks if b.type == "reference"]
    assert [r[0] for r in refs] == ["1", "2", "3"]
    assert refs[1][1] == "Jones, B. More roots. Soil J. 2, 3-4 (2002)."
    assert _texts(extracted, "acknowledgments") == ["We thank the soil."]


def test_source_coverage(paper_pdf, extracted):
    cov, missing = source_coverage(paper_pdf, extracted)
    assert cov > 0.95, missing


def test_small_caps_are_not_superscripts(extracted):
    assert any("(FIG. 1)" in p for p in _texts(extracted, "paragraph"))


def test_markup_runs():
    assert runs_to_markup([("A species ", ""), ("Bacillus cereus", "i"), ("63", "sup"), (".", "")]) == \
        "A species *Bacillus cereus*[[ref:63]]."
    assert runs_to_markup([("pulse of ", ""), ("13", "sup"), ("C label", "")]) == "pulse of ¹³C label"
    assert runs_to_markup([("gas N", ""), ("2", "sub"), ("O", "")]) == "gas N₂O"


def test_sentence_split_keeps_abbreviations():
    s = split_sentences("It changed the *Streptomyces* spp. community of plants. A new sentence.")
    assert s == ["It changed the *Streptomyces* spp. community of plants.", "A new sentence."]
