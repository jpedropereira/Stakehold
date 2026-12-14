"""Who may call agent's API, and for which user.

Every route but `/health` needs **both** credentials (docs/architecture.md, "Identity and
authorization"):

- `X-Internal-Secret` proves the caller is `web`. A delegated token leaked from a log is then
  still useless against agent from another container on `stakehold-net`.
- `Authorization: Bearer <delegated token>` says which user. Its verified `sub` is the **only**
  source of `user_id` in agent: no route takes a user id from the request.

The secret is checked first, so an unauthenticated caller never makes agent fetch auth's keys.

Settings and the verifier come from `app.state`, set once in `create_app()`, so tests can build an
app without env vars or a network.
"""

import logging
import secrets
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

import anyio.to_thread
from fastapi import Header, HTTPException, Request, status
from shared.delegated_token import (
    CONSENT_WRITE_SCOPE,
    MODEL_PREFERENCE_WRITE_SCOPE,
    PREFERENCES_WRITE_SCOPE,
    DelegatedTokenVerifier,
    JwksUnavailable,
    TokenRejected,
)

logger = logging.getLogger(__name__)

# RFC 6750: a 401 for a bearer credential names the scheme it wants.
_BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


@dataclass(frozen=True)
class Caller:
    """The user a request acts for, from a verified delegated token.

    `token` is kept for the request's `ToolContext` (PD-22), which forwards it to `portfolio`. It
    is left out of `repr`, so logging a `Caller` can't leak it. It never goes into model context,
    logs or traces.
    """

    user_id: UUID
    token: str = field(repr=False)


async def authenticate(
    request: Request,
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
    authorization: str | None = Header(default=None),
) -> Caller:
    return await _authenticate(request, x_internal_secret, authorization)


async def authenticate_consent_write(
    request: Request,
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
    authorization: str | None = Header(default=None),
) -> Caller:
    """For saving consent: a token with `consent:write`, which the chat's token lacks."""
    return await _authenticate(
        request, x_internal_secret, authorization, required_scope=CONSENT_WRITE_SCOPE
    )


async def authenticate_model_preference_write(
    request: Request,
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
    authorization: str | None = Header(default=None),
) -> Caller:
    return await _authenticate(
        request, x_internal_secret, authorization, required_scope=MODEL_PREFERENCE_WRITE_SCOPE
    )


async def authenticate_preferences_write(
    request: Request,
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
    authorization: str | None = Header(default=None),
) -> Caller:
    return await _authenticate(
        request, x_internal_secret, authorization, required_scope=PREFERENCES_WRITE_SCOPE
    )


async def _authenticate(
    request: Request,
    x_internal_secret: str | None,
    authorization: str | None,
    *,
    required_scope: str | None = None,
) -> Caller:
    settings = request.app.state.settings
    verifier: DelegatedTokenVerifier = request.app.state.token_verifier

    _check_internal_secret(settings.internal_secret, x_internal_secret)
    token = _bearer_token(authorization)

    try:
        # A thread, not a direct call: a JWKS refetch is a blocking httpx call, which would stall
        # the event loop for every other request. JwksCache is safe to share across threads.
        verify = partial(verifier.verify, token, required_scope=required_scope)
        verified = await anyio.to_thread.run_sync(verify)
    except TokenRejected as exc:
        # The verifier has logged the reason; the message never carries the token.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"delegated token rejected: {exc.reason}",
            headers=_BEARER_CHALLENGE,
        ) from exc
    except JwksUnavailable as exc:
        # auth being unreachable says nothing about the token; a 401 would tell web a good token
        # is bad.
        logger.warning("auth's verification keys are unavailable: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "auth's verification keys are unavailable"
        ) from exc
    return Caller(user_id=verified.user_id, token=token)


def _check_internal_secret(expected: str | None, sent: str | None) -> None:
    if not expected:
        # create_app() refuses to start without one; this covers a settings object swapped in
        # after startup. Fail closed rather than accept every caller.
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "AGENT_INTERNAL_SECRET is not configured"
        )
    # Compared as UTF-8 bytes, not str: Starlette decodes header bytes as latin-1, and
    # secrets.compare_digest raises TypeError for any str character above ASCII, which would turn
    # a refused caller into a 500.
    if sent is None or not secrets.compare_digest(sent.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing internal secret")


def _bearer_token(authorization: str | None) -> str:
    if authorization is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "a delegated token is required",
            headers=_BEARER_CHALLENGE,
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Authorization must be 'Bearer <token>'",
            headers=_BEARER_CHALLENGE,
        )
    return token
