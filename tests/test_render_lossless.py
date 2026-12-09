from readable_pdfs.reflow import build_book
from readable_pdfs.render import html_to_pdf, render_html
from readable_pdfs.verify import coverage, html_words, ir_words, pdf_words


def test_every_ir_word_reaches_html_and_pdf(paper, tmp_path):
    book = build_book(paper)
    html_path = render_html(book, tmp_path / "book.html")
    expected = ir_words(paper)
    cov, missing = coverage(expected, html_words(html_path.read_text(encoding="utf-8")))
    assert cov == 1.0, missing

    pdf_path = html_to_pdf(html_path, tmp_path / "book.pdf")
    cov, missing = coverage(expected, pdf_words(pdf_path))
    assert cov == 1.0, missing


def test_dropped_block_is_detected(paper, tmp_path):
    book = build_book(paper)
    book.chapters[1].items.pop(0)  # simulate a renderer bug
    html_path = render_html(book, tmp_path / "book.html")
    cov, missing = coverage(ir_words(paper), html_words(html_path.read_text(encoding="utf-8")))
    assert cov < 1.0 and missing
