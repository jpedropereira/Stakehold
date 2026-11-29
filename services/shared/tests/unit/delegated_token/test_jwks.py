"""The JWKS cache: when it fetches, what it keeps, and how it behaves when auth can't be reached."""

import logging

import httpx
import pytest
from shared.delegated_token import JwksCache, JwksUnavailable, UnknownKey, http_fetcher

TTL = 300
COOLDOWN = 30


def _cache(fetch, clock):
    return JwksCache(fetch, clock=clock, ttl=TTL, refetch_cooldown=COOLDOWN)


def test_first_lookup_fetches_and_returns_the_key(signer, fetch, clock):
    key = _cache(fetch, clock).key_for(signer.kid)

    assert key.key_id == signer.kid
    assert fetch.calls == 1


def test_one_fetch_serves_many_lookups_within_the_ttl(signer, fetch, clock):
    cache = _cache(fetch, clock)

    for _ in range(5):
        cache.key_for(signer.kid)
        clock.advance(10)

    assert fetch.calls == 1


def test_refetches_once_the_ttl_has_passed(signer, fetch, clock):
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)

    clock.advance(TTL + 1)
    cache.key_for(signer.kid)

    assert fetch.calls == 2


def test_unknown_kid_refetches_and_finds_a_rotated_key(signer, other_signer, fetch, clock):
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)
    fetch.jwks = other_signer.jwks()
    clock.advance(COOLDOWN + 1)

    key = cache.key_for(other_signer.kid)

    assert key.key_id == other_signer.kid
    assert fetch.calls == 2


def test_unknown_kid_still_unknown_after_refetch_is_rejected(signer, fetch, clock):
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)
    clock.advance(COOLDOWN + 1)

    with pytest.raises(UnknownKey):
        cache.key_for("no-such-kid")

    assert fetch.calls == 2


def test_unknown_kid_within_the_cooldown_does_not_refetch(signer, fetch, clock):
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)

    for _ in range(10):
        with pytest.raises(UnknownKey):
            cache.key_for("sprayed-kid")
        clock.advance(1)

    assert fetch.calls == 1


def test_unknown_kid_on_a_cold_cache_fetches_only_once(fetch, clock):
    with pytest.raises(UnknownKey):
        _cache(fetch, clock).key_for("no-such-kid")

    assert fetch.calls == 1


def test_failed_fetch_on_a_cold_cache_is_unavailable(fetch, clock):
    fetch.error = JwksUnavailable("auth unreachable")

    with pytest.raises(JwksUnavailable):
        _cache(fetch, clock).key_for("anything")


def test_unavailable_is_not_a_token_rejection(fetch, clock):
    # Callers map rejections to 401 and an unreachable auth to 503; the two must not share a base.
    from shared.delegated_token import TokenRejected

    assert not issubclass(JwksUnavailable, TokenRejected)


def test_failed_refresh_after_the_ttl_keeps_serving_cached_keys(signer, fetch, clock, caplog):
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)
    fetch.error = JwksUnavailable("auth unreachable")
    clock.advance(TTL + 1)

    with caplog.at_level(logging.WARNING):
        key = cache.key_for(signer.kid)

    assert key.key_id == signer.kid
    assert "JWKS fetch failed" in caplog.text


def test_failed_fetch_starts_the_cooldown_too(signer, fetch, clock):
    # Otherwise an auth outage turns every unknown-kid request into another call to auth.
    cache = _cache(fetch, clock)
    cache.key_for(signer.kid)
    clock.advance(COOLDOWN + 1)
    fetch.error = JwksUnavailable("auth unreachable")

    with pytest.raises(JwksUnavailable):
        cache.key_for("unknown-1")
    with pytest.raises(UnknownKey):
        cache.key_for("unknown-2")

    assert fetch.calls == 2


def test_keys_other_than_ed25519_signing_keys_are_ignored(signer, fetch, clock):
    rsa_like = {"kty": "RSA", "kid": "rsa-key", "n": "AQAB", "e": "AQAB", "use": "sig"}
    encryption = dict(signer.jwk(), kid="enc-key", use="enc")
    fetch.jwks = {"keys": [rsa_like, encryption, signer.jwk()]}
    cache = _cache(fetch, clock)

    assert cache.key_for(signer.kid).key_id == signer.kid
    for kid in ("rsa-key", "enc-key"):
        with pytest.raises(UnknownKey):
            cache.key_for(kid)


def test_key_without_use_is_accepted(signer, fetch, clock):
    jwk = signer.jwk()
    del jwk["use"]
    fetch.jwks = {"keys": [jwk]}

    assert _cache(fetch, clock).key_for(signer.kid).key_id == signer.kid


@pytest.mark.parametrize(
    "payload", [[], {"keys": "not-a-list"}, {"keys": []}, {"no-keys": True}, "text"]
)
def test_malformed_or_empty_jwks_is_unavailable(payload, fetch, clock):
    fetch.jwks = payload

    with pytest.raises(JwksUnavailable):
        _cache(fetch, clock).key_for("anything")


def test_logs_each_fetch(signer, fetch, clock, caplog):
    with caplog.at_level(logging.INFO, logger="shared.delegated_token"):
        _cache(fetch, clock).key_for(signer.kid)

    assert "JWKS fetched: 1 usable key" in caplog.text


# --- http_fetcher ------------------------------------------------------------------------------

URL = "http://auth:8000/.well-known/jwks.json"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_http_fetcher_returns_the_parsed_jwks(signer):
    def handler(request):
        assert str(request.url) == URL
        return httpx.Response(200, json=signer.jwks())

    assert http_fetcher(URL, client=_client(handler))() == signer.jwks()


@pytest.mark.parametrize("status", [404, 500, 503])
def test_http_fetcher_non_200_is_unavailable(status):
    fetch = http_fetcher(URL, client=_client(lambda request: httpx.Response(status)))

    with pytest.raises(JwksUnavailable):
        fetch()


def test_http_fetcher_redirect_is_not_followed():
    def handler(request):
        return httpx.Response(302, headers={"Location": "http://elsewhere/jwks.json"})

    with pytest.raises(JwksUnavailable):
        http_fetcher(URL, client=_client(handler))()


def test_http_fetcher_invalid_json_is_unavailable():
    fetch = http_fetcher(URL, client=_client(lambda request: httpx.Response(200, text="<html>")))

    with pytest.raises(JwksUnavailable):
        fetch()


def test_http_fetcher_connection_error_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(JwksUnavailable):
        http_fetcher(URL, client=_client(handler))()
