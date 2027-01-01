"""The settings page and its AI-processing section (PD-26): what it says leaves the deployment,
the choice in force, saving `off` and `cloud_allowed` through agent, and what happens when agent
is down or not configured.

Like test_account_rename_pages.py, this file carries its own minimal fakes.
"""

import hashlib
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.agent_client.base import ConsentState, ModelOption, ModelPreferenceState
from web.agent_client.errors import AgentUnavailable
from web.api import settings_page
from web.api.app import create_app
from web.api.deps import get_agent_client, get_auth_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import AuthUnavailable, SessionInvalid
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
CSRF_TOKEN = "csrf-tok"
TOKEN = "delegated-jwt"
WRITE_TOKEN = "consent-write-jwt"
HAIKU = "anthropic:claude-haiku-5-5"
SONNET = "anthropic:claude-sonnet-5-5"
OPUS = "anthropic:claude-opus-5-5"
MODEL_OPTIONS = (
    ModelOption(HAIKU, Decimal("0.10"), Decimal("0.50")),
    ModelOption(SONNET, Decimal("2"), Decimal("10")),
    ModelOption(OPUS, Decimal("4"), Decimal("20")),
)
_TEMPLATES = Path(settings_page.__file__).resolve().parents[1] / "templates"


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None
        self.delegate_error: Exception | None = None
        self.delegated: list[str] = []
        self.scopes: list[str | None] = []

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result

    async def delegate_token(self, *, cookie_header, scope=None):
        self.scopes.append(scope)
        self.delegated.append(cookie_header)
        if self.delegate_error:
            raise self.delegate_error
        return TOKEN if scope is None else WRITE_TOKEN


class FakeAgentClient:
    configured = True

    def __init__(self):
        self.state = ConsentState(policy="off", text_version=None, set_at=None)
        self.get_error: Exception | None = None
        self.set_error: Exception | None = None
        # agent stored the choice, then its answer was lost.
        self.stores_before_error = False
        self.saved: list[tuple] = []
        self.preferred_model_id = None
        self.model_saved: list[tuple] = []
        self.default_model_id = HAIKU
        self.model_options = MODEL_OPTIONS
        self.model_read_error = None
        self.model_write_error = None
        self.language = "en"
        self.lose_language_response = False

    async def get_reply_language(self, *, token):
        return self.language

    async def set_reply_language(self, *, token, language):
        self.language = language
        if self.lose_language_response:
            raise AgentUnavailable("lost response")

    async def get_consent(self, *, token):
        if self.get_error:
            raise self.get_error
        return self.state

    async def set_consent(self, *, token, policy, text_version):
        self.saved.append((token, policy, text_version))
        if self.set_error and not self.stores_before_error:
            raise self.set_error
        self.state = ConsentState(
            policy=policy, text_version=text_version, set_at=datetime(2026, 12, 2, tzinfo=UTC)
        )
        if self.set_error:
            raise self.set_error
        return self.state

    async def get_model_preference(self, *, token):
        if self.model_read_error:
            raise self.model_read_error
        return ModelPreferenceState(
            self.preferred_model_id, self.default_model_id, self.model_options
        )

    async def set_model_preference(self, *, token, model_id):
        self.model_saved.append((token, model_id))
        if self.model_write_error and not self.stores_before_error:
            raise self.model_write_error
        self.preferred_model_id = model_id
        if self.model_write_error:
            raise self.model_write_error
        return ModelPreferenceState(model_id, self.default_model_id, self.model_options)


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
    """A deployment with no agent: the client create_app builds for one."""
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


def _save(
    test_client,
    policy,
    *,
    csrf_token=CSRF_TOKEN,
    text_version=settings_page.CONSENT_TEXT_VERSION,
    **headers,
):
    return test_client.post(
        "/settings/pedro/ai-processing",
        data={"policy": policy, "csrf_token": csrf_token, "text_version": text_version},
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
    html = client.get("/settings/pedro").text

    assert "AI processing" in html
    assert "Anthropic" in html
    for sent in ("instructions", "conversation", "the page you're on", "your holdings, every time"):
        assert sent in html
    assert "account labels and ticker symbols" in html
    assert "Stakehold doesn't add your email, your name or your user id." in html


def test_a_user_who_never_chose_sees_off_checked(client):
    html = client.get("/settings/pedro").text

    assert _checked(html) == ["off"]
    assert "You haven't chosen yet" in html


def test_a_user_who_allowed_cloud_sees_it_checked_with_the_date(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="cloud_allowed",
        text_version="consent-v1",
        set_at=datetime(2026, 11, 30, 9, 0, tzinfo=UTC),
    )

    html = client.get("/settings/pedro").text

    assert _checked(html) == ["cloud_allowed"]
    assert "2026-11-30" in html


def test_a_user_who_switched_off_sees_off_checked(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="off", text_version="consent-v1", set_at=datetime(2026, 12, 1, tzinfo=UTC)
    )

    assert _checked(client.get("/settings/pedro").text) == ["off"]


def test_local_only_is_not_offered(client):
    assert 'value="local_only"' not in client.get("/settings/pedro").text


def test_the_page_reads_consent_with_a_token_minted_from_the_session(client, fake_auth):
    client.get("/settings/pedro")

    assert fake_auth.delegated and "stakehold_session=tok" in fake_auth.delegated[-1]


def test_the_page_needs_a_session(client, fake_auth):
    fake_auth.validate_result = None

    response = client.get("/settings/pedro", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_the_menu_link_is_current_on_the_settings_page(client):
    assert (
        '<a href="/settings/pedro" aria-current="page">Settings</a>'
        in client.get("/settings/pedro").text
    )


# -- saving -------------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", ["off", "cloud_allowed"])
def test_saving_a_choice_sends_it_with_the_text_version_and_goes_back(client, fake_agent, policy):
    response = _save(client, policy)

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/pedro?saved=1"
    assert fake_agent.saved == [(WRITE_TOKEN, policy, settings_page.CONSENT_TEXT_VERSION)]


@pytest.mark.parametrize("policy", ["off", "cloud_allowed"])
def test_after_saving_the_page_shows_the_choice_and_says_so(client, policy):
    html = client.get(_save(client, policy).headers["location"]).text

    assert _checked(html) == [policy]
    assert "Saved." in html


def test_saving_over_htmx_redirects_the_browser(client):
    response = _save(client, "cloud_allowed", **{"HX-Request": "true"})

    assert response.headers["HX-Redirect"] == "/settings/pedro?saved=1"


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


def test_the_write_permission_is_asked_for_only_when_saving(client, fake_auth):
    client.get("/settings/pedro")
    assert fake_auth.scopes == [None]

    _save(client, "cloud_allowed")
    assert fake_auth.scopes == [None, "consent:write"]


# -- agent down or not configured ---------------------------------------------------------------


@pytest.mark.parametrize("error", [AgentUnavailable("down")])
def test_when_consent_can_t_be_read_the_form_is_disabled(client, fake_agent, error, caplog):
    fake_agent.get_error = error

    response = client.get("/settings/pedro")

    assert response.status_code == 200
    assert "Couldn't load your choice." in response.text
    assert "<fieldset disabled" in response.text
    assert _checked(response.text) == []
    assert TOKEN not in caplog.text


def test_when_a_token_can_t_be_minted_the_form_is_disabled(client, fake_auth):
    fake_auth.delegate_error = AuthUnavailable("down")

    assert "<fieldset disabled" in client.get("/settings/pedro").text


def test_when_a_token_can_t_be_minted_the_save_says_nothing_was_saved(
    client, fake_auth, fake_agent
):
    fake_auth.delegate_error = AuthUnavailable("down")

    response = _save(client, "cloud_allowed")

    assert response.status_code == 503
    assert "Couldn't save." in _text(response.text)
    assert "Your choice wasn't saved." in _text(response.text)
    assert fake_agent.saved == []


@pytest.mark.parametrize("read_error", [None, AgentUnavailable("down")])
def test_a_save_that_can_t_be_confirmed_never_says_it_wasn_t_saved(client, fake_agent, read_error):
    """agent may still store the choice after web stops waiting for its answer."""
    fake_agent.set_error = AgentUnavailable("timed out")
    fake_agent.get_error = read_error

    response = _save(client, "cloud_allowed", **{"HX-Request": "true"})

    assert response.status_code == 503
    assert "We couldn't confirm your choice was saved." in _text(response.text)
    assert "wasn't saved" not in _text(response.text)


def test_a_choice_stored_before_the_answer_was_lost_counts_as_saved(client, fake_agent):
    fake_agent.set_error = AgentUnavailable("timed out")
    fake_agent.stores_before_error = True

    response = _save(client, "cloud_allowed")

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/pedro?saved=1"


def test_the_same_choice_under_an_older_text_does_not_count_as_saved(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="cloud_allowed", text_version="consent-v0", set_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    fake_agent.set_error = AgentUnavailable("timed out")

    assert _save(client, "cloud_allowed").status_code == 503


# -- the version of the text the user read ------------------------------------------------------


def test_the_form_carries_the_version_of_the_text_it_shows(client):
    html = client.get("/settings/pedro").text

    assert (
        f'<input type="hidden" name="text_version" value="{settings_page.CONSENT_TEXT_VERSION}">'
        in html
    )


@pytest.mark.parametrize("policy", ["off", "cloud_allowed"])
@pytest.mark.parametrize("text_version", ["consent-v0", ""])
def test_a_choice_made_under_another_text_is_refused(client, fake_agent, policy, text_version):
    response = _save(client, policy, text_version=text_version)

    assert response.status_code == 409
    assert fake_agent.saved == []
    assert "The text on this page has changed." in _text(response.text)


# -- "Saved." -----------------------------------------------------------------------------------


def test_saved_sits_where_the_next_saves_error_replaces_it(client):
    html = client.get("/settings/pedro?saved=1").text

    slot = re.search(r'<div id="form-errors"[^>]*>(.*?)<input', html, re.S).group(1)
    assert "Saved." in slot
    assert html.count("Saved.") == 1


def test_saved_is_not_shown_when_the_choice_can_t_be_read(client, fake_agent):
    fake_agent.get_error = AgentUnavailable("down")

    assert "Saved." not in client.get("/settings/pedro?saved=1").text


def test_saved_is_not_shown_without_agent(unconfigured):
    assert "Saved." not in unconfigured.get("/settings/pedro?saved=1").text


# -- a choice the page doesn't offer ------------------------------------------------------------


def test_a_stored_local_only_choice_is_named(client, fake_agent):
    fake_agent.state = ConsentState(
        policy="local_only", text_version="consent-v1", set_at=datetime(2026, 11, 30, tzinfo=UTC)
    )

    html = client.get("/settings/pedro").text

    assert _checked(html) == []
    assert "Your choice is Local models only" in _text(html)
    assert "2026-11-30" in html


# -- not configured -----------------------------------------------------------------------------


def test_without_agent_a_failing_auth_does_not_hide_the_reason(unconfigured, fake_auth):
    fake_auth.delegate_error = AuthUnavailable("down")

    assert "Pedro isn't set up on this deployment." in unconfigured.get("/settings/pedro").text
    saved = _save(unconfigured, "cloud_allowed")
    assert saved.status_code == 503
    assert "Couldn't save. Pedro isn't set up on this deployment." in _text(saved.text)


def test_without_agent_the_page_says_pedro_is_not_set_up(unconfigured):
    response = unconfigured.get("/settings/pedro")

    assert response.status_code == 200
    assert "Pedro isn't set up on this deployment." in response.text
    assert 'name="policy"' not in response.text


def test_without_agent_saving_is_refused(unconfigured):
    response = _save(unconfigured, "cloud_allowed")

    assert response.status_code == 503
    assert "Pedro isn't set up on this deployment." in _text(response.text)


# -- the copy ------------------------------------------------------------------------


def test_the_consent_text_is_pinned_to_its_version():
    """agent stores CONSENT_TEXT_VERSION with each choice, as the text the user was shown. If you
    change the consent text, bump the version and then update this hash, so a stored choice never
    points at words it wasn't made under."""
    text = (_TEMPLATES / "partials" / "_consent_text.html").read_bytes()

    assert (settings_page.CONSENT_TEXT_VERSION, hashlib.sha256(text).hexdigest()) == (
        "consent-v2",
        # A content hash, not a secret.
        # pragma: allowlist nextline secret
        "8ce2fed4b7d8c59e22e135bbc1d8c5e3c0fc05134e6e82a4b139de6fc2a45979",
    )


def _save_model(client, model_id, *, csrf_token=CSRF_TOKEN, headers=None):
    return client.post(
        "/settings/pedro/model",
        data={"model_id": model_id, "csrf_token": csrf_token},
        headers=headers,
        follow_redirects=False,
    )


def test_shows_model_options_and_rates_with_consent_off(client):
    html = client.get("/settings/pedro").text
    assert "Use default (Haiku" in _text(html)
    assert "$0.10" in html and "$10" in html and "$20" in html
    assert "Pedro can answer when AI processing is allowed." in html
    assert 'value="default" checked' in html


def test_saves_and_resets_the_model_without_saving_consent(client, fake_auth, fake_agent):
    assert (
        _save_model(client, OPUS).headers["location"] == "/settings/pedro?model_saved=1#pedro-model"
    )
    assert fake_auth.scopes == ["model_preference:write"]
    assert fake_agent.model_saved == [(WRITE_TOKEN, OPUS)]
    assert fake_agent.saved == []
    assert f'value="{OPUS}" checked' in client.get("/settings/pedro").text
    response = _save_model(client, "default", headers={"HX-Request": "true"})
    assert response.headers["HX-Redirect"] == "/settings/pedro?model_saved=1#pedro-model"
    assert fake_agent.model_saved[-1] == (WRITE_TOKEN, None)


def test_model_form_checks_csrf(client, fake_agent):
    response = _save_model(client, OPUS, csrf_token="invalid", headers={"HX-Request": "true"})
    assert response.status_code == 400
    assert response.headers["X-Form-Error"] == "true"
    assert fake_agent.model_saved == []


@pytest.mark.parametrize("stored", [True, False])
def test_model_save_reads_back_when_response_is_lost(client, fake_agent, stored):
    fake_agent.model_write_error = AgentUnavailable("lost response")
    fake_agent.stores_before_error = stored
    response = _save_model(client, SONNET)
    if stored:
        assert response.headers["location"] == "/settings/pedro?model_saved=1#pedro-model"
    else:
        assert response.status_code == 503
        assert "couldn't confirm" in _text(response.text)


def test_model_state_can_be_unavailable_while_consent_is_available(client, fake_agent):
    fake_agent.model_read_error = AgentUnavailable("unavailable")
    html = client.get("/settings/pedro?model_saved=1#pedro-model").text
    assert "Couldn't load your model choice." in _text(html)
    assert _checked(html) == ["off"]
    assert 'value="default"' not in html
    assert "Saved." not in html


def test_reply_language_saves_independently_of_consent(client, fake_auth, fake_agent):
    assert "Português" in client.get("/settings/pedro").text
    response = client.post(
        "/settings/pedro/reply-language",
        data={"reply_language": "pt", "csrf_token": CSRF_TOKEN},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/pedro?language_saved=1"
    assert fake_agent.language == "pt"
    assert fake_agent.state.policy == "off"
    assert fake_auth.scopes[-1] == "preferences:write"


@pytest.mark.parametrize(("language", "csrf"), [("fr", CSRF_TOKEN), ("pt", "invalid")])
def test_bad_language_submission_does_not_save(client, fake_agent, language, csrf):
    response = client.post(
        "/settings/pedro/reply-language",
        data={"reply_language": language, "csrf_token": csrf},
    )
    assert response.status_code == 400
    assert fake_agent.language == "en"


def test_language_save_recovers_a_lost_response(client, fake_agent):
    fake_agent.lose_language_response = True
    response = client.post(
        "/settings/pedro/reply-language",
        data={"reply_language": "pt", "csrf_token": CSRF_TOKEN},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert fake_agent.language == "pt"


def test_luna_default_is_distinct_from_an_explicit_haiku_choice(client, fake_agent):
    luna = "openai:gpt-6-luna"
    fake_agent.model_options += (ModelOption(luna, Decimal("0.10"), Decimal("0.50")),)
    fake_agent.state = ConsentState(
        "cloud_allowed", "consent-v2", datetime(2026, 12, 1, tzinfo=UTC)
    )
    fake_agent.default_model_id = luna
    assert _save_model(client, HAIKU).status_code == 303
    html = client.get("/settings/pedro").text
    assert "Use default (GPT-6 Luna)" in _text(html)
    assert f'value="{HAIKU}" checked' in html
    assert _save_model(client, "default").status_code == 303
    assert fake_agent.model_saved[-1] == (WRITE_TOKEN, None)
    assert 'value="default" checked' in client.get("/settings/pedro").text


def test_openai_models_are_named_and_legacy_consent_is_explained(client, fake_agent):
    fake_agent.model_options += (
        ModelOption("openai:gpt-6-luna", Decimal("0.10"), Decimal("0.50")),
        ModelOption("openai:gpt-6.1-terra", Decimal("1"), Decimal("5")),
        ModelOption("openai:gpt-6.2-sol", Decimal("2"), Decimal("10")),
    )
    fake_agent.preferred_model_id = "openai:gpt-6.1-terra"
    fake_agent.state = ConsentState(
        "cloud_allowed", "consent-v1", datetime(2026, 12, 1, tzinfo=UTC)
    )
    html = client.get("/settings/pedro").text
    assert "GPT-6 Luna" in html and "GPT-6.1 Terra" in html and "GPT-6.2 Sol" in html
    assert "OpenAI" in html and "Confirm AI processing" in html
    assert 'value="openai:gpt-6.1-terra" checked' in html


def test_saved_unavailable_model_is_explained_and_can_be_reset(client, fake_agent):
    fake_agent.preferred_model_id = "openai:gpt-6.2-sol"
    html = client.get("/settings/pedro").text
    assert "GPT-6.2 Sol is unavailable" in _text(html)
    assert 'value="openai:gpt-6.2-sol"' not in html
    assert _save_model(client, "default").status_code == 303
