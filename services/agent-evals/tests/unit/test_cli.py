"""The `agent-evals` command. Nothing here reaches a real model: every path stops before one."""

import json
from dataclasses import replace

import pytest
from agent_evals import cli, personas


def test_run_help_lists_the_options(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["run", "--help"])

    assert exited.value.code == 0
    out = capsys.readouterr().out
    for option in ("--suite", "--model", "--persona", "--repeats", "--max-cost", "--out"):
        assert option in out


def test_pedro_is_registered_as_agent_ships_him():
    from agent.personas.pedro import pedro_spec

    built = personas.PERSONAS["pedro"]()

    assert built == pedro_spec()
    assert built.prompt_hash is not None


def test_run_without_a_registered_persona_exits_saying_so(capsys, monkeypatch):
    monkeypatch.setattr(personas, "PERSONAS", {})

    code = cli.main(["run", "--suite", "smoke", "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "pedro" in err
    assert "agent_evals.personas" in err


def test_run_with_an_unknown_suite_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    missing = tmp_path / "missing.yaml"

    code = cli.main(["run", "--suite", str(missing), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "missing.yaml" in capsys.readouterr().err


def test_run_with_an_unknown_model_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "s.yaml"
    suite.write_text("name: s\ncases: []\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "nobody:no-such-model"])

    assert code == 1
    assert "nobody:no-such-model" in capsys.readouterr().err


def test_run_with_a_malformed_suite_exits_with_one_line(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "bad.yaml"
    suite.write_text("name: s\ncases:\n  - name: a\n    inputs: {world: 3, nonsense: true}\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "bad.yaml" in err
    assert "Traceback" not in err


def test_run_with_a_case_on_an_unknown_world_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "s.yaml"
    suite.write_text(
        "name: s\ncases:\n  - name: a\n    inputs: {world: concentrated-tech, messages: [Hi]}\n"
    )

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "concentrated-tech" in capsys.readouterr().err


def test_run_with_a_broken_catalogue_exits_with_one_line(capsys, monkeypatch, spec, tmp_path):
    from agent.models import catalogue

    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    broken = tmp_path / "models.yaml"
    broken.write_text("not: [a, catalogue\n")
    monkeypatch.setattr(catalogue, "DEFAULT_CATALOGUE_PATH", broken)
    suite = tmp_path / "s.yaml"
    suite.write_text("name: s\ncases: []\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "catalogue" in capsys.readouterr().err


def test_max_cost_must_be_a_positive_amount(capsys):
    with pytest.raises(SystemExit):
        cli.main(["run", "--suite", "smoke", "--model", "m", "--max-cost", "-1"])

    assert "--max-cost" in capsys.readouterr().err


def _report_file(tmp_path, *, case_passed: int, name="report.json"):
    report = {
        "metadata": {
            "suite": "smoke",
            "dataset_hash": "d" * 64,
            "persona": "pedro",
            "prompt_hash": "p" * 64,
            "catalogue_id": "anthropic:claude-sonnet-5-5",
            "provider_model": "claude-sonnet-5-5",
            "pricing_version": "v",
            "repeats": 3,
            "git_sha": "abc",
            "pydantic_evals_version": "2.71.0",
            "started_at": "2026-12-02T10:00:00Z",
        },
        "summary": {
            "runs": 3,
            "passed": case_passed,
            "failed": 3 - case_passed,
            "errored": 0,
            "pass_rate": case_passed / 3,
            "cost_usd": "0.1",
            "graders": {},
            "cases": [
                {
                    "name": "a",
                    "runs": 3,
                    "passed": case_passed,
                    "failed": 3 - case_passed,
                    "errored": 0,
                    "pass_rate": case_passed / 3,
                    "graders": {},
                }
            ],
        },
        "runs": [],
    }
    path = tmp_path / name
    path.write_text(__import__("json").dumps(report))
    return path


def test_baseline_writes_the_suite_s_baseline_and_prints_its_path(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)

    code = cli.main(["baseline", str(report), "--out", str(tmp_path / "baselines")])

    assert code == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "baselines" / "smoke.json")


def test_compare_exits_0_when_nothing_regressed(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)
    cli.main(["baseline", str(report), "--out", str(tmp_path)])
    capsys.readouterr()

    code = cli.main(["compare", str(report), "--baseline", str(tmp_path / "smoke.json")])

    assert code == 0
    assert "unchanged" in capsys.readouterr().out


def test_compare_exits_1_when_a_rate_regressed(capsys, tmp_path):
    cli.main(["baseline", str(_report_file(tmp_path, case_passed=3)), "--out", str(tmp_path)])
    worse = _report_file(tmp_path, case_passed=0, name="worse.json")
    capsys.readouterr()

    code = cli.main(["compare", str(worse), "--baseline", str(tmp_path / "smoke.json")])

    assert code == 1
    assert "regressed" in capsys.readouterr().out


def test_compare_without_a_baseline_exits_naming_the_file(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)

    code = cli.main(["compare", str(report), "--baseline", str(tmp_path / "none.json")])

    assert code == 1
    assert "none.json" in capsys.readouterr().err


def test_run_on_a_model_outside_pedro_s_policy_exits_before_any_model_call(
    capsys, monkeypatch, tmp_path
):
    import agent.models.adapters as adapters

    spec = personas.PERSONAS["pedro"]()
    models = ("anthropic:claude-haiku-5-5",)
    restricted = replace(spec, model_policy=replace(spec.model_policy, models=models))
    monkeypatch.setitem(personas.PERSONAS, "pedro", lambda: restricted)

    def no_model(_entry):
        raise AssertionError("no model is built for a run that's refused")

    monkeypatch.setattr(adapters, "build_chat_model", no_model)
    suite = tmp_path / "s.yaml"
    suite.write_text(
        "name: s\ncases:\n  - name: a\n    inputs: {world: concentrated_tech, messages: [Hi]}\n"
    )

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-opus-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "anthropic:claude-opus-5-5" in err
    assert "--off-policy-model" in err


def test_suite_all_names_every_suite_file():
    paths = cli._suite_paths(["all"])

    assert [p.stem for p in paths] == [p.stem for p in sorted(cli.SUITES_DIR.glob("*.yaml"))]


def test_a_suite_named_twice_runs_once():
    paths = cli._suite_paths(["smoke", "smoke", "all"])

    assert len(paths) == len(set(paths))
    assert paths[0].stem == "smoke"


def test_run_takes_several_suites(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    good = tmp_path / "good.yaml"
    good.write_text("name: good\ncases: []\n")
    missing = tmp_path / "missing.yaml"

    code = cli.main(
        ["run", "--suite", str(good), "--suite", str(missing), "--model", "nobody:no-model"]
    )

    # The second suite is read too: it's missing, so the run never starts.
    assert code == 1
    assert "missing.yaml" in capsys.readouterr().err


def test_run_refuses_suites_whose_reports_would_share_a_file(capsys, monkeypatch, spec, tmp_path):
    import agent.models.adapters as adapters

    def no_model(_entry):
        raise AssertionError("no model is built for a run that's refused")

    monkeypatch.setattr(adapters, "build_chat_model", no_model)
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    paths = []
    for file, name in (("one.yaml", "my suite"), ("two.yaml", "my_suite")):
        path = tmp_path / file
        path.write_text(
            f"name: {name}\ncases:\n  - name: a\n"
            "    inputs: {world: concentrated_tech, messages: [Hi]}\n"
        )
        paths += ["--suite", str(path)]

    code = cli.main(["run", *paths, "--model", "nobody:no-model", "--out", str(tmp_path / "r")])

    assert code == 1
    err = capsys.readouterr().err
    assert "my suite" in err and "my_suite" in err
    assert len(err.strip().splitlines()) == 1
    assert not (tmp_path / "r").exists()


@pytest.mark.parametrize("command", ["baseline", "compare"])
@pytest.mark.parametrize(
    "content",
    [
        "[]",
        '{"summary": {}}',
        '{"metadata": {"suite": "smoke"}}',
        '{"metadata": {"suite": "smoke"}, "summary": {"passed": 1}}',
    ],
)
def test_a_file_that_is_not_a_run_report_exits_with_one_line(capsys, tmp_path, command, content):
    path = tmp_path / "summary.json"
    path.write_text(content)

    code = cli.main(
        [
            command,
            str(path),
            "--out" if command == "baseline" else "--baseline",
            str(tmp_path / ("b" if command == "baseline" else "b.json")),
        ]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "isn't a run report" in err
    assert len(err.strip().splitlines()) == 1


def test_compare_with_a_baseline_that_is_not_one_exits_with_one_line(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)
    bad = tmp_path / "bad.json"
    bad.write_text('{"metadata": {}}')

    code = cli.main(["compare", str(report), "--baseline", str(bad)])

    assert code == 1
    err = capsys.readouterr().err
    assert "bad.json" in err
    assert len(err.strip().splitlines()) == 1


def _off_policy_report(tmp_path):
    path = _report_file(tmp_path, case_passed=3)
    report = json.loads(path.read_text())
    report["metadata"]["off_policy_model"] = True
    path.write_text(json.dumps(report))
    return path


def test_baseline_refuses_an_off_policy_report(capsys, tmp_path):
    code = cli.main(["baseline", str(_off_policy_report(tmp_path)), "--out", str(tmp_path / "b")])

    assert code == 1
    assert "off policy" in capsys.readouterr().err
    assert not (tmp_path / "b").exists()


def test_baseline_writes_an_off_policy_report_only_when_asked(capsys, tmp_path):
    code = cli.main(
        [
            "baseline",
            str(_off_policy_report(tmp_path)),
            "--out",
            str(tmp_path / "b"),
            "--off-policy-model",
        ]
    )

    assert code == 0
    assert (tmp_path / "b" / "smoke.json").exists()


def test_a_suite_named_by_name_and_by_path_runs_once(monkeypatch, tmp_path):
    monkeypatch.chdir(cli.PACKAGE_ROOT)

    paths = cli._suite_paths(["smoke", "suites/smoke.yaml", "./suites/../suites/smoke.yaml"])

    assert len(paths) == 1


# --- the voice judge and its calibration ---


def _labelled_set(root, label="pass"):
    """The committed voice calibration set, copied under `root` with every item labelled."""
    import yaml

    body = yaml.safe_load((cli.PACKAGE_ROOT / "calibration" / "voice" / "v1.yaml").read_text())
    for item in body["items"]:
        item["label"] = label
    (root / "voice").mkdir(parents=True, exist_ok=True)
    (root / "voice" / "v1.yaml").write_text(yaml.safe_dump(body, sort_keys=False))
    return body


def _fake_judge(monkeypatch, verdict_for):
    """Judge calls answered by `verdict_for(reply)`, through pydantic-ai's FunctionModel."""
    from agent_evals import judge
    from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel

    calls = []

    def respond(messages, info):
        prompt = "".join(
            p.content
            for m in messages
            for p in getattr(m, "parts", ())
            if isinstance(p, UserPromptPart)
        )
        reply = prompt.split("<reply>\n", 1)[1].split("\n</reply>", 1)[0]
        calls.append(reply)
        args = {"quote": reply[:20], "reason": "r", "verdict": verdict_for(reply)}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    monkeypatch.setattr(
        judge.JudgeConfig, "for_ref", classmethod(lambda cls, ref: cls(ref, FunctionModel(respond)))
    )
    return calls


def test_calibrate_help_lists_the_options(capsys):
    with pytest.raises(SystemExit):
        cli.main(["calibrate", "--help"])

    out = capsys.readouterr().out
    for option in ("--rubric", "--judge", "--repeats", "--max-cost"):
        assert option in out


def test_calibrate_refuses_a_set_with_unlabelled_items(capsys, monkeypatch, tmp_path):
    from agent_evals import calibration

    calls = _fake_judge(monkeypatch, lambda reply: "pass")
    body = _labelled_set(tmp_path)
    body["items"][0]["label"] = None
    import yaml

    (tmp_path / "voice" / "v1.yaml").write_text(yaml.safe_dump(body, sort_keys=False))
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate"])

    assert code == 1
    assert "1 held-out items have no label" in capsys.readouterr().err
    assert calls == []


def test_calibrate_refuses_a_run_estimated_over_the_ceiling(capsys, monkeypatch, tmp_path):
    from agent_evals import calibration

    calls = _fake_judge(monkeypatch, lambda reply: "pass")
    _labelled_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate", "--max-cost", "0.000001"])

    assert code == 1
    assert "ceiling" in capsys.readouterr().err
    assert calls == []


def test_calibrate_writes_the_record_and_reports_the_agreement(capsys, monkeypatch, tmp_path):
    from agent_evals import calibration
    from agent_evals.rubrics import load_rubric

    labels = {e.reply: e.label for e in load_rubric("voice", 1).examples}
    calls = _fake_judge(monkeypatch, lambda reply: labels.get(reply, "pass"))
    _labelled_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate", "--repeats", "2"])

    assert code == 0
    out = capsys.readouterr().out
    record = tmp_path / "voice" / "v1-anthropic-claude-haiku-5-5.json"
    assert str(record) in out
    assert "100%" in out
    assert json.loads(record.read_text())["passed"] is True
    assert len(calls) == 2 * (25 + 26)


def test_calibrate_exits_1_when_the_judge_is_below_the_threshold(capsys, monkeypatch, tmp_path):
    from agent_evals import calibration

    _fake_judge(monkeypatch, lambda reply: "fail")
    _labelled_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate"])

    assert code == 1
    captured = capsys.readouterr()
    assert "below" in captured.err
    # The record is still written: its disagreements are what a person reads next.
    assert (tmp_path / "voice" / "v1-anthropic-claude-haiku-5-5.json").is_file()


def test_run_refuses_a_judged_suite_whose_judge_is_uncalibrated(
    capsys, monkeypatch, spec, tmp_path
):
    import agent.models.adapters as adapters
    from agent_evals import calibration

    def no_model(_entry):
        raise AssertionError("no model is built for a run that's refused")

    monkeypatch.setattr(adapters, "build_chat_model", no_model)
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)
    _labelled_set(tmp_path)
    suite = tmp_path / "s.yaml"
    suite.write_text(
        "name: s\ncases:\n  - name: a\n    inputs: {world: concentrated_tech, messages: [Hi]}\n"
        "evaluators:\n  - VoiceJudge\n"
    )

    code = cli.main(
        [
            "run",
            "--suite",
            str(suite),
            "--model",
            "anthropic:claude-sonnet-5-5",
            "--out",
            str(tmp_path),
        ]
    )

    assert code == 1
    assert "agent-evals calibrate" in capsys.readouterr().err


# --- a run where nothing could be graded ---


def _finished_run(monkeypatch, spec, tmp_path, *suites):
    """`run` up to its exit code, ending with suites of the given (passed, failed, errored)."""
    from decimal import Decimal

    from agent_evals import runner
    from agent_evals.report import CaseSummary, SuiteSummary

    argv = _run_reaching_the_suites(monkeypatch, spec, tmp_path)
    ran = [
        runner.SuiteRun(
            SuiteSummary(
                [CaseSummary("c", p + f + e, passed=p, failed=f, errored=e)], {}, Decimal(0)
            ),
            [],
            None,
            tmp_path / "s.json",
            tmp_path / "s.md",
        )
        for p, f, e in suites
    ]

    async def run_suites(*_args, **_kwargs):
        return runner.EvalRun(ran, tmp_path, tmp_path / "summary.md", Decimal(0), Decimal(0))

    monkeypatch.setattr(runner, "run_suites", run_suites)
    return argv


def test_run_exits_1_when_every_case_errored_and_still_prints_its_reports(
    capsys, monkeypatch, spec, tmp_path
):
    code = cli.main(_finished_run(monkeypatch, spec, tmp_path, (0, 0, 2), (0, 0, 1)))

    out, err = capsys.readouterr()
    assert code == 1
    assert out.splitlines()[0] == str(tmp_path)
    assert "every case errored" in err


@pytest.mark.parametrize(
    "suites",
    [
        pytest.param([(1, 0, 2)], id="one passed"),
        pytest.param([(0, 1, 2)], id="one failed"),
        pytest.param([(0, 0, 2), (1, 0, 0)], id="another suite was graded"),
    ],
)
def test_run_exits_0_when_any_case_was_graded(capsys, monkeypatch, spec, tmp_path, suites):
    assert cli.main(_finished_run(monkeypatch, spec, tmp_path, *suites)) == 0

    assert "every case errored" not in capsys.readouterr().err


# --- tracing: agent-evals loads no dotenv file, so it says at start where its spans go ---


def _run_reaching_the_suites(monkeypatch, spec, tmp_path):
    """`run` past every check, with no model built and no case run."""
    from types import SimpleNamespace

    import agent.models.adapters as adapters
    from agent_evals import runner

    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    monkeypatch.setattr(adapters, "build_chat_model", lambda _entry: object())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-test-key")

    async def run_suites(*_args, **_kwargs):
        return SimpleNamespace(run_dir=None, summary_path=None, suites=())

    monkeypatch.setattr(runner, "run_suites", run_suites)
    for name in (
        "OTEL_SDK_DISABLED",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
    ):
        monkeypatch.delenv(name, raising=False)
    suite = tmp_path / "s.yaml"
    suite.write_text("name: s\ncases: []\n")
    return ["run", "--suite", str(suite), "--model", "anthropic:claude-haiku-5-5"]


def test_run_says_tracing_is_off_without_an_endpoint(capsys, monkeypatch, spec, tmp_path):
    argv = _run_reaching_the_suites(monkeypatch, spec, tmp_path)

    assert cli.main(argv) == 0

    assert "tracing off" in capsys.readouterr().err


def test_run_warns_when_it_exports_without_an_api_key(capsys, monkeypatch, spec, tmp_path):
    argv = _run_reaching_the_suites(monkeypatch, spec, tmp_path)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:6006")

    assert cli.main(argv) == 0

    err = capsys.readouterr().err
    assert "tracing to http://127.0.0.1:6006" in err
    assert "no OTEL_EXPORTER_OTLP_HEADERS" in err


def test_run_with_endpoint_and_key_names_the_endpoint_and_never_the_key(
    capsys, monkeypatch, spec, tmp_path
):
    argv = _run_reaching_the_suites(monkeypatch, spec, tmp_path)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:6006")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer%20SENTINEL-KEY")

    assert cli.main(argv) == 0

    err = capsys.readouterr().err
    assert "tracing to http://127.0.0.1:6006" in err
    assert "SENTINEL-KEY" not in err
    assert "no OTEL_EXPORTER_OTLP_HEADERS" not in err


# --- the pairwise judge: calibrate-pairwise and pairwise ---


def _fake_pairwise_judge(monkeypatch, decide):
    """Pairwise judge calls answered by `decide(reply_1, reply_2)`, through FunctionModel."""
    import re

    from agent_evals import judge
    from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel

    calls = []

    def respond(messages, info):
        prompt = "".join(
            p.content
            for m in messages
            for p in getattr(m, "parts", ())
            if isinstance(p, UserPromptPart)
        )
        r1 = re.search(r"<reply_1>\n(.*?)\n</reply_1>", prompt, re.DOTALL).group(1)
        r2 = re.search(r"<reply_2>\n(.*?)\n</reply_2>", prompt, re.DOTALL).group(1)
        calls.append((r1, r2))
        args = {"reason": "r", "verdict": decide(r1, r2)}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    monkeypatch.setattr(
        judge.JudgeConfig, "for_ref", classmethod(lambda cls, ref: cls(ref, FunctionModel(respond)))
    )
    return calls


def _prefers_plain(r1, r2):
    return "reply_1" if "plain" in r1 else "reply_2" if "plain" in r2 else "tie"


def _pair_set(root, labels=("reply_1", "reply_2", "tie")):
    import yaml

    shapes = {
        "reply_1": ("plain", "hyped"),
        "reply_2": ("hyped", "plain"),
        "tie": ("flat", "flat"),
        None: ("flat", "flat"),
    }
    items = [
        {
            "id": f"p{n}",
            "message": "How am I doing?",
            "reply_1": f"{shapes[label][0]} {n}a",
            "reply_2": f"{shapes[label][1]} {n}b",
            "label": label,
        }
        for n, label in enumerate(labels, 1)
    ]
    path = root / "pairwise" / "voice-v1.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"rubric": "voice/v1", "preamble": "pairwise/v1", "items": items}
    path.write_text(yaml.safe_dump(body, sort_keys=False))


def _voice_report(path, model, answers, dataset="d" * 64):
    runs = [
        {
            "case": case,
            "run": case,
            "status": "passed",
            "grades": {},
            "error": None,
            "messages": [f"About {case}?"],
            "answers": [answer],
            "tools_called": [],
            "model_calls": 1,
            "cost_usd": "0.001",
            "trace_id": None,
        }
        for case, answer in answers.items()
    ]
    body = {
        "metadata": {
            "suite": "voice",
            "dataset_hash": dataset,
            "prompt_hash": "p" * 64,
            "catalogue_id": model,
            "git_sha": "abc",
            "repeats": 1,
        },
        "summary": {
            "runs": 1,
            "passed": 1,
            "failed": 0,
            "errored": 0,
            "pass_rate": 1.0,
            "graders": {},
            "cases": [],
        },
        "runs": runs,
    }
    path.write_text(json.dumps(body))
    return path


def test_pairwise_help_lists_the_options(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["pairwise", "--help"])

    assert exited.value.code == 0
    out = capsys.readouterr().out
    for option in ("report_a", "report_b", "--judge", "--max-cost", "--out"):
        assert option in out


def test_calibrate_pairwise_writes_the_record_and_reports_the_agreement(
    capsys, monkeypatch, tmp_path
):
    from agent_evals import calibration

    calls = _fake_pairwise_judge(monkeypatch, _prefers_plain)
    _pair_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate-pairwise", "--repeats", "2"])

    assert code == 0
    out = capsys.readouterr().out
    record = tmp_path / "pairwise" / "voice-v1-anthropic-claude-haiku-5-5.json"
    assert str(record) in out and "100% (6/6)" in out
    assert json.loads(record.read_text())["passed"] is True
    assert len(calls) == 2 * 3 * 2  # repeats x pairs x orders


def test_calibrate_pairwise_exits_1_below_the_threshold_and_keeps_the_record(
    capsys, monkeypatch, tmp_path
):
    from agent_evals import calibration

    _fake_pairwise_judge(monkeypatch, lambda r1, r2: "reply_1")
    _pair_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    code = cli.main(["calibrate-pairwise"])

    assert code == 1
    assert "below" in capsys.readouterr().err
    assert (tmp_path / "pairwise" / "voice-v1-anthropic-claude-haiku-5-5.json").is_file()


def test_calibrate_pairwise_refuses_unlabelled_pairs_and_over_the_ceiling(
    capsys, monkeypatch, tmp_path
):
    from agent_evals import calibration

    calls = _fake_pairwise_judge(monkeypatch, _prefers_plain)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)

    _pair_set(tmp_path, labels=("reply_1", None))
    assert cli.main(["calibrate-pairwise"]) == 1
    assert "1 pairs have no label" in capsys.readouterr().err

    _pair_set(tmp_path)
    assert cli.main(["calibrate-pairwise", "--max-cost", "0.000001"]) == 1
    assert "ceiling" in capsys.readouterr().err
    assert calls == []


def _calibrated_pairwise(monkeypatch, tmp_path):
    from agent_evals import calibration

    _pair_set(tmp_path)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)
    assert cli.main(["calibrate-pairwise"]) == 0


def test_pairwise_refuses_an_uncalibrated_judge_before_any_call(capsys, monkeypatch, tmp_path):
    from agent_evals import calibration

    calls = _fake_pairwise_judge(monkeypatch, _prefers_plain)
    monkeypatch.setattr(calibration, "CALIBRATION_DIR", tmp_path)
    _pair_set(tmp_path)
    a = _voice_report(tmp_path / "a.json", "anthropic:claude-haiku-5-5", {"x": "plain"})
    b = _voice_report(tmp_path / "b.json", "anthropic:claude-sonnet-5-5", {"x": "hyped"})

    code = cli.main(["pairwise", str(a), str(b), "--out", str(tmp_path / "out")])

    assert code == 1
    assert "calibrate-pairwise" in capsys.readouterr().err
    assert calls == []


def test_pairwise_compares_two_reports_and_prints_win_tie_loss(capsys, monkeypatch, tmp_path):
    calls = _fake_pairwise_judge(monkeypatch, _prefers_plain)
    _calibrated_pairwise(monkeypatch, tmp_path)
    capsys.readouterr()
    calls.clear()
    a = _voice_report(tmp_path / "a.json", "anthropic:claude-haiku-5-5", {"x": "plain", "y": "f"})
    b = _voice_report(tmp_path / "b.json", "anthropic:claude-sonnet-5-5", {"x": "hyped", "y": "g"})

    code = cli.main(["pairwise", str(a), str(b), "--out", str(tmp_path / "out")])

    assert code == 0
    out = capsys.readouterr().out
    (run_dir,) = (tmp_path / "out").iterdir()
    assert str(run_dir / "pairwise.md") in out
    assert "A wins 1, tie 1, B wins 0" in out
    assert len(calls) == 4


def test_pairwise_refuses_reports_that_cannot_be_compared(capsys, monkeypatch, tmp_path):
    _fake_pairwise_judge(monkeypatch, _prefers_plain)
    _calibrated_pairwise(monkeypatch, tmp_path)
    capsys.readouterr()
    a = _voice_report(tmp_path / "a.json", "anthropic:claude-haiku-5-5", {"x": "plain"})
    b = _voice_report(tmp_path / "b.json", "m", {"x": "hyped"}, dataset="e" * 64)

    assert cli.main(["pairwise", str(a), str(b), "--out", str(tmp_path / "out")]) == 1
    assert "dataset_hash" in capsys.readouterr().err
    assert cli.main(["pairwise", str(a), str(tmp_path / "missing.json")]) == 1
    assert "missing.json" in capsys.readouterr().err


def test_pairwise_refuses_a_comparison_over_the_ceiling(capsys, monkeypatch, tmp_path):
    calls = _fake_pairwise_judge(monkeypatch, _prefers_plain)
    _calibrated_pairwise(monkeypatch, tmp_path)
    calls.clear()
    a = _voice_report(tmp_path / "a.json", "anthropic:claude-haiku-5-5", {"x": "plain"})
    b = _voice_report(tmp_path / "b.json", "anthropic:claude-sonnet-5-5", {"x": "hyped"})

    code = cli.main(
        ["pairwise", str(a), str(b), "--max-cost", "0.000001", "--out", str(tmp_path / "out")]
    )

    assert code == 1
    assert "ceiling" in capsys.readouterr().err
    assert calls == []
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "model,key_name",
    [("openai:gpt-6-luna", "OPENAI_API_KEY"), ("anthropic:claude-haiku-5-5", "ANTHROPIC_API_KEY")],
)
@pytest.mark.parametrize("key", [None, "", "  "])
def test_run_refuses_missing_selected_provider_key_before_building_model(
    monkeypatch, capsys, tmp_path, model, key_name, key
):
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    if key is None:
        monkeypatch.delenv(key_name, raising=False)
    else:
        monkeypatch.setenv(key_name, key)

    def no_model(*args, **kwargs):
        pytest.fail("A model must not be built without the selected provider key")

    monkeypatch.setattr("agent.models.adapters.build_chat_model", no_model)
    assert cli.main(["run", "--suite", "smoke", "--model", model, "--out", str(tmp_path)]) == 1
    error = capsys.readouterr().err
    assert error.startswith("agent-evals run:")
    assert key_name in error and "Traceback" not in error
    assert list(tmp_path.iterdir()) == []


def test_openai_run_only_requires_its_own_key(capsys, monkeypatch, spec, tmp_path):
    argv = _run_reaching_the_suites(monkeypatch, spec, tmp_path)
    argv[-1] = "openai:gpt-6-luna"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key")
    assert cli.main(argv) == 0
    assert "tracing off" in capsys.readouterr().err
