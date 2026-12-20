"""The Portfolio sub-nav (CT-4, partials/_portfolio_subnav.html): Holdings and Contributions as
tabs under Portfolio, so Contributions needs no seventh link in the site nav. The route marks
the current tab; a sub-nav of one tab renders nothing, so /portfolio is unchanged until the
Contributions page (CT-5) adds its tab."""

import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "src" / "web" / "templates"
_ENV = Environment(loader=FileSystemLoader(_TEMPLATES_DIR), autoescape=select_autoescape(["html"]))
_TABS = [
    ("holdings", "/portfolio", "Holdings"),
    ("contributions", "/portfolio/contributions", "Contributions"),
]
_LINK = re.compile(r'<a href="([^"]*)"( aria-current="page")?>([^<]*)</a>')


def _render(tabs, active):
    return _ENV.get_template("partials/_portfolio_subnav.html").render(
        portfolio_nav=tabs, portfolio_nav_active=active
    )


def _nav(html):
    match = re.search(
        r'<nav class="portfolio-subnav" aria-label="Portfolio">(.*?)</nav>', html, re.S
    )
    assert match, f"no Portfolio sub-nav in: {html!r}"
    return match.group(1)


def test_lists_holdings_then_contributions():
    links = _LINK.findall(_nav(_render(_TABS, "holdings")))

    assert [(href, label) for href, _, label in links] == [
        ("/portfolio", "Holdings"),
        ("/portfolio/contributions", "Contributions"),
    ]


@pytest.mark.parametrize("active", ["holdings", "contributions"])
def test_marks_only_the_current_tab(active):
    links = _LINK.findall(_nav(_render(_TABS, active)))

    current = [label for _, mark, label in links if mark]
    assert current == [dict((k, label) for k, _, label in _TABS)[active]]


def test_a_single_tab_renders_nothing():
    assert _render(_TABS[:1], "holdings").strip() == ""
