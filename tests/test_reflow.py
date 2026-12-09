from readable_pdfs.reflow import build_book, group_sentences, inline_html, split_sentences


def test_abbreviations_and_decimals_do_not_split():
    s = split_sentences("Smith et al. measured 3.5 g per day (see Fig. 1). This is next, e.g. here.")
    assert s == ["Smith et al. measured 3.5 g per day (see Fig. 1).", "This is next, e.g. here."]


def test_tokens_math_italics_are_atomic():
    text = "Flow obeys $P/R. \\approx 1$ here [[ref:2,3]]. The *Pinus. rigida* grows."
    assert split_sentences(text) == ["Flow obeys $P/R. \\approx 1$ here [[ref:2,3]].", "The *Pinus. rigida* grows."]


def test_grouping_is_lossless_and_short():
    sents = [f"Sentence number {i} is here." for i in range(7)]
    groups = group_sentences(sents)
    assert " ".join(groups) == " ".join(sents)
    assert all(g.count(".") <= 2 for g in groups)


def test_long_sentence_kept_whole():
    long = " ".join(["word"] * 100) + "."
    assert group_sentences([long, "Short."]) == [long, "Short."]


def test_inline_html():
    h = inline_html("A <b> & *it* [[ref:3-5]] [[fn:*]] $x^2$")
    assert "&lt;b&gt; &amp;" in h and "<em>it</em>" in h
    assert 'href="#ref-3"' in h and ">3-5<" in h
    assert 'class="fnref"' in h and '<span class="math">\\(x^2\\)</span>' in h


def test_book_structure(paper):
    book = build_book(paper, {"figure:1": "figs/figure_1.png"})
    labels = [c.label for c in book.chapters]
    assert labels == ["Synopsis", "Prologue", "Chapter 1", "Afterword"]
    prologue = book.chapters[1]
    kinds = [i.kind for i in prologue.items]
    # Figure is placed right after the sentence group that mentions "Fig. 1" (the first group).
    assert kinds.index("figure") == 1
    assert [f.id for f in prologue.footnotes] == ["*"]
    ch1 = book.chapters[2]
    assert [i.kind for i in ch1.items][:2] == ["p", "p"]
    assert "scene" in [i.kind for i in ch1.items]
    assert "table" in [i.kind for i in ch1.items] and "equation" in [i.kind for i in ch1.items]
    assert len(book.references) == 3
