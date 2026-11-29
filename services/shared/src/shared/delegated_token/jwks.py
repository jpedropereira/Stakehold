"""auth's published verification keys, fetched and cached.

A small cache of our own rather than PyJWT's `PyJWKClient`: the fetch and the clock are injected,
so the refetch rules below are tested without patching a library's internals, and the HTTP call
uses httpx with an explicit timeout. PyJWT still parses the keys (`PyJWK`) and checks signatures.

- Fetched when the cache is empty or older than `ttl` (auth sends `max-age=300`).
- An unknown `kid` triggers one refetch, since it's how a rotated key shows up. Refetches are
  spaced by `refetch_cooldown`, counted from the last attempt, successful or not, so a stream of
  made-up `kid`s, or an auth outage, can't turn every request into a call to auth.
- A failed refresh keeps the keys already held: a transient outage shouldn't reject good tokens.
  `JwksUnavailable` is raised only when there's no key to use, or when the refetch for an unknown
  `kid` fails, since then the token's key can't be ruled in or out.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt
from shared.delegated_token.claims import ALGORITHM
from shared.delegated_token.errors import JwksUnavailable, UnknownKey

logger = logging.getLogger(__name__)

Fetch = Callable[[], Any]


class JwksCache:
    def __init__(
        self,
        fetch: Fetch,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = 300,
        refetch_cooldown: float = 30,
    ) -> None:
        self._fetch = fetch
        self._clock = clock
        self._ttl = ttl
        self._cooldown = refetch_cooldown
        self._keys: dict[str, jwt.PyJWK] | None = None
        self._fetched_at = 0.0
        self._attempted_at: float | None = None
        # FastAPI runs sync dependencies in a threadpool, so lookups can be concurrent.
        self._lock = threading.Lock()

    def key_for(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            now = self._clock()
            if self._keys is None:
                self._refresh(now)
            elif now - self._fetched_at >= self._ttl and not self._cooling_down(now):
                try:
                    self._refresh(now)
                except JwksUnavailable:
                    pass  # logged in _refresh; keep serving the keys already held

            key = self._keys.get(kid)
            if key is None and not self._cooling_down(now):
                self._refresh(now)
                key = self._keys.get(kid)
            if key is None:
                raise UnknownKey("no published key matches the token's kid")
            return key

    def _cooling_down(self, now: float) -> bool:
        return self._attempted_at is not None and now - self._attempted_at < self._cooldown

    def _refresh(self, now: float) -> None:
        self._attempted_at = now
        try:
            keys = _usable_keys(self._fetch())
        except JwksUnavailable as exc:
            logger.warning("JWKS fetch failed: %s", exc)
            raise
        self._keys = keys
        self._fetched_at = now
        logger.info("JWKS fetched: %d usable key(s).", len(keys))


def _usable_keys(payload: Any) -> dict[str, jwt.PyJWK]:
    if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
        raise JwksUnavailable("JWKS is not a JSON object with a list of keys")

    keys: dict[str, jwt.PyJWK] = {}
    for entry in payload["keys"]:
        if not (
            isinstance(entry, dict)
            and entry.get("kty") == "OKP"
            and entry.get("crv") == "Ed25519"
            and entry.get("use", "sig") == "sig"
            and entry.get("alg", ALGORITHM) == ALGORITHM
            and isinstance(entry.get("kid"), str)
        ):
            continue
        try:
            keys[entry["kid"]] = jwt.PyJWK(entry, algorithm=ALGORITHM)
        except jwt.PyJWTError:
            continue

    if not keys:
        raise JwksUnavailable("JWKS has no usable Ed25519 signing key")
    return keys


def http_fetcher(url: str, *, timeout: float = 2.0, client: httpx.Client | None = None) -> Fetch:
    """A fetch for `JwksCache` that GETs auth's JWKS endpoint.

    Redirects aren't followed (httpx's default), so the keys come from the configured URL only.
    `client` is for tests and connection reuse.
    """

    def fetch() -> Any:
        try:
            if client is None:
                response = httpx.get(url, timeout=timeout)
            else:
                response = client.get(url, timeout=timeout)
        except httpx.HTTPError as exc:
            raise JwksUnavailable(f"GET {url}: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise JwksUnavailable(f"GET {url}: HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise JwksUnavailable(f"GET {url}: response is not JSON") from exc

    return fetch
