"""Renaming an account: the Rename link on each account of the accounts list, the rename page
behind it, the POST that saves the new label, and the banner the accounts list shows after.

Like test_account_delete_pages.py, this file carries its own minimal fakes: only the calls these
pages make.
"""

import re

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.api.app import create_app
from web.api.deps import get_auth_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import SessionInvalid
from web.portfolio_client.base import Account, AccountRenameResult, Broker
from web.portfolio_client.errors import (
    AccountLabelConflict,
    AccountNotFound,
    InvalidPortfolioRequest,
    PortfolioUnavailable,
)
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
CSRF_TOKEN = "csrf-tok"


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result


class FakePortfolioClient:
    def __init__(self):
        self.list_accounts_result: list[Account] = [_account("my isa")]
        self.list_accounts_error: Exception | None = None
        self.rename_result = AccountRenameResult(status="ok", accounts_renamed=1)
        self.rename_error: Exception | None = None
        self.renames: list[tuple] = []

    async def list_accounts(self, *, user_id):
        if self.list_accounts_error:
            raise self.list_accounts_error
        return self.list_accounts_result

    async def list_brokers(self):
        return [Broker(broker="acme", imports=("transactions",))]

    async def list_transactions(self, *, user_id, account_label):
        return []

    async def rename_account(self, *, user_id, account_label, new_account_label):
        self.renames.append((user_id, account_label, new_account_label))
        if self.rename_error:
            raise self.rename_error
        return self.rename_result


def _account(label, *, id=1, broker="acme"):
    return Account(id=id, account_label=label, broker=broker, created_at="2026-01-01T00:00:00Z")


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
    test_client.cookies.set("stakehold_csrf", CSRF_TOKEN)


def _rename_page(test_client, account="my isa"):
    return test_client.get("/accounts/rename", params={"account": account}, follow_redirects=False)


def _post(test_client, *, account="my isa", new_label="long-term", csrf_token=CSRF_TOKEN, **kw):
    return test_client.post(
        "/accounts/rename",
        data={"account": account, "new_account_label": new_label, "csrf_token": csrf_token},
        follow_redirects=False,
        **kw,
    )


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split()).replace("&#39;", "'")


def _form(html: str) -> str:
    match = re.search(r'<form\b[^>]*action="/accounts/rename"[^>]*>.*?</form>', html, re.S)
    assert match, "no form posting to /accounts/rename"
    return match.group(0)


def _hidden(form: str, name: str) -> str | None:
    match = re.search(rf'<input type="hidden" name="{name}" value="([^"]*)"', form)
    return match.group(1) if match else None


def _label_input(form: str) -> str:
    match = re.search(r'<input\b[^>]*name="new_account_label"[^>]*>', form)
    assert match, "no new_account_label input"
    return match.group(0)


# --- the accounts list: the Rename link and the outcome banner ---------------------


def test_each_account_links_to_its_rename_page(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = test_client.get("/accounts").text

    link = re.search(r'<a [^>]*href="/accounts/rename\?account=my%20isa"[^>]*>.*?</a>', html, re.S)
    assert link, "no rename link"
    assert _text(link.group(0)) == "Rename my isa"  # named for screen readers


@pytest.mark.parametrize(
    "renamed, kind, expected",
    [
        ("1", "success", "Account renamed."),
        ("same", "warning", "Nothing renamed. The label is unchanged."),
        ("0", "warning", "Nothing renamed. That account no longer exists."),
    ],
)
def test_accounts_page_says_how_a_rename_went(client, renamed, kind, expected):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    html = test_client.get("/accounts", params={"renamed": renamed}).text

    banner = re.search(rf'<div class="banner[^"]*" data-kind="{kind}">.*?</div>', html, re.S)
    assert banner, f"no {kind} banner"
    assert _text(banner.group(0)) == expected


def test_accounts_page_shows_no_rename_banner_by_default(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    text = _text(test_client.get("/accounts").text)

    assert "renamed" not in text.lower()


# --- the rename page ----------------------------------------------------------------


def test_rename_page_requires_login(client):
    test_client, _, _ = client

    response = _rename_page(test_client)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_rename_page_offers_the_current_label_to_edit(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    response = _rename_page(test_client)

    assert response.status_code == 200
    assert "Rename account" in _text(response.text)
    form = _form(response.text)
    assert 'method="post"' in form
    assert _hidden(form, "account") == "my isa"
    assert _hidden(form, "csrf_token") == CSRF_TOKEN
    field = _label_input(form)
    assert 'value="my isa"' in field
    assert 'maxlength="100"' in field
    assert "required" in field
    assert re.search(r'<label for="new_account_label">New label</label>', form)
    assert re.search(r'<button type="submit" class="btn btn-primary">Save', form)
    assert re.search(r'<a [^>]*href="/accounts"[^>]*>Cancel</a>', form)


def test_rename_page_says_the_transactions_follow_the_account(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    text = _text(_rename_page(test_client).text)

    assert "Its transactions, holdings and returns keep their place under the new label." in text


def test_rename_page_unknown_account_renders_404(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    response = _rename_page(test_client, account="someone-elses")

    assert response.status_code == 404
    assert "Account not found" in response.text


def test_rename_page_still_offers_the_rename_when_accounts_cant_be_listed(client):
    """An outage never claims a real account doesn't exist; portfolio will say if it doesn't."""
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.list_accounts_error = PortfolioUnavailable("down")

    response = _rename_page(test_client)

    assert response.status_code == 200
    assert _hidden(_form(response.text), "account") == "my isa"


def test_rename_page_requires_an_account(client):
    test_client, fake_auth, _ = client
    _logged_in(test_client, fake_auth)

    assert test_client.get("/accounts/rename").status_code == 422


# --- the POST -----------------------------------------------------------------------


def test_rename_requires_login(client):
    test_client, _, fake_portfolio = client

    response = _post(test_client)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert fake_portfolio.renames == []


def test_rename_rejects_a_bad_csrf_token(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    response = _post(test_client, csrf_token="forged")

    assert response.status_code == 400
    assert "Couldn't rename." in _text(response.text)
    assert fake_portfolio.renames == []


def test_rename_renames_this_users_account_and_goes_back_to_the_list(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)

    response = _post(test_client, account="my isa", new_label="long-term")

    assert fake_portfolio.renames == [("u1", "my isa", "long-term")]
    assert response.status_code == 303
    # The label isn't echoed back through the query string, so a crafted link can't put words
    # in the banner.
    assert response.headers["location"] == "/accounts?renamed=1"


def test_rename_to_the_same_label_says_nothing_changed(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_result = AccountRenameResult(status="nothing_to_do", accounts_renamed=0)

    response = _post(test_client, new_label="my isa")

    assert response.headers["location"] == "/accounts?renamed=same"


def test_rename_of_an_account_already_gone_says_nothing_was_renamed(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_error = AccountNotFound("gone")

    response = _post(test_client)

    assert response.status_code == 303
    assert response.headers["location"] == "/accounts?renamed=0"


def test_rename_onto_a_taken_label_keeps_what_was_typed(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_error = AccountLabelConflict("taken")

    response = _post(test_client, new_label="brokerage")

    assert response.status_code == 409
    assert "Couldn't rename. You already have an account with that label." in _text(response.text)
    form = _form(response.text)
    assert _hidden(form, "account") == "my isa"
    assert 'value="brokerage"' in _label_input(form)


def test_rename_refused_by_portfolio_shows_its_message(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_error = InvalidPortfolioRequest("account label must not be blank")

    response = _post(test_client, new_label="   ")

    assert response.status_code == 422
    assert "Couldn't rename. account label must not be blank" in _text(response.text)


def test_rename_refused_over_htmx_swaps_only_the_error(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_error = AccountLabelConflict("taken")

    response = _post(test_client, headers={"HX-Request": "true"})

    assert response.status_code == 409
    assert response.headers["X-Form-Error"] == "true"
    assert "You already have an account with that label." in response.text
    assert "<form" not in response.text


def test_rename_while_portfolio_is_down_says_so(client):
    test_client, fake_auth, fake_portfolio = client
    _logged_in(test_client, fake_auth)
    fake_portfolio.rename_error = PortfolioUnavailable("down")

    response = _post(test_client)

    assert response.status_code >= 500
    assert "Couldn't rename." in _text(response.text)
    assert _hidden(_form(response.text), "account") == "my isa"
