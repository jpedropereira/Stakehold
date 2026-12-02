"""The settings page and its AI-processing section (PD-26): what it says leaves the deployment,
the choice in force, saving `off` and `cloud_allowed` through agent, and what happens when agent
is down or not configured.

Like test_account_rename_pages.py, this file carries its own minimal fakes.
"""

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.agent_client.base import ConsentState
from web.agent_client.errors import AgentRequestRejected, AgentUnavailable
from web.agent_client.http_client import HttpAgentClient
from web.api import settings_page
from web.api.app import create_app
from web.api.deps import get_agent_client, get_auth_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import AuthUnavailable, SessionInvalid
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
CSRF_TOKEN = "csrf-tok"
TOKEN = "delegated-jwt"
_TEMPLATES = Path(settings_page.__file__).resolve().parents[1] / "templates"


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None
        self.delegate_error: Exception | None = None
        self.delegated: list[str] = []

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result

    async def delegate_token(self, *, cookie_header):
        self.delegated.append(cookie_header)
        if self.delegate_error:
            raise self.delegate_error
        return TOKEN


class FakeAgentClient:
    def __init__(self):
        self.state = ConsentState(policy="off", text_version=None, set_at=None)
        self.get_error: Exception | None = None
        self.set_error: Exception | None = None
        self.saved: list[tuple] = []

    async def get_consent(self, *, token):
        if self.get_error:
            raise self.get_error
        return self.state

    async def set_consent(self, *, token, policy, text_version):
        self.saved.append((token, policy, text_version))
        if self.set_error:
            raise self.set_error
        self.state = ConsentState(
            policy=policy, text_version=text_version, set_at=datetime(2026, 12, 2, tzinfo=UTC)
        )
        return self.state


def _settings(**overrides) -> Settings:
    values = dict(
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
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def fake_auth():
    return FakeAuthClient()


@pytest.fixture
def fake_agent():
    return FakeAgentClient()


@pytest.fixture
def client(fake_auth, fake_agent):
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    app.dependency_overrides[get_agent_client] = lambda: fake_agent
    with TestClient(app) as test_client:
        _logged_in(test_client, fake_auth)
        yield test_client


@pytest.fixture
def unconfigured(fake_auth):
    """A deployment with no agent: get_agent_client answers None, as app.py leaves it."""
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: fake_auth
    with TestClient(app) as test_client:
        _logged_in(test_client, fake_auth)
        yield test_client


def _logged_in(test_client, fake_auth):
    user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
    fake_auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
    test_client.cookies.set("stakehold_session", "tok")
    test_client.cookies.set("stakehold_csrf", CSRF_TOKEN)


def _save(test_client, policy, *, csrf_token=CSRF_TOKEN, **headers):
    return test_client.post(
        "/settings/ai-processing",
        data={"policy": policy, "csrf_token": csrf_token},
        headers=headers,
        follow_redirects=False,
    )


def _text(html) -> str:
    """The page's words, with tags dropped and Jinja's escaped apostrophes restored."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split()).replace("&#39;", "'")


def _checked(html) -> list[str]:
    return re.findall(r'<input type="radio" name="policy" value="([a-z_]+)" [^>]*checked', html)


# -- what the page shows ------------------------------------------------------------------------


def test_the_page_says_what_leaves_the_deployment(client):
    html = client.get("/settings").text

    assert "AI processing" in html
    assert "Anthropic" in html
    for sent in ("instructions", "conversation", "the page you're on", "positions, returns"):
        assert sent in html
    assert "account labels and ticker symbols" in html
    assert "Your email, your name and your user id are not sent." in html


def test_a_user_who_never_chose_sees_off_checked(client):
    html = client.get("/settings").text

    assert _checked(html) == ["off"]
    assert "You haven't chosen yet" in html


def test_a_user_who_allowed_cloud_sees_it_checked_with_the_date(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="cloud_allowed",
        text_version="consent-v1",
        set_at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
    )

    html = client.get("/settings").text

    assert _checked(html) == ["cloud_allowed"]
    assert "2026-11-30" in html


def test_a_user_who_switched_off_sees_off_checked(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="off", text_version="consent-v1", set_at=datetime(2026, 12, 1, tzinfo=UTC)
    )

    assert _checked(client.get("/settings").text) == ["off"]


def test_local_only_is_not_offered(client):
    assert 'value="local_only"' not in client.get("/settings").text


def test_the_page_reads_consent_with_a_token_minted_from_the_session(client, fake_auth):
    client.get("/settings")

    assert fake_auth.delegated and "stakehold_session=tok" in fake_auth.delegated[-1]


def test_the_page_needs_a_session(client, fake_auth):
    fake_auth.validate_result = None

    response = client.get("/settings", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_the_menu_link_is_current_on_the_settings_page(client):
    assert '<a href="/settings" aria-current="page">Settings</a>' in client.get("/settings").text


# -- saving -------------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", ["off", "cloud_allowed"])
def test_saving_a_choice_sends_it_with_the_text_version_and_goes_back(client, fake_agent, policy):
    response = _save(client, policy)

    assert response.status_code == 303
    assert response.headers["location"] == "/settings?saved=1"
    assert fake_agent.saved == [(TOKEN, policy, settings_page.CONSENT_TEXT_VERSION)]


@pytest.mark.parametrize("policy", ["off", "cloud_allowed"])
def test_after_saving_the_page_shows_the_choice_and_says_so(client, policy):
    html = client.get(_save(client, policy).headers["location"]).text

    assert _checked(html) == [policy]
    assert "Saved." in html


def test_saving_over_htmx_redirects_the_browser(client):
    response = _save(client, "cloud_allowed", **{"HX-Request": "true"})

    assert response.headers["HX-Redirect"] == "/settings?saved=1"


@pytest.mark.parametrize("policy", ["local_only", "everything", ""])
def test_a_choice_the_page_does_not_offer_is_refused(client, fake_agent, policy):
    response = _save(client, policy)

    assert response.status_code == 400
    assert fake_agent.saved == []
    assert "Couldn't save." in _text(response.text)


def test_a_bad_csrf_token_saves_nothing(client, fake_agent):
    response = _save(client, "cloud_allowed", csrf_token="forged")

    assert response.status_code == 400
    assert fake_agent.saved == []


def test_saving_needs_a_session(client, fake_auth, fake_agent):
    fake_auth.validate_result = None

    response = _save(client, "cloud_allowed")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert fake_agent.saved == []


# -- agent down or not configured ---------------------------------------------------------------


@pytest.mark.parametrize("error", [AgentUnavailable("down"), AgentRequestRejected("401")])
def test_when_consent_can_t_be_read_the_form_is_disabled(client, fake_agent, error, caplog):
    fake_agent.get_error = error

    response = client.get("/settings")

    assert response.status_code == 200
    assert "Couldn't load your choice." in response.text
    assert "<fieldset disabled" in response.text
    assert _checked(response.text) == []
    assert TOKEN not in caplog.text


def test_when_a_token_can_t_be_minted_the_form_is_disabled(client, fake_auth):
    fake_auth.delegate_error = AuthUnavailable("down")

    assert "<fieldset disabled" in client.get("/settings").text


@pytest.mark.parametrize(
    "fail",
    [
        lambda auth, agent: setattr(agent, "set_error", AgentUnavailable("down")),
        lambda auth, agent: setattr(agent, "set_error", AgentRequestRejected("422")),
        lambda auth, agent: setattr(auth, "delegate_error", AuthUnavailable("down")),
    ],
)
def test_when_saving_fails_the_page_says_nothing_was_saved(client, fake_auth, fake_agent, fail):
    fail(fake_auth, fake_agent)

    response = _save(client, "cloud_allowed")

    assert response.status_code == 503
    assert "Couldn't save." in _text(response.text)
    assert "Your choice wasn't saved." in _text(response.text)


def test_without_agent_the_page_says_pedro_is_not_set_up(unconfigured, fake_auth):
    response = unconfigured.get("/settings")

    assert response.status_code == 200
    assert "Pedro isn't set up on this deployment." in response.text
    assert 'name="policy"' not in response.text
    assert fake_auth.delegated == []


def test_without_agent_saving_is_refused(unconfigured):
    response = _save(unconfigured, "cloud_allowed")

    assert response.status_code == 503
    assert "Pedro isn't set up on this deployment." in _text(response.text)


# -- wiring and the copy ------------------------------------------------------------------------


def test_the_app_builds_an_agent_client_only_when_agent_is_configured():
    configured = create_app(
        _settings(
            agent_api_url="http://agent.internal",
            agent_internal_secret="agent-secret",  # pragma: allowlist secret
        )
    )
    with TestClient(configured):
        assert isinstance(configured.state.agent_client, HttpAgentClient)

    bare = create_app(_settings())
    with TestClient(bare):
        assert bare.state.agent_client is None


def test_the_consent_text_is_pinned_to_its_version():
    """agent stores CONSENT_TEXT_VERSION with each choice, as the text the user was shown. If you
    change the consent text, bump the version and then update this hash, so a stored choice never
    points at words it wasn't made under."""
    text = (_TEMPLATES / "partials" / "_consent_text.html").read_bytes()

    assert (settings_page.CONSENT_TEXT_VERSION, hashlib.sha256(text).hexdigest()) == (
        "consent-v1",
        # A content hash, not a secret.
        # pragma: allowlist nextline secret
        "3b50e2afb7497fcbfe7db9ab486482e89b38741d2eaf6ddb522edcf891d6eb7d",
    )
