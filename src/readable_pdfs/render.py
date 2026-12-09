"""Step 4: book structure -> HTML (Jinja2) -> PDF (Playwright/Chromium)."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from .reflow import Book, _slug, inline_html

TEMPLATES = Path(__file__).parent / "templates"

SIZES = {
    "b6": ("128mm", "182mm"),     # Japanese light-novel (bunkobon-ish) trim
    "phone": ("90mm", "160mm"),   # comfortable on a phone screen
    "a5": ("148mm", "210mm"),
}

FOOTER = ('<div style="width:100%;font-size:7pt;color:#9a8c78;text-align:center;font-family:Georgia,serif;">'
          '<span class="pageNumber"></span></div>')


def render_html(book: Book, out_html: Path, size: str = "phone") -> Path:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    env.filters["inline"] = lambda s: Markup(inline_html(s or ""))
    env.filters["slug"] = _slug
    w, h = SIZES[size]
    html = env.get_template("novel.html.j2").render(
        meta=book.paper.meta, chapters=book.chapters, references=book.references,
        loose_footnotes=book.loose_footnotes, assets=TEMPLATES.as_uri(), page_w=w, page_h=h,
    )
    out_html.write_text(html, encoding="utf-8")
    return out_html


def html_to_pdf(html_path: Path, pdf_path: Path) -> Path:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(html_path.resolve().as_uri(), wait_until="load")
        page.wait_for_function("document.body.dataset.ready === '1'", timeout=30000)
        page.evaluate("document.fonts.ready")
        page.pdf(path=str(pdf_path), prefer_css_page_size=True, print_background=True,
                 display_header_footer=True, header_template="<div></div>", footer_template=FOOTER,
                 outline=True, tagged=True)
        browser.close()
    return pdf_path
