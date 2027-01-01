"""GET /transactions: an account's transaction log, newest first (UI-8), filtered and paged
(TA-3).

Kept apart from test_routes.py, which is at the repo's 64KB file limit. Like
test_portfolio_page.py, it carries its own minimal fakes: only the calls this one page makes.
"""

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.api.app import create_app
from web.api.deps import get_auth_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import SessionInvalid
from web.portfolio_client.base import Account, Transaction
from web.portfolio_client.errors import AccountNotFound, PortfolioUnavailable
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
MINUS = "−"


class FakeAuthClient:
    """Anonymous until `_logged_in` sets a result."""

    def __init__(self):
        self.validate_result: AuthResult | None = None

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result


class FakePortfolioClient:
    def __init__(self):
        # The account header 404s a label the user doesn't own, so "main" exists by default.
        self.list_accounts_result: list[Account] = [
            Account(id=1, account_label="main", broker="acme", created_at="2026-01-01T00:00:00Z")
        ]
        self.list_accounts_error: Exception | None = None
        self.list_transactions_result: list[Transaction] = []
        self.list_transactions_error: Exception | None = None
        self.list_transactions_options: list[dict] = []
        # {ticker: display_name} for tickers data-store tracks (UX-2).
        self.tracked_names: dict[str, str] = {}
        self.list_tracked_tickers_error: Exception | None = None
        self.calls: list[tuple] = []

    async def list_accounts(self, *, user_id):
        if self.list_accounts_error:
            raise self.list_accounts_error
        return self.list_accounts_result

    async def list_transactions(self, *, user_id, account_label, **options):
        self.calls.append(("list_transactions", user_id, account_label))
        # Only the options that are set: an unset one is None, which the real client drops.
        self.list_transactions_options.append(
            {name: value for name, value in options.items() if value is not None}
        )
        if self.list_transactions_error:
            raise self.list_transactions_error
        # Like portfolio: list_transactions_result is the log oldest first, and the order and
        # page are applied to it. Filtering is portfolio's SQL, not emulated: a test sets the
        # rows a filter would leave.
        rows = list(self.list_transactions_result)
        if options.get("newest_first"):
            rows.reverse()
        offset = options.get("offset", 0)
        limit = options.get("limit")
        return rows[offset : None if limit is None else offset + limit]

    async def list_tracked_tickers(self, *, requested_by=None, statuses=None, tickers=None):
        self.calls.append(("list_tracked_tickers", tuple(tickers or ())))
        if self.list_tracked_tickers_error:
            raise self.list_tracked_tickers_error
        return [
            SimpleNamespace(ticker=ticker, display_name=name, status="ready")
            for ticker, name in self.tracked_names.items()
        ]


def _settings() -> Settings:
    return Settings(
        auth_api_url="http://auth.internal",
        internal_secret="test-secret",  # pragma: allowlist secret
        portfolio_api_url="http://portfolio.internal",
        portfolio_internal_secret="test-portfolio-secret",  # pragma: allowlist secret
        brand_dir=settings_module._DEFAULT_BRAND_DIR,
        cookie_secure=False,
        api_host="127.0.0.1",
        api_port=8000,
        http_timeout_seconds=5.0,
    )


@pytest.fixture
def client():
    fake_auth, fake_portfolio = FakeAuthClient(), FakePortfolioClient()
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    app.dependency_overrides[get_portfolio_client] = lambda: fake_portfolio
    with TestClient(app) as test_client:
        yield test_client, fake_auth, fake_portfolio


def _logged_in(test_client, fake_auth):
    user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
    fake_auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
    test_client.cookies.set("stakehold_session", "tok")


def _buy(*, ref="buy-1", day=5, currency="EUR", **overrides) -> Transaction:
    fields = dict(
        account_id=1,
        broker_transaction_ref=ref,
        transaction_type="BUY",
        trade_datetime=datetime(2026, 1, day, 9, 30, tzinfo=timezone.utc),
        instrument_identifier="VWCE.DE",
        instrument_identifier_kind="TICKER",
        quantity=Decimal("10.000000"),
        price=Decimal("112.3400"),
        native_currency=currency,
        native_amount=Decimal("-1124.4000"),
        eur_amount=Decimal("-1124.4000"),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=Decimal("1.0000"),
    )
    fields.update(overrides)
    return Transaction(**fields)


def _deposit(*, ref="dep-1", day=1) -> Transaction:
    return Transaction(
        account_id=1,
        broker_transaction_ref=ref,
        transaction_type="DEPOSIT",
        trade_datetime=datetime(2026, 1, day, 8, 0, tzinfo=timezone.utc),
        instrument_identifier=None,
        instrument_identifier_kind=None,
        quantity=None,
        price=None,
        native_currency="EUR",
        native_amount=Decimal("2000.0000"),
        eur_amount=Decimal("2000.0000"),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=None,
    )


def _rows(html: str) -> list[str]:
    tbody = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", html, flags=re.S).group(1)
    return re.findall(r"<tr\b[^>]*>.*?</tr>", tbody, flags=re.S)


def _cells(row: str) -> list[str]:
    """Each cell's text, tags stripped and whitespace collapsed."""
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)
    return [" ".join(re.sub(r"<[^>]+>", " ", cell).split()) for cell in cells]


def _get(test_client, account="main"):
    return test_client.get("/transactions", params={"account": account})


# --- access ---------------------------------------------------------------------


def test_transactions_page_requires_login(client):
    test_client, _, _ = client

    response = test_client.get("/transactions", params={"account": "main"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("params", [{}, {"account": ""}])
def test_transactions_page_requires_an_account(client, params):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    response = test_client.get("/transactions", params=params)

    assert response.status_code == 422


def test_transactions_page_asks_portfolio_for_this_users_account(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    response = _get(test_client)

    assert response.status_code == 200
    assert fake_portfolio.calls == [("list_transactions", "u1", "main")]


# --- the list -----------------------------------------------------------------


def test_transactions_page_lists_newest_first(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    # portfolio returns the log oldest first.
    fake_portfolio.list_transactions_result = [
        _deposit(ref="dep-1", day=1),
        _buy(ref="buy-1", day=5),
        _buy(ref="buy-2", day=9),
    ]

    rows = _rows(_get(test_client).text)

    assert [_cells(row)[7] for row in rows] == ["buy-2", "buy-1", "dep-1"]


def test_transactions_page_renders_a_buy(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]

    [row] = _rows(_get(test_client).text)

    assert _cells(row) == [
        "2026-01-05",
        "BUY",
        "VWCE.DE",
        "10",
        "112.34 EUR",
        f"{MINUS}1,124.40 EUR",
        "1.00 EUR",
        "buy-1",
        "Edit BUY on 2026-01-05 Delete BUY on 2026-01-05",
    ]


def test_transactions_page_shows_dashes_for_a_cash_only_row(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_deposit()]

    [row] = _rows(_get(test_client).text)

    assert _cells(row) == [
        "2026-01-01",
        "DEPOSIT",
        "—",
        "—",
        "—",
        "2,000.00 EUR",
        "—",
        "dep-1",
        "Edit DEPOSIT on 2026-01-01 Delete DEPOSIT on 2026-01-01",
    ]


def test_transactions_page_shows_the_eur_amount_under_a_non_eur_amount(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [
        _buy(
            currency="USD",
            native_amount=Decimal("-1503.5000"),
            eur_amount=Decimal("-1400.1000"),
            fx_rate=Decimal("1.0739"),
        )
    ]

    [row] = _rows(_get(test_client).text)

    cells = _cells(row)
    assert cells[4] == "112.34 USD"
    assert cells[5] == f"{MINUS}1,503.50 USD {MINUS}€1,400.10"
    assert '<span class="mono eur-amount">' in row


def test_transactions_page_does_not_repeat_a_eur_amount_in_eur(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]

    [row] = _rows(_get(test_client).text)

    assert "eur-amount" not in row


def test_transactions_page_keeps_the_full_reference_when_it_is_shortened(client):
    """A long reference is cut off with an ellipsis by CSS, so the full value must stay in the
    page (selectable, read by a screen reader) and in a tooltip."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    ref = "3f2b9c1e-8a4d-4f6b-9c2e-7d1a5b0e4c3f"
    fake_portfolio.list_transactions_result = [_buy(ref=ref)]

    [row] = _rows(_get(test_client).text)

    assert f'<span class="mono reference" title="{ref}">{ref}</span>' in row


def test_transactions_page_names_a_non_ticker_instrument_by_its_kind(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [
        _buy(instrument_identifier="IE00BK5BQT80", instrument_identifier_kind="ISIN")
    ]

    [row] = _rows(_get(test_client).text)

    assert _cells(row)[2] == "ISIN IE00BK5BQT80"


def test_transactions_page_names_a_ticker(client):
    """UX-2: a TICKER row's instrument carries its name, in the ticker tooltip."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]
    fake_portfolio.tracked_names = {"VWCE.DE": "Vanguard FTSE All-World"}

    html = _get(test_client).text

    assert (
        '<td role="cell" data-label="Instrument"><span class="ticker" tabindex="0">'
        '<span class="mono">VWCE.DE</span><span class="ticker-name">'
    ) in html
    assert "Vanguard FTSE All-World" in html
    assert fake_portfolio.calls.count(("list_tracked_tickers", ())) == 1


def test_transactions_page_gives_an_isin_no_name(client):
    """A name belongs to a ticker; an ISIN that happens to match one is still an ISIN."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [
        _buy(instrument_identifier="IE00BK5BQT80", instrument_identifier_kind="ISIN")
    ]
    fake_portfolio.tracked_names = {"IE00BK5BQT80": "Vanguard FTSE All-World"}

    html = _get(test_client).text

    assert "Vanguard FTSE All-World" not in html
    assert not [c for c in fake_portfolio.calls if c[0] == "list_tracked_tickers"]


def test_transactions_page_renders_bare_tickers_when_names_are_unavailable(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]
    fake_portfolio.tracked_names = {"VWCE.DE": "Vanguard FTSE All-World"}
    fake_portfolio.list_tracked_tickers_error = PortfolioUnavailable("down")

    response = _get(test_client)

    assert response.status_code == 200
    [row] = _rows(response.text)
    assert _cells(row)[2] == "VWCE.DE"
    assert "Vanguard FTSE All-World" not in response.text


def test_transactions_page_type_is_a_neutral_badge(client):
    """Forest and oxblood mean gains and losses only: a SELL or a WITHDRAWAL isn't a loss."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [
        _buy(transaction_type="SELL", quantity=Decimal("-5"), native_amount=Decimal("600")),
        _deposit(),
    ]

    html = _get(test_client).text

    assert '<span class="badge">SELL</span>' in html
    assert '<span class="badge">DEPOSIT</span>' in html
    tbody = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", html, flags=re.S).group(1)
    assert not re.search(r'class="[^"]*\b(gain|loss)\b', tbody)


def test_transactions_page_marks_the_transactions_subnav_link_current(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = _get(test_client).text

    assert '<a href="/transactions?account=main" aria-current="page">Transactions</a>' in html
    assert html.count('aria-current="page"') == 2  # the top nav's Accounts, and this link


# --- empty and failure states ---------------------------------------------------


def test_transactions_page_empty_state_links_to_add_and_import(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = _get(test_client).text

    assert "<table" not in html
    assert 'id="transactions-empty"' in html
    empty_state = html.split('id="transactions-empty"', 1)[1].split("</p>", 1)[0]
    assert 'href="/transactions/new?account=main"' in empty_state
    assert 'href="/transactions/import?account=main"' in empty_state


def test_transactions_page_url_encodes_the_account_in_empty_state_links(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_accounts_result = [
        Account(id=2, account_label="my isa", broker="acme", created_at="2026-01-01T00:00:00Z")
    ]

    html = _get(test_client, account="my isa").text

    assert 'href="/transactions/new?account=my%20isa"' in html


def test_transactions_page_unknown_account_renders_404(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    response = _get(test_client, account="someone-elses")

    assert response.status_code == 404
    assert "Account not found" in response.text


def test_transactions_page_account_not_found_from_portfolio_renders_404(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_error = AccountNotFound("missing")

    response = _get(test_client)

    assert response.status_code == 404
    assert "Account not found" in response.text


def test_transactions_page_degrades_when_transactions_unavailable(client):
    """An outage must not read as an account with no transactions."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_error = PortfolioUnavailable("down")

    response = _get(test_client)

    assert response.status_code == 200
    assert "Can&#39;t reach the portfolio service right now" in response.text
    assert 'id="transactions-empty"' not in response.text
    assert "<table" not in response.text


def test_transactions_page_degrades_to_a_label_only_header_when_accounts_unavailable(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_accounts_error = PortfolioUnavailable("down")
    fake_portfolio.list_transactions_result = [_deposit()]

    response = _get(test_client)

    assert response.status_code == 200
    assert "<h1>main</h1>" in response.text
    assert 'class="account-broker"' not in response.text
    assert len(_rows(response.text)) == 1


# --- filters and paging (TA-3) --------------------------------------------------

_NEWEST_FIRST_PAGE = {"newest_first": True, "limit": 51, "offset": 0}


def _log(count: int) -> list[Transaction]:
    """`count` deposits, oldest first, refs dep-000.. so their order is easy to read."""
    start = datetime(2025, 1, 1, 8, 0, tzinfo=timezone.utc)
    return [
        Transaction(
            **{
                **_deposit().__dict__,
                "broker_transaction_ref": f"dep-{i:03d}",
                "trade_datetime": start.replace(day=1 + i % 28, month=1 + i // 28 % 12),
            }
        )
        for i in range(count)
    ]


def _account(label: str) -> Account:
    return Account(id=2, account_label=label, broker="acme", created_at="2026-01-01T00:00:00Z")


def _refs(html: str) -> list[str]:
    return [_cells(row)[7] for row in _rows(html)]


def _filter_form(html: str) -> str:
    return html.split('id="transactions-filter"', 1)[1].split("</form>", 1)[0]


def _pager(html: str) -> str:
    match = re.search(r'<nav class="pager"[^>]*>(.*?)</nav>', html, flags=re.S)
    return match.group(1) if match else ""


def test_transactions_page_asks_for_the_first_page_newest_first(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    _get(test_client)

    assert fake_portfolio.list_transactions_options == [_NEWEST_FIRST_PAGE]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"from": "2026-01-01"}, {"date_from": date(2026, 1, 1)}),
        ({"to": "2026-01-31"}, {"date_to": date(2026, 1, 31)}),
        ({"type": "DIVIDEND"}, {"transaction_types": ["DIVIDEND"]}),
        ({"ticker": "  vwce.de "}, {"ticker": "vwce.de"}),
        (
            {"from": "2026-01-05", "to": "2026-01-05", "type": "BUY", "ticker": "VWCE.DE"},
            {
                "date_from": date(2026, 1, 5),
                "date_to": date(2026, 1, 5),
                "transaction_types": ["BUY"],
                "ticker": "VWCE.DE",
            },
        ),
    ],
)
def test_transactions_page_passes_each_filter_to_portfolio(client, params, expected):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    test_client.get("/transactions", params={"account": "main", **params})

    assert fake_portfolio.list_transactions_options == [{**_NEWEST_FIRST_PAGE, **expected}]


@pytest.mark.parametrize("params", [{"from": ""}, {"to": ""}, {"type": ""}, {"ticker": "   "}])
def test_transactions_page_treats_a_blank_filter_as_no_filter(client, params):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    test_client.get("/transactions", params={"account": "main", **params})

    assert fake_portfolio.list_transactions_options == [_NEWEST_FIRST_PAGE]


def test_transactions_page_filter_form_keeps_what_was_chosen(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_accounts_result = [_account("my isa")]
    fake_portfolio.list_transactions_result = [_buy()]

    html = test_client.get(
        "/transactions",
        params={"account": "my isa", "from": "2026-01-01", "type": "BUY", "ticker": "VWCE.DE"},
    ).text

    form = _filter_form(html)
    assert 'method="get" action="/transactions"' in html
    assert '<input type="hidden" name="account" value="my isa">' in form
    assert 'name="from" value="2026-01-01"' in form
    assert 'name="to" value=""' in form
    assert '<option value="BUY" selected>BUY</option>' in form
    assert 'name="ticker" value="VWCE.DE"' in form


def test_transactions_page_filter_form_offers_every_type(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]

    form = _filter_form(_get(test_client).text)

    options = re.findall(r'<option value="([^"]*)"', form)
    assert options == [
        "",
        "BUY",
        "SELL",
        "DEPOSIT",
        "WITHDRAWAL",
        "DIVIDEND",
        "FX",
        "FEE",
        "ADJUSTMENT",
    ]


def test_transactions_page_clear_link_drops_every_filter(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]

    html = test_client.get(
        "/transactions", params={"account": "main", "type": "BUY", "page": "2"}
    ).text

    assert 'href="/transactions?account=main">Clear</a>' in _filter_form(html)


def test_transactions_page_shows_fifty_rows_and_an_older_link_when_more_follow(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = _log(51)

    html = _get(test_client).text

    refs = _refs(html)
    assert len(refs) == 50
    assert refs[0] == "dep-050"
    assert refs[-1] == "dep-001"
    pager = _pager(html)
    assert 'href="/transactions?account=main&amp;page=2"' in pager
    assert "Older" in pager
    assert "Newer" not in pager


def test_transactions_page_with_exactly_fifty_rows_has_no_pager(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = _log(50)

    html = _get(test_client).text

    assert len(_refs(html)) == 50
    assert '<nav class="pager"' not in html


def test_transactions_page_middle_page_links_both_ways(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = _log(120)

    html = test_client.get("/transactions", params={"account": "main", "page": "2"}).text

    assert fake_portfolio.list_transactions_options == [
        {"newest_first": True, "limit": 51, "offset": 50}
    ]
    refs = _refs(html)
    assert (refs[0], refs[-1], len(refs)) == ("dep-069", "dep-020", 50)
    pager = _pager(html)
    # Back to page 1 drops the page parameter rather than sending page=1.
    assert 'href="/transactions?account=main" rel="prev"' in pager
    assert 'href="/transactions?account=main&amp;page=3" rel="next"' in pager
    assert "Page 2" in " ".join(re.sub(r"<[^>]+>", " ", pager).split())


def test_transactions_page_partial_last_page_has_only_a_newer_link(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = _log(120)

    html = test_client.get("/transactions", params={"account": "main", "page": "3"}).text

    assert _refs(html) == [f"dep-{i:03d}" for i in range(19, -1, -1)]
    pager = _pager(html)
    assert 'href="/transactions?account=main&amp;page=2"' in pager
    assert "Older" not in pager


def test_transactions_page_links_keep_the_filters(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_accounts_result = [_account("my isa")]
    fake_portfolio.list_transactions_result = _log(120)

    html = test_client.get(
        "/transactions",
        params={
            "account": "my isa",
            "from": "2025-01-01",
            "to": "2025-12-31",
            "type": "DEPOSIT",
            "ticker": "A&B",
            "page": "2",
        },
    ).text

    kept = "account=my+isa&amp;from=2025-01-01&amp;to=2025-12-31&amp;type=DEPOSIT&amp;ticker=A%26B"
    pager = _pager(html)
    assert f'href="/transactions?{kept}" rel="prev"' in pager
    assert f'href="/transactions?{kept}&amp;page=3"' in pager


@pytest.mark.parametrize("page", ["0", "-1", "two", "", "1.5"])
def test_transactions_page_reads_a_bad_page_number_as_the_first_page(client, page):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    response = test_client.get("/transactions", params={"account": "main", "page": page})

    assert response.status_code == 200
    assert fake_portfolio.list_transactions_options == [_NEWEST_FIRST_PAGE]


def test_transactions_page_no_match_is_not_the_empty_account_state(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = test_client.get("/transactions", params={"account": "main", "type": "FX"}).text

    assert 'id="transactions-empty"' not in html
    no_match = html.split('id="transactions-no-match"', 1)[1].split("</p>", 1)[0]
    assert "No transactions match these filters." in no_match
    assert 'href="/transactions?account=main">Clear the filters</a>' in no_match
    assert 'id="transactions-filter"' in html


def test_transactions_page_past_the_last_page_links_back_to_the_first(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = _log(3)

    html = test_client.get(
        "/transactions", params={"account": "main", "type": "DEPOSIT", "page": "9"}
    ).text

    assert 'id="transactions-empty"' not in html
    assert 'id="transactions-no-match"' not in html
    past_end = html.split('id="transactions-past-end"', 1)[1].split("</p>", 1)[0]
    assert "Nothing on this page." in past_end
    assert 'href="/transactions?account=main&amp;type=DEPOSIT">' in past_end


def test_transactions_page_empty_account_shows_no_filter_form(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = _get(test_client).text

    assert 'id="transactions-empty"' in html
    assert 'id="transactions-filter"' not in html


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"from": "2026-13-01"}, "From isn&#39;t a date"),
        ({"to": "31/01/2026"}, "To isn&#39;t a date"),
        ({"from": "2026-02-01", "to": "2026-01-31"}, "From must be on or before To"),
        ({"type": "LOSS"}, "Type must be one of the listed types"),
    ],
)
def test_transactions_page_bad_filter_shows_a_notice_and_no_rows(client, params, message):
    """An unfiltered table must never pass for a filtered one, so nothing is listed."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_transactions_result = [_buy()]

    response = test_client.get("/transactions", params={"account": "main", **params})

    assert response.status_code == 200
    assert message in response.text
    assert "<table" not in response.text
    assert 'id="transactions-empty"' not in response.text
    assert fake_portfolio.list_transactions_options == []
    form = _filter_form(response.text)
    assert 'aria-invalid="true"' in form


def test_transactions_page_bad_filter_still_checks_the_account(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    response = test_client.get("/transactions", params={"account": "someone-elses", "from": "nope"})

    assert response.status_code == 404
