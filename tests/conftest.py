import pytest

from readable_pdfs.schema import Block, Excluded, Meta, Paper


@pytest.fixture
def paper() -> Paper:
    P = lambda text, page=1: Block(type="paragraph", page=page, text=text)  # noqa: E731
    return Paper(
        meta=Meta(title="The Strategy of Test Development", authors=["A. Author", "B. Writer"],
                  journal="Science", year="1969", volume_pages="Vol. 164, pp. 262-270"),
        blocks=[
            Block(type="abstract", page=1, text="We test things. The results are clear."),
            P("Ecological succession is orderly [[ref:1]]. Smith et al. measured 3.5 g m-2 per day (see Fig. 1). "
              "This is the third sentence, e.g. an example. A fourth sentence follows here [[ref:2,3]]. "
              "The species *Pinus rigida* dominates. Energy flow obeys $P/R \\approx 1$ at maturity [[fn:*]]."),
            Block(type="figure", page=1, id="1", caption="Fig. 1. Energy flow in a *microcosm*.", bbox=[10, 10, 200, 200]),
            Block(type="heading", page=2, level=1, text="Bioenergetics of Ecosystem Development"),
            P("Short one. Short two. Short three.", page=2),
            Block(type="heading", page=2, level=2, text="Community Structure"),
            P("Table 1 lists the attributes. " + " ".join(f"word{i}" for i in range(80)) + ".", page=2),
            Block(type="table", page=2, id="1", caption="Table 1. A tabular model.",
                  rows=[["Attribute", "Developmental", "Mature"], ["Gross production", "High", "Low"]]),
            Block(type="equation", page=3, latex="P = R + \\Delta B", id="1"),
            Block(type="footnote", page=1, id="*", text="The author is at the University of Georgia."),
            Block(type="acknowledgments", page=3, text="Supported by grant 123."),
            Block(type="reference", page=3, id="1", text="E. P. Odum, Fundamentals of Ecology (Saunders, 1959)."),
            Block(type="reference", page=3, id="2", text="R. Margalef, Am. Nat. 97, 357 (1963)."),
            Block(type="reference", page=3, id="3", text="H. T. Odum, Ecol. Monogr. 27, 55 (1957)."),
        ],
        excluded=[Excluded(page=1, text="SCIENCE, VOL. 164", reason="running header")],
        page_sizes={1: [1000, 1400]},
    )
