from readable_pdfs.extract import merge_chunks


def _b(type_, text=None, **kw):
    return {"type": type_, "page": 1, "text": text, **kw}


def test_continuation_joins_across_floats_and_hyphen():
    chunks = [
        {"meta": {"title": "T"}, "excluded": [],
         "blocks": [_b("paragraph", "goal of “maximum"), _b("footnote", "author note", id="†")]},
        {"meta": None, "excluded": [], "blocks": [_b("paragraph", "production” here. Tends to be sim-", continues=True)]},
        {"meta": None, "excluded": [], "blocks": [_b("figure", caption="Fig. 1."), _b("paragraph", "ple and linear.", continues=True)]},
    ]
    paper = merge_chunks(chunks, {})
    paras = [b.text for b in paper.blocks if b.type == "paragraph"]
    assert paras == ["goal of “maximum production” here. Tends to be simple and linear."]
    assert [b.type for b in paper.blocks] == ["paragraph", "footnote", "figure"]
