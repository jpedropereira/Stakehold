"""ECB Data Portal daily observations shared by risk-free and macro ingestion."""

from datetime import date
from io import StringIO

import pandas as pd
import requests
from data_store.provider_retry import with_retries

_BASE_URL = "https://data-api.ecb.europa.eu/service/data"


class EcbClient:
    def __init__(
        self,
        *,
        session=None,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
    ):
        self._session = session or requests.Session()
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds

    def fetch(
        self, key: str, *, start: date | None = None, end: date | None = None
    ) -> pd.DataFrame | None:
        params = {"format": "csvdata", "detail": "dataonly"}
        if start is not None:
            params["startPeriod"] = start.isoformat()
        if end is not None:
            params["endPeriod"] = end.isoformat()
        return with_retries(
            lambda: self._get(key, params),
            description=key,
            log_prefix="ecb",
            max_retries=self.max_retries,
            backoff_base_seconds=self.backoff_base_seconds,
        )

    def _get(self, key: str, params: dict[str, str]) -> pd.DataFrame:
        response = self._session.get(f"{_BASE_URL}/{key}", params=params, timeout=60)
        # HTTPError is an OSError, which our retry classifier treats as transient.
        if 400 <= response.status_code < 500 and response.status_code != 429:
            raise ValueError(f"ECB HTTP {response.status_code}")
        response.raise_for_status()
        if not response.text.strip():
            return pd.DataFrame(columns=["observation_date", "value"])
        data = pd.read_csv(StringIO(response.text), usecols=["TIME_PERIOD", "OBS_VALUE"])
        data = data.dropna(subset=["OBS_VALUE"])
        dates = pd.to_datetime(data["TIME_PERIOD"], format="%Y-%m-%d")
        if dates.isna().any() or dates.duplicated().any():
            raise ValueError("Missing or repeated ECB observation date")
        return pd.DataFrame(
            {
                "observation_date": dates.dt.date,
                "value": data["OBS_VALUE"].astype(float),
            }
        ).reset_index(drop=True)
