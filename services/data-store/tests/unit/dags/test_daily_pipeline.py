"""Structural checks for the daily_pipeline DAG.

Guarded by importorskip: the workspace venv (Python 3.14) deliberately has no `airflow`
installed -- see dags/common.py's module docstring and docs/architecture.md's "two interpreters,
on purpose" for why (Airflow only supports Python <=3.13, which is why `@task.external_python`
exists to bridge the two). This test only executes where Airflow is importable. Nothing in the
repo currently has both `airflow` and `pytest` on one interpreter, so today that means running it
by hand -- e.g. `docker compose exec airflow-scheduler python -m pytest ...` -- against a
container built from Dockerfile.airflow, with `pytest` installed ad hoc since the image doesn't
carry it. It skips cleanly under `uv run pytest`.
"""

import sys
from pathlib import Path

import pytest

pytest.importorskip("airflow")

from airflow.models import DagBag  # noqa: E402

DAGS_FOLDER = Path(__file__).parents[3] / "dags"


@pytest.fixture(scope="module")
def dagbag():
    # dags/common.py relies on `from common import ...` resolving, which Airflow's own DAG
    # processor arranges by putting the DAG folder on sys.path -- but plain DagBag(dag_folder=...)
    # does not replicate that (only its zip-import path does), so it's done by hand here.
    sys.path.insert(0, str(DAGS_FOLDER))
    return DagBag(dag_folder=str(DAGS_FOLDER))


def test_daily_pipeline_parses_without_errors(dagbag):
    assert dagbag.import_errors == {}
    assert "daily_pipeline" in dagbag.dags


def test_daily_pipeline_schedule(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    assert dag.schedule == "@daily"


def test_regimes_and_market_data_have_no_dependency_between_them(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    regimes_task = dag.get_task("ingest_regimes")
    market_task = dag.get_task("ingest_market_data")

    assert market_task.task_id not in regimes_task.downstream_task_ids
    assert market_task.task_id not in regimes_task.upstream_task_ids
    assert regimes_task.task_id not in market_task.downstream_task_ids
    assert regimes_task.task_id not in market_task.upstream_task_ids


def test_returns_waits_for_saved_prices_not_for_a_fully_green_ingest(dagbag):
    dag = dagbag.dags["daily_pipeline"]

    # Only the gate: a partial ingest must not block the returns of the tickers it did save.
    assert dag.get_task("calculate_returns").upstream_task_ids == {"tickers_to_rebuild"}
    assert dag.get_task("tickers_to_rebuild").upstream_task_ids == {
        "ingest_market_data",
        "requested_tickers",
    }


def test_a_partial_ingest_still_fails_the_run(dagbag):
    dag = dagbag.dags["daily_pipeline"]

    assert "end" in dag.get_task("check_market_data_run").downstream_task_ids


def test_a_skipped_rebuild_does_not_skip_the_end_of_the_run(dagbag):
    dag = dagbag.dags["daily_pipeline"]

    assert dag.get_task("end").trigger_rule == "none_failed"


def _tickers_to_rebuild(dagbag, result, tickers):
    task = dagbag.dags["daily_pipeline"].get_task("tickers_to_rebuild")
    return task.python_callable(result, tickers)


@pytest.mark.parametrize("status", ["ok", "partial"])
@pytest.mark.parametrize("tickers", [[], ["AAPL", "0700.HK"]])
def test_saved_prices_unlock_the_rebuild_for_the_requested_tickers(dagbag, status, tickers):
    result = {"status": status, "rows_saved": 12}

    assert _tickers_to_rebuild(dagbag, result, tickers) == tickers


@pytest.mark.parametrize("status", ["ok", "partial", "nothing_to_do"])
@pytest.mark.parametrize("tickers", [[], ["AAPL"]])
def test_no_saved_prices_skips_the_rebuild(dagbag, status, tickers):
    from airflow.sdk.exceptions import AirflowSkipException

    with pytest.raises(AirflowSkipException):
        _tickers_to_rebuild(dagbag, {"status": status, "rows_saved": 0}, tickers)


def test_fx_rates_has_no_dependency_on_market_data_or_regimes(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    fx_task = dag.get_task("ingest_fx_rates")
    market_task = dag.get_task("ingest_market_data")
    regimes_task = dag.get_task("ingest_regimes")

    assert market_task.task_id not in fx_task.downstream_task_ids
    assert market_task.task_id not in fx_task.upstream_task_ids
    assert regimes_task.task_id not in fx_task.downstream_task_ids
    assert regimes_task.task_id not in fx_task.upstream_task_ids


def test_returns_does_not_depend_on_fx_rates_check(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    returns_task = dag.get_task("calculate_returns")
    checked_fx_rates = dag.get_task("check_fx_rates_run")

    assert checked_fx_rates.task_id not in returns_task.upstream_task_ids


def test_risk_free_rates_starts_with_the_run_and_depends_on_no_other_ingest(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    risk_free_task = dag.get_task("ingest_risk_free_rates")

    assert risk_free_task.upstream_task_ids == {"start"}
    assert risk_free_task.downstream_task_ids == {"check_risk_free_rates_run"}


def test_risk_free_rates_check_gates_the_end_of_the_run(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    checked_risk_free = dag.get_task("check_risk_free_rates_run")

    assert "end" in checked_risk_free.downstream_task_ids
    assert "calculate_returns" not in checked_risk_free.downstream_task_ids


@pytest.mark.parametrize("name", ["daily_pipeline", "macro_indicators"])
def test_macro_rebuild_is_gated_on_successful_ingest(dagbag, name):
    dag = dagbag.dags[name]
    daily = name == "daily_pipeline"
    frequencies = ["daily"] if daily else ["monthly", "quarterly"]
    assert dag.get_task("ingest_macro_indicators").op_args[0] == frequencies
    assert dag.get_task("ingest_macro_indicators").upstream_task_ids == (
        {"start"} if daily else set()
    )
    assert dag.get_task("check_ingest_run").upstream_task_ids == {"ingest_macro_indicators"}
    assert dag.get_task("calculate_macro_indicator_rates").upstream_task_ids == {"check_ingest_run"}
    check = dag.get_task("check_rates_run")
    assert check.upstream_task_ids == {"calculate_macro_indicator_rates"}
    assert check.downstream_task_ids == ({"end"} if daily else set())
