"""Why a delegated token was refused, as a type per reason.

Every rejection is a `TokenRejected`, so a route dependency can answer the whole family with one
401. `JwksUnavailable` deliberately isn't one: auth being unreachable says nothing about the
token, and answering it with a 401 would tell a caller with a good token that it's bad.

Messages name the reason only. The token is a bearer credential and never goes into one.
"""


class TokenRejected(Exception):
    """The token isn't acceptable. `reason` is a short label for logs."""

    reason = "rejected"


class MalformedToken(TokenRejected):
    reason = "malformed"


class UnsupportedAlgorithm(TokenRejected):
    reason = "unsupported algorithm"


class UnknownKey(TokenRejected):
    reason = "unknown key"


class InvalidSignature(TokenRejected):
    reason = "invalid signature"


class TokenExpired(TokenRejected):
    reason = "expired"


class TokenNotYetValid(TokenRejected):
    reason = "not yet valid"


class InvalidIssuer(TokenRejected):
    reason = "invalid issuer"


class InvalidAudience(TokenRejected):
    reason = "invalid audience"


class InsufficientScope(TokenRejected):
    reason = "insufficient scope"


class InvalidSubject(TokenRejected):
    reason = "invalid subject"


class JwksUnavailable(Exception):
    """The verification keys couldn't be obtained: auth unreachable or a malformed JWKS."""
