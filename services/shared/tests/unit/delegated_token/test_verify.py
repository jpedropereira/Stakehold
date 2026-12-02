"""Verifying a delegated token: what's accepted, and the typed rejection for each way it can fail.

PyJWT checks `exp` and `iat` against the wall clock and has no clock to inject, so these tokens
are minted relative to the real time with margins far wider than a test run.
"""

import base64
import json
import logging
import time
import uuid

import jwt
import pytest
from shared.delegated_token import (
    DelegatedTokenVerifier,
    InsufficientScope,
    InvalidAudience,
    InvalidIssuer,
    InvalidSignature,
    InvalidSubject,
    JwksCache,
    JwksUnavailable,
    MalformedToken,
    TokenExpired,
    TokenNotYetValid,
    TokenRejected,
    UnknownKey,
    UnsupportedAlgorithm,
)

HOUR = 3600


@pytest.fixture
def verifier(fetch, clock):
    return DelegatedTokenVerifier(JwksCache(fetch, clock=clock), audience="portfolio")


def _now() -> int:
    return int(time.time())


def _swap_payload(token: str, **changes) -> str:
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims.update(changes)
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{forged}.{signature}"


# --- accepted ----------------------------------------------------------------------------------


def test_valid_token_returns_the_subject_as_user_id(signer, verifier, user_id):
    verified = verifier.verify(signer.mint())

    assert verified.user_id == user_id
    assert isinstance(verified.user_id, uuid.UUID)


def test_valid_token_carries_jti_and_expiry(signer, verifier):
    claims_exp = _now() + 300
    token = signer.mint(jti="abc123", exp=claims_exp)

    verified = verifier.verify(token)

    assert verified.jti == "abc123"
    assert int(verified.expires_at.timestamp()) == claims_exp


@pytest.mark.parametrize("audience", ["agent", "portfolio"])
def test_each_intended_audience_accepts_the_token(signer, fetch, clock, audience, user_id):
    verifier = DelegatedTokenVerifier(JwksCache(fetch, clock=clock), audience=audience)

    assert verifier.verify(signer.mint()).user_id == user_id


def test_scope_is_found_among_several(signer, verifier, user_id):
    assert verifier.verify(signer.mint(scope="other:thing portfolio:read")).user_id == user_id


def test_token_expired_within_the_leeway_is_accepted(signer, verifier, user_id):
    token = signer.mint(iat=_now() - 305, exp=_now() - 5)

    assert verifier.verify(token).user_id == user_id


# --- rejected ----------------------------------------------------------------------------------


def test_expired_token_is_rejected(signer, verifier):
    with pytest.raises(TokenExpired):
        verifier.verify(signer.mint(iat=_now() - HOUR - 300, exp=_now() - HOUR))


def test_token_issued_in_the_future_is_rejected(signer, verifier):
    with pytest.raises(TokenNotYetValid):
        verifier.verify(signer.mint(iat=_now() + HOUR, exp=_now() + HOUR + 300))


def test_wrong_audience_is_rejected(signer, verifier):
    with pytest.raises(InvalidAudience):
        verifier.verify(signer.mint(aud=["data-store"]))


def test_token_for_the_other_service_only_is_rejected(signer, verifier):
    with pytest.raises(InvalidAudience):
        verifier.verify(signer.mint(aud=["agent"]))


def test_wrong_issuer_is_rejected(signer, verifier):
    with pytest.raises(InvalidIssuer):
        verifier.verify(signer.mint(iss="someone-else"))


@pytest.mark.parametrize("scope", ["portfolio:write", "portfolio:readall", ""])
def test_missing_scope_is_rejected(signer, verifier, scope):
    with pytest.raises(InsufficientScope):
        verifier.verify(signer.mint(scope=scope))


def test_subject_that_is_not_a_uuid_is_rejected(signer, verifier):
    with pytest.raises(InvalidSubject):
        verifier.verify(signer.mint(sub="admin"))


@pytest.mark.parametrize("claim", ["exp", "iat", "iss", "aud", "sub", "scope"])
def test_missing_required_claim_is_rejected(signer, verifier, claim):
    with pytest.raises(MalformedToken):
        verifier.verify(signer.mint(**{claim: None}))


def test_alg_none_is_rejected_before_any_key_fetch(signer, verifier, fetch):
    token = jwt.encode(signer.claims(), None, algorithm="none", headers={"kid": signer.kid})

    with pytest.raises(UnsupportedAlgorithm):
        verifier.verify(token)

    assert fetch.calls == 0


def test_hs256_signed_with_the_public_key_is_rejected(signer, verifier):
    # The classic key-confusion attack: an HMAC "signed" with the verifier's own public key.
    token = jwt.encode(
        signer.claims(), signer.public_raw, algorithm="HS256", headers={"kid": signer.kid}
    )

    with pytest.raises(UnsupportedAlgorithm):
        verifier.verify(token)


def test_missing_kid_is_rejected(signer, verifier):
    token = jwt.encode(signer.claims(), signer.private_key, algorithm="EdDSA")

    with pytest.raises(UnknownKey):
        verifier.verify(token)


def test_unknown_kid_is_rejected(signer, verifier):
    with pytest.raises(UnknownKey):
        verifier.verify(signer.mint(headers={"kid": "not-a-published-key"}))


def test_tampered_payload_is_rejected(signer, verifier):
    token = _swap_payload(signer.mint(), sub=str(uuid.uuid4()))

    with pytest.raises(InvalidSignature):
        verifier.verify(token)


def test_signature_from_another_key_is_rejected(signer, other_signer, verifier):
    token = other_signer.mint(headers={"kid": signer.kid})

    with pytest.raises(InvalidSignature):
        verifier.verify(token)


@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c", "a.b", "...."])
def test_garbage_is_malformed(verifier, token):
    with pytest.raises(MalformedToken):
        verifier.verify(token)


def test_every_rejection_is_a_token_rejected(signer, verifier):
    with pytest.raises(TokenRejected):
        verifier.verify(signer.mint(aud=["data-store"]))


def test_auth_unreachable_surfaces_as_unavailable_not_rejected(signer, verifier, fetch):
    fetch.error = JwksUnavailable("auth unreachable")

    with pytest.raises(JwksUnavailable):
        verifier.verify(signer.mint())


# --- the token stays out of messages and logs --------------------------------------------------


def _rejected_tokens(signer, other_signer):
    return [
        signer.mint(iat=_now() - HOUR - 300, exp=_now() - HOUR),
        signer.mint(aud=["data-store"]),
        signer.mint(iss="someone-else"),
        signer.mint(scope="portfolio:write"),
        signer.mint(sub="admin"),
        signer.mint(headers={"kid": "unknown"}),
        _swap_payload(signer.mint(), sub=str(uuid.uuid4())),
        other_signer.mint(headers={"kid": signer.kid}),
    ]


def test_rejections_never_contain_the_token(signer, other_signer, verifier, caplog):
    for token in _rejected_tokens(signer, other_signer):
        with caplog.at_level(logging.DEBUG), pytest.raises(TokenRejected) as exc_info:
            verifier.verify(token)

        message = str(exc_info.value) + repr(exc_info.value)
        for part in [token, *token.split(".")]:
            assert part not in message
            assert part not in caplog.text


def test_rejection_is_logged_with_its_reason_and_jti(signer, verifier, caplog):
    token = signer.mint(jti="trace-me", aud=["data-store"])

    with caplog.at_level(logging.INFO, logger="shared.delegated_token"):
        with pytest.raises(InvalidAudience):
            verifier.verify(token)

    assert "Delegated token rejected: invalid audience" in caplog.text
    assert "jti=trace-me" in caplog.text


def test_a_call_can_require_another_scope(signer, verifier, user_id):
    token = signer.mint(scope="consent:write", aud=["agent", "portfolio"])

    assert verifier.verify(token, required_scope="consent:write").user_id == user_id
    with pytest.raises(InsufficientScope):
        verifier.verify(token)


def test_the_default_scope_does_not_satisfy_another(signer, verifier):
    with pytest.raises(InsufficientScope):
        verifier.verify(signer.mint(), required_scope="consent:write")
