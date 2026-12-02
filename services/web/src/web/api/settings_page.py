"""The settings page (PD-26). Its one section so far is AI processing: whether Pedro may send the
user's portfolio to a cloud model. PD-28 (answer language) and PD-34 (model choice) add theirs.

agent owns the choice (agent/docs/architecture.md, "Consent and model routing"). This page reads
and saves it through agent, as the user, with a delegated token minted from their session for
each request. A user who never chose is `off`. `local_only` isn't offered until there's a local
model. The page says exactly what leaves the deployment under `cloud_allowed`
(templates/partials/_consent_text.html), and every saved choice carries CONSENT_TEXT_VERSION, the
version of that text.

When agent isn't configured, the page says Pedro isn't set up. When agent or auth fails, the form
is disabled on load, and a save says nothing was saved: a choice is never guessed.
"""

import logging

from fastapi import APIRouter, Depends, Form, Query, Request, Response, status
from shared.delegated_token import CONSENT_WRITE_SCOPE
from web.agent_client.base import AgentClient, ConsentState
from web.agent_client.errors import AgentClientError, AgentNotConfigured
from web.api.csrf import ensure_csrf_cookie
from web.api.deps import (
    get_agent_client,
    get_auth_client,
    get_settings,
    get_templates,
    require_user,
)
from web.api.routes import _check_csrf, _redirect, _render, _render_form_error
from web.auth_client.base import AuthClient, AuthUser
from web.auth_client.errors import AuthClientError
from web.settings import Settings

logger = logging.getLogger(__name__)

router = APIRouter()

_TEMPLATE = "settings.html"

# The version of templates/partials/_consent_text.html, stored by agent with each choice
# (consent_changes.text_version). Bump it whenever that text changes; a test pins the two.
CONSENT_TEXT_VERSION = "consent-v1"

# What this page offers. agent also accepts `local_only`, which waits for a local model.
OFFERED = ("off", "cloud_allowed")

_NOT_CONFIGURED = "not_configured"
_UNAVAILABLE = "unavailable"
_NOT_SAVED = "Your choice wasn't saved. Try again in a moment."
_NOT_SET_UP = "Pedro isn't set up on this deployment."


async def _read_consent(
    request: Request, auth_client: AuthClient, agent_client: AgentClient
) -> tuple[ConsentState | None, str | None]:
    """The choice in force, or None and why not."""
    try:
        token = await auth_client.delegate_token(cookie_header=request.headers.get("cookie", ""))
        return await agent_client.get_consent(token=token), None
    except AgentNotConfigured:
        return None, _NOT_CONFIGURED
    except (AuthClientError, AgentClientError) as exc:
        logger.warning("settings: couldn't read AI-processing consent: %s", type(exc).__name__)
        return None, _UNAVAILABLE


async def _page_context(
    request: Request, auth_client: AuthClient, agent_client: AgentClient
) -> dict:
    consent, problem = await _read_consent(request, auth_client, agent_client)
    return {"consent": consent, "consent_problem": problem, "nav_active": "settings"}


@router.get("/settings/pedro")
async def settings_page(
    request: Request,
    response: Response,
    saved: str | None = Query(default=None),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
):
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    context = await _page_context(request, auth_client, agent_client)
    return _render(
        request,
        response,
        templates,
        _TEMPLATE,
        {
            "user": user,
            "csrf_token": csrf_token,
            "error": None,
            "saved": saved == "1",
            **context,
        },
    )


@router.post("/settings/pedro/ai-processing")
async def ai_processing_submit(
    request: Request,
    response: Response,
    # default="", not Form(...) -- see routes.accounts_submit.
    policy: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
):
    """Saves the choice and goes back to the page. Any refusal or failure re-renders the page
    with nothing saved."""
    page_context = {"user": user, "saved": False}

    async def load_page_context() -> dict:
        return await _page_context(request, auth_client, agent_client)

    async def refuse(message: str, status_code: int) -> Response:
        return await _render_form_error(
            request,
            response,
            settings,
            templates,
            _TEMPLATE,
            message,
            status_code,
            extra_context_loader=load_page_context,
            **page_context,
        )

    csrf_error = await _check_csrf(
        request,
        response,
        settings,
        templates,
        _TEMPLATE,
        "ai_processing",
        csrf_token,
        extra_context_loader=load_page_context,
        **page_context,
    )
    if csrf_error is not None:
        return csrf_error

    if policy not in OFFERED:
        logger.warning("ai_processing: refused a choice the page doesn't offer.")
        return await refuse("Choose Off or Allowed.", status.HTTP_400_BAD_REQUEST)

    try:
        token = await auth_client.delegate_token(
            cookie_header=request.headers.get("cookie", ""), scope=CONSENT_WRITE_SCOPE
        )
        await agent_client.set_consent(
            token=token, policy=policy, text_version=CONSENT_TEXT_VERSION
        )
    except AgentNotConfigured:
        logger.warning("ai_processing: agent is not configured, nothing saved.")
        return await refuse(_NOT_SET_UP, status.HTTP_503_SERVICE_UNAVAILABLE)
    except (AuthClientError, AgentClientError) as exc:
        logger.warning("ai_processing: not saved, %s.", type(exc).__name__)
        return await refuse(_NOT_SAVED, status.HTTP_503_SERVICE_UNAVAILABLE)

    logger.info("ai_processing: saved policy=%s text_version=%s.", policy, CONSENT_TEXT_VERSION)
    return _redirect(request, response, "/settings/pedro?saved=1")
