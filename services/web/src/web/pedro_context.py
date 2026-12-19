"""The page context sent with each message to Pedro (chat-ui.md, "Page context"; PD-25).

It's descriptive: it says which page the user is on and how that page is set up, so Pedro can
answer "this page" questions, and Pedro then fetches the figures through his tools. It carries
no figures, so a tampered one can't smuggle any in.

Only what each page's own query string sets is sent, through an allow-list per route; anything
off the list is dropped. The shape is agent's `PageContext` (agent/api/schemas.py): a route, up
to 20 scalar params, an account and a Labs mix. agent validates it again, with extra="forbid",
and turns a route it doesn't know into "unknown page".
"""

import math
import re
from collections.abc import Collection, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from web.api.theme import safe_next
from web.labs_mix import MixRow, check_mix, parse_mix
from web.risk_rolling_view import PAIR_PARAMS
from web.saved_labs_view import VIEW_KEYS

# agent's limits (PageContext): a route is at most 512 characters, a param value or account at
# most 100, and a mix has at most 50 rows, each ticker in agent's ticker pattern and each weight
# a finite float above 0.
_ROUTE_MAX = 512
_VALUE_MAX = 100
_MIX_MAX = 50
_TICKER = re.compile(r"^[A-Z0-9.\-=^]{1,20}$")

_RISK_EX_ANTE = ("benchmark", "ex_ante_window", "exclude")

# Route -> the query parameters sent as params. A route absent here sends only itself. Each
# list is the parameters that page reads to choose what it shows: the transaction filters,
# Risk's benchmark, window and exclusions, ex-ante's correlation pair, the what-if's candidate
# and the ranking's weight and order (api/risk.py's routes read each), Labs' view keys
# (saved_labs_view.VIEW_KEYS, which a saved lab also keeps). Paging, status flags (`saved=1`)
# and form plumbing are left out: they say nothing about what the user is looking at.
_PARAMS: dict[str, tuple[str, ...]] = {
    "/transactions": ("from", "to", "type", "ticker"),
    "/risk": ("benchmark",),
    "/risk/ex-ante": (*_RISK_EX_ANTE, *PAIR_PARAMS),
    "/risk/what-if": (
        *_RISK_EX_ANTE,
        "candidate",
        "candidate_weight",
        "funding",
        "rank_weight",
        "rank_by",
    ),
    "/labs": VIEW_KEYS,
}
# Routes whose `account` parameter filters the page to one account.
_ACCOUNT_ROUTES = frozenset({"/portfolio", "/accounts/holdings", "/transactions"})


def _mix(
    pairs: list[tuple[str, str]], known_tickers: Collection[str] | None
) -> dict[str, float] | None:
    """The mix Labs backtests (api/labs.py), so Pedro answers about what the page shows: None
    on the default view, which is the holdings; the edit when it passes Labs' checks; otherwise
    the mix the table kept showing (`last_*`); and an empty mix when Labs shows no backtest.

    The edit's tickers are checked against `known_tickers`, the tracked list, as Labs checks
    them; with None (the list couldn't be loaded) any ticker passes, there and here. The
    earlier mix was checked when it was shown, so neither checks its tickers again.
    agent's own limits count as errors too, so the mix is never one agent would refuse with
    the whole message: a ticker outside its pattern (data-store's, so every tracked ticker
    fits) or repeated in another case."""
    form = parse_mix(pairs)
    if form is None:
        return None
    mix = _sendable(form.rows, known_tickers)
    if mix is None:
        mix = _sendable(form.last, None) or {}
    return mix


def _sendable(
    rows: Sequence[MixRow], known_tickers: Collection[str] | None
) -> dict[str, float] | None:
    """`rows` as agent takes them, ticker to weight as typed (a percentage), if they're a mix
    Labs would send. None if any row has an error."""
    checked = check_mix(rows, known_tickers)
    # Labs' limit is agent's today (MAX_BACKTEST_ASSETS); checked again so they can't drift.
    if not checked.valid or len(checked.assets) > _MIX_MAX:
        return None
    mix: dict[str, float] = {}
    for ticker, fraction in checked.assets:
        ticker, value = ticker.upper(), float(fraction * 100)
        if not _TICKER.match(ticker) or ticker in mix or not math.isfinite(value) or value <= 0:
            return None
        mix[ticker] = value
    return mix


def page_context(page: str, known_tickers: Collection[str] | None = None) -> dict[str, Any] | None:
    """agent's page context for `page`, a path and query on this site (the panel sends
    `location`'s; `/pedro` its `from`). None for anything that isn't a path here, or whose
    path is longer than agent accepts: no page of this site has one, and sending it would cost
    the user their message. `known_tickers` is the tracked list Labs checks an edit against, None
    when it couldn't be loaded."""
    if not page or safe_next(page) != page:
        return None
    parts = urlsplit(page)
    route = parts.path
    if len(route) > _ROUTE_MAX:
        return None
    # Blank values kept, as Labs reads its query (multi_items): the mix pairs the n-th ticker
    # with the n-th weight, so dropping a blank weight would shift every later row.
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    context: dict[str, Any] = {"route": route}

    params: dict[str, str] = {}
    for key in _PARAMS.get(route, ()):
        values = [value.strip() for name, value in pairs if name == key and value.strip()]
        if values:
            params[key] = ",".join(values)[:_VALUE_MAX]
    if params:
        context["params"] = params

    if route in _ACCOUNT_ROUTES:
        account = next((value.strip() for name, value in pairs if name == "account"), "")
        if account:
            context["account"] = account[:_VALUE_MAX]

    if route == "/labs":
        mix = _mix(pairs, known_tickers)
        if mix is not None:
            context["mix"] = mix
    return context
