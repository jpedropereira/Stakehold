from datetime import date

import pandas as pd
from data_store.ecb import EcbClient

# Our series name -> the ECB Data Portal's "<dataflow>/<key>". Verified against the live API on
# 2026-10-20 by fetching each one, not guessed:
#   estr:  "Euro short-term rate, Volume-weighted trimmed mean rate", UNIT_MEASURE=PC,
#          2019-10-01 -> today; 2019-10-01 = -0.549, the ECB's first published €STR.
#   eonia: EONIA, 1999-01-04 -> 2021-12-31; 2019-10-01 = -0.464 = €STR + 0.085, the fixed
#          spread EONIA was redefined as from that day.
# Both values are an annualised percentage, ACT/360.
ECB_SERIES = {
    "estr": "EST/B.EU000A2X2A25.WT",
    "eonia": "EON/D.EONIA_TO.RATE",
}

# EONIA's last publication. Its key still answers, with this as the last row.
DISCONTINUED = {"eonia": date(2021, 12, 31)}


class EcbRiskFreeRateSource:
    name = "ecb"
    series = tuple(ECB_SERIES)
    discontinued = DISCONTINUED

    def __init__(
        self,
        *,
        session=None,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
    ):
        self._client = EcbClient(
            session=session, max_retries=max_retries, backoff_base_seconds=backoff_base_seconds
        )

    def fetch(self, series: str, start_date: date, end_date: date) -> pd.DataFrame:
        if series not in ECB_SERIES:
            raise ValueError(f"Unknown ECB series {series!r}; known: {', '.join(ECB_SERIES)}.")

        data = self._client.fetch(ECB_SERIES[series], start=start_date, end=end_date)
        if data is None:
            raise RuntimeError(f"ecb: {series} could not be fetched (see the warning above).")
        data = data.rename(columns={"observation_date": "rate_date", "value": "rate"})
        data.insert(0, "series", series)
        return data
