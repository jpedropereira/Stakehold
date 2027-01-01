"""Verifying a delegated token offline, against auth's published keys.

`sub` is the only thing a verified token yields that a caller should act on: it's the user the
request is for, and agent's architecture doc makes it the only source of `user_id` on this path.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from shared.delegated_token import errors
from shared.delegated_token.claims import ALGORITHM, ISSUER, SCOPE
from shared.delegated_token.jwks import JwksCache

logger = logging.getLogger(__name__)

_REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub", "scope"]

# The jti in a rejection log line comes from a payload that failed verification, so it's
# attacker-controlled: log it only if it looks like one auth mints, never raw.
_LOGGABLE_JTI = re.compile(r"[A-Za-z0-9_-]{1,64}")

# Most specific first: InvalidSignatureError is a DecodeError, and every one is an
# InvalidTokenError.
_PYJWT_ERRORS: list[tuple[type[jwt.PyJWTError], type[errors.TokenRejected]]] = [
    (jwt.ExpiredSignatureError, errors.TokenExpired),
    (jwt.ImmatureSignatureError, errors.TokenNotYetValid),
    (jwt.InvalidAudienceError, errors.InvalidAudience),
    (jwt.InvalidIssuerError, errors.InvalidIssuer),
    (jwt.InvalidSignatureError, errors.InvalidSignature),
    (jwt.InvalidAlgorithmError, errors.UnsupportedAlgorithm),
    (jwt.exceptions.InvalidSubjectError, errors.InvalidSubject),
    (jwt.InvalidTokenError, errors.MalformedToken),
]


@dataclass(frozen=True)
class VerifiedToken:
    """What a caller may rely on from a verified token. Holds no part of the token itself, so
    its repr is safe to log."""

    user_id: uuid.UUID
    jti: str | None
    expires_at: datetime


class DelegatedTokenVerifier:
    def __init__(
        self,
        jwks: JwksCache,
        *,
        audience: str,
        required_scope: str = SCOPE,
        leeway: float = 10,
    ) -> None:
        # audience is the verifying service's own name ("agent" or "portfolio"): a token minted
        # for a different audience is refused even if it's otherwise valid.
        self._jwks = jwks
        self._audience = audience
        self._required_scope = required_scope
        self._leeway = leeway

    def verify(self, token: str, *, required_scope: str | None = None) -> VerifiedToken:
        """Raises a `TokenRejected` subclass for a bad token, or `JwksUnavailable` when auth's
        keys can't be obtained. `required_scope` replaces the verifier's own for this call."""
        try:
            return self._verify(token, required_scope or self._required_scope)
        except errors.TokenRejected as exc:
            logger.info("Delegated token rejected: %s (jti=%s).", exc.reason, _jti_for_log(token))
            raise

    def _verify(self, token: str, required_scope: str) -> VerifiedToken:
        if not isinstance(token, str):
            raise errors.MalformedToken("token is not a string")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise errors.MalformedToken("token is not a JWT") from exc

        # Checked before any key lookup, so `none` or an HMAC token never costs a JWKS fetch.
        if header.get("alg") != ALGORITHM:
            raise errors.UnsupportedAlgorithm(f"only {ALGORITHM} is accepted")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise errors.UnknownKey("token header has no kid")

        key = self._jwks.key_for(kid)
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                audience=self._audience,
                issuer=ISSUER,
                leeway=self._leeway,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            for pyjwt_error, rejection in _PYJWT_ERRORS:
                if isinstance(exc, pyjwt_error):
                    raise rejection(rejection.reason) from exc
            raise errors.MalformedToken(errors.MalformedToken.reason) from exc

        scope = claims["scope"]
        if not isinstance(scope, str) or required_scope not in scope.split():
            raise errors.InsufficientScope(f"scope {required_scope} is required")
        try:
            user_id = uuid.UUID(claims["sub"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.InvalidSubject("sub is not a UUID") from exc

        jti = claims.get("jti")
        return VerifiedToken(
            user_id=user_id,
            jti=jti if isinstance(jti, str) else None,
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        )


def _jti_for_log(token: object) -> str:
    try:
        jti = jwt.decode(token, options={"verify_signature": False}).get("jti")
    except Exception:
        return "?"
    if isinstance(jti, str) and _LOGGABLE_JTI.fullmatch(jti):
        return jti
    return "?"
