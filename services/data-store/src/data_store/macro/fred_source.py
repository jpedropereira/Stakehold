import pandas as pd
from data_store.macro.series import MacroSeriesConfig
from data_store.provider_retry import with_retries
from fredapi import Fred

_OUTPUT_COLUMNS = [
    "indicator_code",
    "region",
    "observation_date",
    "indicator_type",
    "frequency",
    "value",
    "unit",
]


def _empty_result() -> pd.DataFrame:
    return pd.DataFrame(columns=_OUTPUT_COLUMNS)


class FredMacroIndicatorSource:
    name = "fred"

    def __init__(self, *, api_key: str, max_retries: int = 3, backoff_base_seconds: float = 1.0):
        self._client = Fred(api_key=api_key)
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds

    def fetch(self, series: list[MacroSeriesConfig]) -> pd.DataFrame:
        frames = []
        for spec in series:
            observations = self._fetch_one(spec.source_code)
            if observations is None or observations.empty:
                continue
            # fredapi converts FRED's own "." missing-observation marker to NaN and leaves it in
            # the series (confirmed against the installed fredapi source) -- dropped here so a
            # not-yet-published point never lands in raw_macro_indicators' NOT NULL value column,
            # mirroring eurostat_source._reshape's `if pd.isna(value): continue`.
            observations = observations.dropna()
            if observations.empty:
                continue
            frame = observations.reset_index()
            frame.columns = ["observation_date", "value"]
            frame["observation_date"] = pd.to_datetime(frame["observation_date"]).dt.date
            frame["indicator_code"] = spec.indicator_code
            frame["region"] = spec.region
            frame["indicator_type"] = spec.indicator_type
            frame["frequency"] = spec.frequency
            frame["unit"] = spec.unit
            frames.append(frame[_OUTPUT_COLUMNS])

        if not frames:
            return _empty_result()
        return pd.concat(frames, ignore_index=True)

    def _fetch_one(self, series_id: str) -> pd.Series | None:
        """One series' whole retry loop, mirroring market_data/yfinance_source.py's per-ticker
        isolation, so one bad series can't cost the other."""
        return with_retries(
            lambda: self._client.get_series(series_id),
            description=series_id,
            log_prefix="fred",
            max_retries=self.max_retries,
            backoff_base_seconds=self.backoff_base_seconds,
        )
