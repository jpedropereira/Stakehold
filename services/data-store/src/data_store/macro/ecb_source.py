import pandas as pd
from data_store.ecb import EcbClient
from data_store.macro.series import MacroSeriesConfig

_OUTPUT_COLUMNS = [
    "indicator_code",
    "region",
    "observation_date",
    "indicator_type",
    "frequency",
    "value",
    "unit",
]


class EcbMacroIndicatorSource:
    name = "ecb"

    def __init__(self, *, session=None, max_retries: int = 3, backoff_base_seconds: float = 1.0):
        self._client = EcbClient(
            session=session, max_retries=max_retries, backoff_base_seconds=backoff_base_seconds
        )

    def fetch(self, series: list[MacroSeriesConfig]) -> pd.DataFrame:
        frames = []
        for spec in series:
            # Catalogue keys use the portal's dotted notation. The API separates the flow.
            observations = self._client.fetch(spec.source_code.replace(".", "/", 1))
            if observations is None or observations.empty:
                continue
            frames.append(
                observations.assign(
                    indicator_code=spec.indicator_code,
                    region=spec.region,
                    indicator_type=spec.indicator_type,
                    frequency=spec.frequency,
                    unit=spec.unit,
                )
            )
        if not frames:
            return pd.DataFrame(columns=_OUTPUT_COLUMNS)
        return pd.concat(frames, ignore_index=True)[_OUTPUT_COLUMNS]
