"""Minting the short-lived, single-scope token `web` hands to `agent` for one request.

Pure: the clock and the key are passed in. The claim set is agent/docs/architecture.md's
"Identity and authorization: the delegated token", plus `iss` and `iat`, which the shared
verifier (`shared.delegated_token`) checks.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import jwt
from auth.signing import SigningKey

# The claim contract lives in shared, next to the verifier that checks it, so the two can't drift.
from shared.delegated_token import (
    ALGORITHM,
    AUDIENCE_BY_SCOPE,
    AUTHORIZED_PARTY,
    ISSUER,
    SCOPE,
)


@dataclass(frozen=True)
class DelegatedToken:
    # repr=False: the token is a bearer credential, so it must not reach a log line or traceback
    # through an accidental `%r`.
    token: str = field(repr=False)
    expires_in: int
    jti: str


def mint(
    key: SigningKey,
    *,
    user_id: uuid.UUID,
    now: datetime,
    ttl_seconds: int,
    scope: str = SCOPE,
) -> DelegatedToken:
    """KeyError for a scope outside the contract."""
    issued_at = int(now.timestamp())
    jti = uuid.uuid4().hex
    claims = {
        "iss": ISSUER,
        "sub": str(user_id),
        "aud": list(AUDIENCE_BY_SCOPE[scope]),
        "azp": AUTHORIZED_PARTY,
        "scope": scope,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
        "jti": jti,
    }
    token = jwt.encode(
        claims, key.private_key, algorithm=ALGORITHM, headers={"kid": key.kid, "typ": "JWT"}
    )
    return DelegatedToken(token=token, expires_in=ttl_seconds, jti=jti)
