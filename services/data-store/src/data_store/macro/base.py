from typing import Protocol

import pandas as pd
from data_store.macro.series import MacroSeriesConfig


class MacroIndicatorSource(Protocol):
    name: str  # stamped into raw_macro_indicators.source

    def fetch(self, series: list[MacroSeriesConfig]) -> pd.DataFrame:
        """Long-form raw observations for the catalogue entries belonging to this source."""
        ...
