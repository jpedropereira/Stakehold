"""Who may call portfolio's API, and for which user.

Two callers, two credentials (docs/architecture.md's "Inbound authentication"):

- **web** sends X-Internal-Secret, on every route. It decides `user_id` from a validated session,
  so the secret proves a legitimate internal caller and `user_id` is taken as sent.
- **agent** sends `Authorization: Bearer <delegated token>` (PD-10), on the read routes Pedro's
  tools use only (`routes.delegated_read_router`). The token's `sub` is the only source of
  `user_id` on that path: agent never holds the secret, so no model output can name another user.

X-Internal-Secret matches auth's inbound convention (auth/api/deps.py) rather than data-store's
Authorization: Bearer. Deliberately a separate credential from the INTERNAL_API_SECRET portfolio
itself sends outbound to data-store (settings.py's api_internal_secret vs internal_api_secret):
the two rotate independently.

Settings and the token verifier come from app.state (set once in create_app()), not a fresh
load_settings() per request -- auth's shape, not data-store's -- because create_app() takes them
as injectable arguments precisely so tests can build an app without env vars.
"""

import logging
import secrets
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from portfolio.settings import Settings
from shared.delegated_token import (
    DelegatedTokenVerifier,
    JwksUnavailable,
    TokenRejected,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InternalCaller:
    """web, which holds the internal secret. Its `user_id` comes from the request."""


@dataclass(frozen=True)
class DelegatedCaller:
    """agent, acting for one user with that user's delegated token."""

    user_id: UUID


Caller = InternalCaller | DelegatedCaller

INTERNAL_CALLER = InternalCaller()

# RFC 6750: a 401 for a bearer credential names the scheme it wants.
_BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_token_verifier(request: Request) -> DelegatedTokenVerifier | None:
    return request.app.state.token_verifier


def require_internal_secret(
    settings: Settings = Depends(get_settings),
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
) -> None:
    _check_internal_secret(settings, x_internal_secret)


def authenticate_reader(
    settings: Settings = Depends(get_settings),
    verifier: DelegatedTokenVerifier | None = Depends(get_token_verifier),
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
    authorization: str | None = Header(default=None),
) -> Caller:
    """The read routes' check: either credential, never both.

    A sync def, so FastAPI runs it in the threadpool: a JWKS refetch blocks on auth, and
    JwksCache is already safe to share across threads.
    """
    if x_internal_secret is not None and authorization is not None:
        # Neither web nor agent sends both, so a request that does is confused or probing.
        # Refusing it means there's no precedence rule to get wrong.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "send one credential, not both")
    if authorization is None:
        _check_internal_secret(settings, x_internal_secret)
        return INTERNAL_CALLER

    token = _bearer_token(authorization)
    if verifier is None:
        # 503 rather than 401: the token may be fine, this deployment just can't check it.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "delegated tokens are not accepted: PORTFOLIO_AUTH_JWKS_URL is not configured",
        )
    try:
        verified = verifier.verify(token)
    except TokenRejected as exc:
        # The verifier has logged the reason; the message never carries the token.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"delegated token rejected: {exc.reason}",
            headers=_BEARER_CHALLENGE,
        ) from exc
    except JwksUnavailable as exc:
        # auth being unreachable says nothing about the token; a 401 would tell agent a good
        # token is bad.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "auth's verification keys are unavailable"
        ) from exc
    return DelegatedCaller(user_id=verified.user_id)


def resolve_user_id(
    user_id: UUID | None = Query(default=None),
    caller: Caller = Depends(authenticate_reader),
) -> UUID:
    """The user a read route acts for.

    web must name it, as before. agent may leave it out, since the token's `sub` already names
    the user; a different user_id is refused rather than ignored, so a caller bug or an injected
    id fails visibly.
    """
    if isinstance(caller, DelegatedCaller):
        if user_id is not None and user_id != caller.user_id:
            logger.warning(
                "Delegated token for user %s asked for user %s; refused.", caller.user_id, user_id
            )
            raise HTTPException(status.HTTP_403_FORBIDDEN, "user_id does not match the token")
        return caller.user_id

    if user_id is None:
        # The same 422 body FastAPI gave when user_id was a required Query, so web sees no change.
        raise RequestValidationError(
            [{"type": "missing", "loc": ("query", "user_id"), "msg": "Field required"}]
        )
    return user_id


def _bearer_token(authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Authorization must be 'Bearer <token>'",
            headers=_BEARER_CHALLENGE,
        )
    return token


def _check_internal_secret(settings: Settings, x_internal_secret: str | None) -> None:
    if not settings.api_internal_secret:
        # A deployment that came up without PORTFOLIO_INTERNAL_SECRET set is a
        # misconfiguration, not an open endpoint -- fail the request rather than silently
        # accepting every caller. create_app() also checks this at startup; this covers a
        # settings object built after startup (e.g. a reload) slipping through.
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "PORTFOLIO_INTERNAL_SECRET is not configured"
        )
    # Compared as UTF-8 bytes, not str: Starlette decodes header bytes as latin-1, and
    # secrets.compare_digest raises TypeError for any str character above ASCII -- so a header
    # carrying a raw high byte would turn a rejected caller into a 500 instead of a 401.
    if x_internal_secret is None or not secrets.compare_digest(
        x_internal_secret.encode("utf-8"), settings.api_internal_secret.encode("utf-8")
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing internal secret")
