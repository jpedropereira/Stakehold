"""Pedro settings for AI-processing consent, model choice, and answer language.

The browser submits each setting independently. Web validates CSRF and delegates a token with
the write scope for that setting. If a save response is lost, web reads back the choice.
"""

import logging

from fastapi import APIRouter, Depends, Form, Query, Request, Response, status
from shared.delegated_token import (
    CONSENT_WRITE_SCOPE,
    MODEL_PREFERENCE_WRITE_SCOPE,
    PREFERENCES_WRITE_SCOPE,
)
from web.agent_client.base import AgentClient, ConsentState
from web.agent_client.errors import AgentClientError, UnsupportedModel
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
_MODEL_NAMES = {
    "anthropic:claude-haiku-5-5": "Haiku 5.5",
    "anthropic:claude-sonnet-5-5": "Sonnet 5.5",
    "anthropic:claude-opus-5-5": "Opus 5.5",
    "openai:gpt-6-luna": "GPT-6 Luna",
    "openai:gpt-6.1-terra": "GPT-6.1 Terra",
    "openai:gpt-6.2-sol": "GPT-6.2 Sol",
}

# The version of templates/partials/_consent_text.html, stored by agent with each choice
# (consent_changes.text_version). The form posts it back, so a choice made on a page opened before
# the text changed is refused rather than recorded under words the user never saw. Bump it
# whenever that text changes; a test pins the two.
CONSENT_TEXT_VERSION = "consent-v2"

# What this page offers. agent also accepts `local_only`, which waits for a local model.
OFFERED = ("off", "cloud_allowed")
LANGUAGES = {"en": "English", "pt": "Português"}

_NOT_CONFIGURED = "not_configured"
_UNAVAILABLE = "unavailable"
_NOT_SAVED = "Your choice wasn't saved. Try again in a moment."
_NOT_CONFIRMED = (
    "We couldn't confirm your choice was saved. Open Settings again to check it before you use "
    "Pedro."
)
_TEXT_CHANGED = "The text on this page has changed. Open Settings again, read it, then choose."
_NOT_SET_UP = "Pedro isn't set up on this deployment."


async def _read_consent(
    request: Request, auth_client: AuthClient, agent_client: AgentClient
) -> tuple[ConsentState | None, str | None]:
    """The choice in force, or None and why not."""
    # Before asking auth for a token, whose failure would hide that there's nothing to retry.
    if not agent_client.configured:
        return None, _NOT_CONFIGURED
    try:
        token = await auth_client.delegate_token(cookie_header=request.headers.get("cookie", ""))
        return await agent_client.get_consent(token=token), None
    except (AuthClientError, AgentClientError) as exc:
        logger.warning("settings: couldn't read AI-processing consent: %s", type(exc).__name__)
        return None, _UNAVAILABLE


async def _page_context(
    request: Request, auth_client: AuthClient, agent_client: AgentClient
) -> dict:
    consent = model_preference = language = None
    problem = _NOT_CONFIGURED
    if agent_client.configured:
        problem = _UNAVAILABLE
        try:
            token = await auth_client.delegate_token(
                cookie_header=request.headers.get("cookie", "")
            )
        except AuthClientError as exc:
            logger.warning("settings: couldn't delegate read access: %s", type(exc).__name__)
        else:
            try:
                consent = await agent_client.get_consent(token=token)
                problem = None
            except AgentClientError as exc:
                logger.warning(
                    "settings: couldn't read AI-processing consent: %s", type(exc).__name__
                )
            try:
                model_preference = await agent_client.get_model_preference(token=token)
            except AgentClientError as exc:
                logger.warning(
                    "settings: couldn't read the model preference: %s", type(exc).__name__
                )
            try:
                language = await agent_client.get_reply_language(token=token)
            except AgentClientError as exc:
                logger.warning("settings: couldn't read answer language: %s", type(exc).__name__)
    return {
        "reply_language": language,
        "language_options": LANGUAGES,
        "language_configured": agent_client.configured,
        "consent": consent,
        "consent_problem": problem,
        "model_preference": model_preference,
        "model_names": _MODEL_NAMES,
        "nav_active": "settings",
        "text_version": CONSENT_TEXT_VERSION,
    }


@router.get("/settings/pedro")
async def settings_page(
    request: Request,
    response: Response,
    saved: str | None = Query(default=None),
    model_saved: str | None = Query(default=None),
    language_saved: str | None = Query(default=None),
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
            "saved": saved == "1" and context["consent"] is not None,
            "language_saved": language_saved == "1" and context["reply_language"] is not None,
            "model_saved": model_saved == "1" and context["model_preference"] is not None,
            **context,
        },
    )


@router.post("/settings/pedro/ai-processing")
async def ai_processing_submit(
    request: Request,
    response: Response,
    # default="", not Form(...) -- see routes.accounts_submit.
    policy: str = Form(default=""),
    text_version: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
):
    """Saves the choice and goes back to the page. Any refusal or failure re-renders the page.

    When agent's answer to the save is lost, consent is read again: if it shows this choice under
    this text, it's saved. If not, the save may still arrive, so the page says only that it
    couldn't be confirmed."""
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

    if text_version != CONSENT_TEXT_VERSION:
        logger.warning("ai_processing: refused a choice made under another consent text.")
        return await refuse(_TEXT_CHANGED, status.HTTP_409_CONFLICT)

    if not agent_client.configured:
        logger.warning("ai_processing: agent is not configured, nothing saved.")
        return await refuse(_NOT_SET_UP, status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        token = await auth_client.delegate_token(
            cookie_header=request.headers.get("cookie", ""), scope=CONSENT_WRITE_SCOPE
        )
    except AuthClientError as exc:
        logger.warning("ai_processing: not saved, %s.", type(exc).__name__)
        return await refuse(_NOT_SAVED, status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        await agent_client.set_consent(
            token=token, policy=policy, text_version=CONSENT_TEXT_VERSION
        )
    except AgentClientError as exc:
        logger.warning("ai_processing: save not confirmed, %s.", type(exc).__name__)
        stored, _ = await _read_consent(request, auth_client, agent_client)
        if stored is None or (stored.policy, stored.text_version) != (policy, CONSENT_TEXT_VERSION):
            return await refuse(_NOT_CONFIRMED, status.HTTP_503_SERVICE_UNAVAILABLE)

    logger.info("ai_processing: saved policy=%s text_version=%s.", policy, CONSENT_TEXT_VERSION)
    return _redirect(request, response, "/settings/pedro?saved=1")


@router.post("/settings/pedro/model")
async def model_submit(
    request: Request,
    response: Response,
    model_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
):
    page_context = {"user": user, "model_form_error": True}
    cookie = request.headers.get("cookie", "")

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
        "pedro_model",
        csrf_token,
        extra_context_loader=load_page_context,
        **page_context,
    )
    if csrf_error is not None:
        return csrf_error
    if not model_id or len(model_id) > 100:
        return await refuse("Choose one of the models shown.", status.HTTP_400_BAD_REQUEST)
    if not agent_client.configured:
        return await refuse(_NOT_SET_UP, status.HTTP_503_SERVICE_UNAVAILABLE)

    choice = None if model_id == "default" else model_id
    try:
        token = await auth_client.delegate_token(
            cookie_header=cookie, scope=MODEL_PREFERENCE_WRITE_SCOPE
        )
    except AuthClientError as exc:
        logger.warning("pedro_model: not saved, %s.", type(exc).__name__)
        return await refuse(_NOT_SAVED, status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        await agent_client.set_model_preference(token=token, model_id=choice)
    except UnsupportedModel:
        return await refuse(
            "Model choices have changed. Open Settings and choose again.",
            status.HTTP_400_BAD_REQUEST,
        )
    except AgentClientError as exc:
        logger.warning("pedro_model: save not confirmed, %s.", type(exc).__name__)
        try:
            read_token = await auth_client.delegate_token(cookie_header=cookie)
            stored = await agent_client.get_model_preference(token=read_token)
        except AuthClientError, AgentClientError:
            stored = None
        if stored is None or stored.preferred_model_id != choice:
            return await refuse(
                "We couldn't confirm your model choice was saved. Open Settings again to check it.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
    return _redirect(request, response, "/settings/pedro?model_saved=1#pedro-model")


@router.post("/settings/pedro/reply-language")
async def reply_language_submit(
    request: Request,
    response: Response,
    reply_language: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
):
    page_context = {"user": user, "language_error": True}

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
        "reply_language",
        csrf_token,
        extra_context_loader=load_page_context,
        **page_context,
    )
    if csrf_error is not None:
        return csrf_error
    if reply_language not in LANGUAGES:
        return await refuse("Choose English or Português.", status.HTTP_400_BAD_REQUEST)
    if not agent_client.configured:
        return await refuse(_NOT_SET_UP, status.HTTP_503_SERVICE_UNAVAILABLE)

    cookie_header = request.headers.get("cookie", "")
    try:
        token = await auth_client.delegate_token(
            cookie_header=cookie_header, scope=PREFERENCES_WRITE_SCOPE
        )
    except AuthClientError as exc:
        logger.warning("reply_language: couldn't delegate write: %s", type(exc).__name__)
        return await refuse(_NOT_SAVED, status.HTTP_503_SERVICE_UNAVAILABLE)

    try:
        await agent_client.set_reply_language(token=token, language=reply_language)
    except AgentClientError as exc:
        logger.warning("reply_language: save response lost: %s", type(exc).__name__)
        try:
            token = await auth_client.delegate_token(cookie_header=cookie_header)
            stored = await agent_client.get_reply_language(token=token)
        except AuthClientError, AgentClientError:
            stored = None
        if stored != reply_language:
            return await refuse(
                "Couldn't confirm your answer language was saved. Open Settings again to check.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
    return _redirect(request, response, "/settings/pedro?language_saved=1")
