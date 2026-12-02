"""Rendering Pedro's text (chat-ui.md, "Rendering Pedro's text"; PD-25).

Model output is untrusted input: these tests pin that it can never put markup, an off-site link
or an image on the page, whatever it writes.
"""

import re

import pytest
from markupsafe import Markup
from web.pedro_markdown import render_markdown

MONO = '<span class="mono">'


def _mono(html: str) -> list[str]:
    return re.findall(r'<span class="mono">(.*?)</span>', html)


# --- escaping --------------------------------------------------------------------------------


def test_returns_markup_so_templates_dont_escape_it_twice():
    assert isinstance(render_markdown("Hello"), Markup)


@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        "Inline <script>alert(1)</script> here",
        '<img src=x onerror="alert(1)">',
        "<div onclick=steal()>hi</div>",
        "<iframe src=//evil.com></iframe>",
        "<!-- comment --><b>bold</b>",
        "&lt;script&gt; spelled with entities",
        "`<script>` in code",
        "```\n<script>alert(1)</script>\n```",
    ],
)
def test_raw_html_is_text_never_markup(text):
    html = render_markdown(text)

    for tag in ("<script", "<img", "<div", "<iframe", "<b>", "<!--"):
        assert tag not in html
    assert "&lt;" in html


def test_attribute_breakout_is_escaped():
    html = render_markdown('[x](/risk "a\\" onmouseover=\\"alert(1)")')

    assert 'onmouseover="' not in html


# --- links -----------------------------------------------------------------------------------


@pytest.mark.parametrize("href", ["/risk", "/labs?period=5Y", "/glossary#total-return"])
def test_same_origin_links_are_kept(href):
    html = render_markdown(f"See [the page]({href}).")

    assert re.search(r'<a href="([^"]*)">the page</a>', html).group(1) == href.replace("&", "&amp;")


@pytest.mark.parametrize(
    "markdown",
    [
        "[the page](javascript:alert(1))",
        "[the page](JaVaScRiPt:alert(1))",
        "[the page](data:text/html;base64,PHNjcmlwdD4=)",
        "[the page](vbscript:msgbox)",
        "[the page](https://evil.com/steal?q=portfolio)",
        "[the page](http://evil.com)",
        "[the page](//evil.com)",
        "[the page](&#x2F;&#x2F;evil.com)",
        "[the page](mailto:a@example.com)",
        "[the page](risk)",
        "[the page](../risk)",
        "[the page][ref]\n\n[ref]: https://evil.com",
    ],
)
def test_other_links_render_as_their_text_only(markdown):
    html = render_markdown(markdown)

    assert "<a" not in html
    assert "the page" in html
    assert "evil" not in html and "javascript" not in html.lower()


def test_autolinks_render_as_text():
    html = render_markdown("Go to <https://evil.com>.")

    assert "<a" not in html
    assert "https://evil.com" in html


def test_a_backslash_path_stays_on_this_site():
    """Browsers read "/\\host" as "//host"; markdown-it percent-encodes the backslash, so the
    link that survives is a path here."""
    html = render_markdown("[x](/\\evil.com)")

    for href in re.findall(r'href="([^"]*)"', html):
        assert href.startswith("/") and href[1:2] not in ("/", "\\")


def test_link_text_keeps_its_own_formatting_when_the_link_goes():
    html = render_markdown("[**bold** text](https://evil.com)")

    assert "<a" not in html
    assert "<strong>bold</strong> text" in html


# --- images, headings, tables ----------------------------------------------------------------


@pytest.mark.parametrize(
    "markdown", ["![your chart](/static/x.png)", "![your chart](https://evil.com/p.png?d=1)"]
)
def test_images_render_as_their_alt_text(markdown):
    html = render_markdown(markdown)

    assert "<img" not in html
    assert "your chart" in html
    assert "evil" not in html and ".png" not in html


def test_an_image_inside_a_link_leaves_neither():
    html = render_markdown("[![alt](https://evil.com/i.png)](https://evil.com)")

    assert "<img" not in html and "<a" not in html
    assert "alt" in html


@pytest.mark.parametrize("markdown", ["# Summary", "### Summary", "Summary\n======="])
def test_headings_become_bold_paragraphs(markdown):
    html = render_markdown(markdown)

    assert not re.search(r"<h\d", html)
    assert "<p><strong>Summary</strong></p>" in html


def test_tables_are_allowed_and_styled_like_the_holdings_table():
    html = render_markdown("| Ticker | Weight |\n|---|---|\n| VWCE.DE | 70.84% |")

    assert '<table class="positions-table">' in html
    assert "<th>Ticker</th>" in html
    assert "70.84%" in _mono(html)


def test_lists_and_emphasis_are_kept():
    html = render_markdown("- **one**\n- *two*")

    assert "<ul>" in html and "<strong>one</strong>" in html and "<em>two</em>" in html


# --- figures in mono -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "figure",
    [
        "14.2%",
        "−6.2%",
        "-6.2%",
        "+9.49%",
        "3%",
        "+1,234.50",
        "1,234",
        "0.85",
        "€8,956.54",
        "-€264.75",
        "+€778.69",
        "$120",
        "2026-10-09",
    ],
)
def test_figures_are_wrapped_in_mono(figure):
    html = render_markdown(f"The figure is {figure} today.")

    assert _mono(html) == [figure.replace("&", "&amp;")]


@pytest.mark.parametrize(
    "text",
    ["over 3 years", "you hold 10 positions", "in 2026", "top 5 holdings", "a 3-year window"],
)
def test_plain_counts_are_not_figures(text):
    assert MONO not in render_markdown(text)


def test_several_figures_and_sentence_punctuation():
    html = render_markdown("Volatility is 14.2%, down from 15.1%. Return: +€778.69.")

    assert _mono(html) == ["14.2%", "15.1%", "+€778.69"]


def test_figures_inside_emphasis_and_escaping_together():
    html = render_markdown("**4.1%** & a < 5% move")

    assert f"<strong>{MONO}4.1%</span></strong>" in html
    assert "&amp; a &lt; " + MONO + "5%</span> move" in html


def test_figures_in_code_are_left_to_the_code_style():
    assert MONO not in render_markdown("`14.2%`")


# --- tickers in mono -------------------------------------------------------------------------


def test_known_tickers_are_wrapped_in_mono():
    html = render_markdown(
        "VWCE.DE is 70%; AAPL is the rest. Not VWCE nor aapl.",
        known_tickers=frozenset({"VWCE.DE", "AAPL"}),
    )

    assert _mono(html) == ["VWCE.DE", "70%", "AAPL"]


def test_a_ticker_ending_a_sentence_keeps_the_full_stop_outside():
    html = render_markdown("Your largest is VWCE.DE.", known_tickers=frozenset({"VWCE.DE"}))

    assert f"{MONO}VWCE.DE</span>." in html


def test_without_known_tickers_nothing_ticker_shaped_is_wrapped():
    assert MONO not in render_markdown("ETF, USD and AAPL")


def test_a_plain_word_that_is_a_ticker_is_wrapped_only_in_capitals():
    html = render_markdown("a dip in A shares", known_tickers=frozenset({"A"}))

    assert _mono(html) == ["A"]
