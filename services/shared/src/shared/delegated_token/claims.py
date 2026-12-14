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
# Saving the user's AI-processing consent through agent, and nothing else. portfolio is not in its
# audience, and no token carries both scopes.
CONSENT_WRITE_SCOPE = "consent:write"
MODEL_PREFERENCE_WRITE_SCOPE = "model_preference:write"
# Every scope auth mints, with the services that accept a token carrying it.
PREFERENCES_WRITE_SCOPE = "preferences:write"
AUDIENCE_BY_SCOPE = {
    SCOPE: AUDIENCE,
    CONSENT_WRITE_SCOPE: ("agent",),
    MODEL_PREFERENCE_WRITE_SCOPE: ("agent",),
    PREFERENCES_WRITE_SCOPE: ("agent",),
}
