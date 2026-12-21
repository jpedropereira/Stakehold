"""Errors raised by DataStoreClient implementations. One parent, so a route can catch every failure
with a single `except DataStoreClientError`, as with portfolio_client's errors."""


class DataStoreClientError(Exception):
    """Base class for every failure calling data-store."""


class MacroSeriesNotFound(DataStoreClientError):
    """data-store returned 404: it has no stored rates for that series (never ingested, or
    ingested with no rates calculated yet)."""


class DataStoreUnavailable(DataStoreClientError):
    """data-store could not be reached, timed out, rejected the internal secret, or returned an
    unexpected or malformed response."""


class DataStoreNotConfigured(DataStoreClientError):
    """web has no data-store settings (WEB_DATA_STORE_API_URL / WEB_DATA_STORE_INTERNAL_SECRET),
    so nothing was asked. Its own class so a page says "not set up", not "couldn't load"."""
