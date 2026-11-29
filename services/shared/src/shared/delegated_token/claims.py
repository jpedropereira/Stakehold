"""The delegated token's contract: the values `auth` mints with and every verifier checks.

Constants, not configuration, and kept here rather than in `auth`: the minter and the verifiers
must agree on them, so one definition is the only way they can't drift apart, and a
per-deployment override could only ever break verification.
"""

ALGORITHM = "EdDSA"
ISSUER = "auth"
AUDIENCE = ("agent", "portfolio")
AUTHORIZED_PARTY = "agent"
SCOPE = "portfolio:read"
