from datetime import datetime, timedelta

from airflow.sdk import DAG
from common import (
    assert_interpreter_available,
    calculate_macro_indicator_rates,
    check_run,
    ingest_macro_indicators,
)

assert_interpreter_available()


with DAG(
    dag_id="macro_indicators",
    description="Refresh monthly and quarterly indicators, then rebuild rates for all frequencies.",
    schedule="@monthly",
    start_date=datetime(2024, 1, 1),
    catchup=False,
    tags=["data-store", "macro", "inflation", "gdp"],
    default_args={"execution_timeout": timedelta(hours=1)},
) as dag:
    ingest_result = ingest_macro_indicators(["monthly", "quarterly"])
    checked_ingest = check_run.override(task_id="check_ingest_run")(ingest_result)
    rates_result = calculate_macro_indicator_rates()
    checked_ingest >> rates_result
    check_run.override(task_id="check_rates_run")(rates_result)
