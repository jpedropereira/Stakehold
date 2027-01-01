"""The DataStoreClient web uses when WEB_DATA_STORE_API_URL or WEB_DATA_STORE_INTERNAL_SECRET is
unset. The macro page is optional to a deployment, as Pedro is (agent_client/unconfigured.py):
without data-store settings, /macro says its data isn't set up and every other page works. It
also keeps web starting with a .env written before MC-3."""

from datetime import date

from web.datastore_client.base import MacroSeries
from web.datastore_client.errors import DataStoreNotConfigured

_REASON = "data-store is not configured (WEB_DATA_STORE_API_URL / WEB_DATA_STORE_INTERNAL_SECRET)"


class UnconfiguredDataStoreClient:
    configured = False

    async def get_macro_series(
        self, *, source: str, code: str, region: str, start: date, end: date
    ) -> MacroSeries:
        raise DataStoreNotConfigured(_REASON)
