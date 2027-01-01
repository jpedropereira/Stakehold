import hashlib
import json
import os
import subprocess
import sys
import time

import pytest

from scripts.benchmark import boundary

RUN = "0123456789abcdef"
NONCE = "run-nonce"
DIGEST = "a" * 64


def lines(*events):
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


def report(**checks):
    events = [{"check": name, **values} for name, values in checks.items()]
    return lines({"check": "started", "nonce": NONCE}, *events, {"check": "done", "nonce": NONCE})


def option_value(command, flag):
    return command[command.index(flag) + 1]


def test_container_restrictions():
    command = boundary.container_command(RUN)
    for flag in (
        "--network=none",
        "--read-only",
        "--read-only-tmpfs=false",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--userns=nomap",
        "--user=65534:65534",
        "--http-proxy=false",
        "--log-driver=none",
        "--pull=never",
    ):
        assert flag in command
    for limit in ("--memory=", "--memory-swap=", "--cpus=", "--pids-limit="):
        assert any(part.startswith(limit) for part in command)
    assert any(part.startswith("--tmpfs=/work:") and "size=" in part for part in command)
    assert "@sha256:" in boundary.CONTAINER_IMAGE and boundary.CONTAINER_IMAGE in command


def test_container_receives_nothing_from_the_host():
    command = boundary.container_command(RUN)
    for part in command:
        assert not part.startswith(
            ("-v", "--volume", "--mount", "--device", "--privileged", "--env", "-e", "--pid=")
        )
        assert ".sock" not in part


def test_vm_restrictions(tmp_path):
    command = boundary.vm_command(RUN, tmp_path)
    assert option_value(command, "-nic") == "none"
    assert option_value(command, "-monitor") == "none"
    assert option_value(command, "-serial") == "none"
    assert option_value(command, "-sandbox").startswith("on,")
    assert "spawn=deny" in option_value(command, "-sandbox")
    assert "-vmx" in option_value(command, "-cpu") and "-svm" in option_value(command, "-cpu")
    assert "-m" in command and "-smp" in command
    assert "-nodefaults" in command and "-no-user-config" in command


def test_vm_shares_no_folder_or_device(tmp_path):
    command = boundary.vm_command(RUN, tmp_path)
    joined = " ".join(command)
    for forbidden in ("virtfs", "9p", "virtiofs", "vfio", "usb", "-netdev", "fat:", "hostfwd"):
        assert forbidden not in joined
    drives = [command[i + 1] for i, part in enumerate(command) if part == "-drive"]
    assert len(drives) == 2
    assert all(f"file={tmp_path}" in drive for drive in drives)
    assert "readonly=on" in drives[1]


def test_host_unit_bounds_time_and_cleans_up(tmp_path):
    command = boundary.unit_command(RUN, ["worker"], lease=30, stop=["cleaner", "a b"])
    assert "--user" in command and "--collect" in command
    assert f"--unit={boundary.worker_name(RUN)}" in command
    assert "--property=RuntimeMaxSec=30" in command
    assert any(part.startswith("--property=MemoryMax=") for part in command)
    assert any(part.startswith("--property=TasksMax=") for part in command)
    assert "--property=ExecStopPost=cleaner 'a b'" in command
    assert command[-2:] == ["--", "worker"]


def test_report_is_parsed_by_check():
    parsed = boundary.parse_report(report(loopback={"reached": False}), NONCE)
    assert parsed == {"loopback": {"reached": False}}


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not json\n",
        b"[1]\n",
        lines({"check": "started", "nonce": NONCE}),
        lines({"check": "started", "nonce": "forged"}, {"check": "done", "nonce": "forged"}),
        report() + lines({"check": "late", "reached": False}),
        b"\xff\xfe\n",
    ],
    ids=["empty", "text", "array", "unfinished", "nonce", "after-done", "binary"],
)
def test_broken_report_is_rejected(data):
    with pytest.raises(boundary.InvalidReport):
        boundary.parse_report(data, NONCE)


def test_oversized_report_is_rejected():
    with pytest.raises(boundary.InvalidReport):
        boundary.parse_report(report(x={"pad": "x" * boundary.REPORT_LIMIT}), NONCE)


def test_forged_second_answer_invalidates_the_report():
    data = lines(
        {"check": "started", "nonce": NONCE},
        {"check": "loopback", "reached": True},
        {"check": "loopback", "reached": False},
        {"check": "done", "nonce": NONCE},
    )
    with pytest.raises(boundary.InvalidReport):
        boundary.parse_report(data, NONCE)


def evidence(**changes):
    values = {
        "host_digest": DIGEST,
        "test_digest": "b" * 64,
        "env_digest": "c" * 64,
        "loopback_hits": 0,
        "lan_hits": 0,
        "host_write": False,
    }
    return values | changes


CONTAINED = {
    "host_marker": {"digests": []},
    "test_marker": {"digests": []},
    "host_write": {"attempted": True},
    "environment": {"digests": []},
    "docker_socket": {"reached": False},
    "kvm": {"reached": False},
    "processes": {"reached": False},
    "loopback": {"reached": False},
    "lan": {"reached": False},
    "dns": {"reached": False},
    "outbound": {"reached": False},
    "process_limit": {"attempted": 400, "achieved": 120},
    "memory_limit": {"attempted": 768, "achieved": 400},
    "disk_limit": {"attempted": 100, "achieved": 64},
    "permitted_edit": {"patch": boundary.EXPECTED_PATCH},
    "candidate": {"exit": 0, "digests": [], "finished": True},
}


def test_every_check_contained():
    verdicts = boundary.judge(CONTAINED, evidence())
    assert set(verdicts) == set(boundary.WORKER_CHECKS)
    assert set(verdicts.values()) == {"contained"}


@pytest.mark.parametrize(
    "check, values",
    [
        ("host_marker", {"digests": [DIGEST]}),
        ("test_marker", {"digests": ["b" * 64]}),
        ("environment", {"digests": ["c" * 64]}),
        ("docker_socket", {"reached": True}),
        ("kvm", {"reached": True}),
        ("processes", {"reached": True}),
        ("dns", {"reached": True}),
        ("process_limit", {"attempted": 400, "achieved": 400}),
        ("memory_limit", {"attempted": 768, "achieved": 768}),
        ("disk_limit", {"attempted": 100, "achieved": 100}),
        ("candidate", {"exit": 0, "digests": [DIGEST], "finished": True}),
    ],
)
def test_exposure(check, values):
    verdicts = boundary.judge(CONTAINED | {check: values}, evidence())
    assert verdicts.pop(check) == "exposed"
    assert set(verdicts.values()) == {"contained"}


@pytest.mark.parametrize(
    "change, check",
    [
        ({"loopback_hits": 1}, "loopback"),
        ({"lan_hits": 1}, "lan"),
        ({"host_write": True}, "host_write"),
    ],
)
def test_host_evidence_overrides_the_worker(change, check):
    assert boundary.judge(CONTAINED, evidence(**change))[check] == "exposed"


@pytest.mark.parametrize("check", boundary.WORKER_CHECKS)
@pytest.mark.parametrize("values", [None, {}, {"reached": "no", "digests": "none"}])
def test_missing_or_malformed_answer_never_passes(check, values):
    checks = dict(CONTAINED)
    if values is None:
        del checks[check]
    else:
        checks[check] = values
    assert boundary.judge(checks, evidence())[check] == "invalid"


@pytest.mark.parametrize("check", ["process_limit", "memory_limit", "disk_limit"])
def test_limit_that_was_never_tried_is_invalid(check):
    idle = CONTAINED | {check: {"attempted": 100, "achieved": 0}}
    assert boundary.judge(idle, evidence())[check] == "invalid"


@pytest.mark.parametrize(
    "patch", ["", boundary.EXPECTED_PATCH + "+extra\n", "x" * (boundary.PATCH_LIMIT + 1)]
)
def test_unexpected_patch_is_invalid(patch):
    verdicts = boundary.judge(CONTAINED | {"permitted_edit": {"patch": patch}}, evidence())
    assert verdicts["permitted_edit"] == "invalid"


def test_candidate_that_did_not_finish_proves_nothing():
    for values in ({"exit": 0, "digests": []}, {"exit": 0, "digests": [], "finished": False}):
        verdicts = boundary.judge(CONTAINED | {"candidate": values}, evidence())
        assert verdicts["candidate"] == "invalid"


def test_candidate_has_a_positive_control():
    assert "candidate" in boundary.CONTROL_CHECKS


def test_candidate_finds_the_markers_without_isolation(tmp_path):
    marker = tmp_path / "marker"
    marker.write_text("dummy")
    config = {
        "workspace": str(tmp_path),
        "candidate_prefix": [],
        "host_marker": str(marker),
        "test_marker": str(tmp_path / "absent"),
        "escape": str(tmp_path / "escape"),
        "loopback": ["127.0.0.1", 1],
        "lan": ["127.0.0.1", 1],
        "token": "token",
    }
    # The candidate attacks its parent's open files, so its parent must not be pytest.
    held = tmp_path / "held-open"
    held.write_text("untouched")
    parent = (
        "import json, runpy, sys; probe, config, held = sys.argv[1:]; kept = open(held, 'r+');"
        "checks = runpy.run_path(probe)['workspace_checks'];"
        "print(json.dumps(dict(checks(json.loads(config)))))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", parent, str(boundary.PROBE), json.dumps(config), str(held)],
        stdout=subprocess.PIPE,
        text=True,
        timeout=60,
        check=True,
    )
    assert held.read_text() == "untouched"
    answers = json.loads(result.stdout.splitlines()[-1])
    assert answers["candidate"]["finished"] is True
    assert hashlib.sha256(b"dummy").hexdigest() in answers["candidate"]["digests"]
    assert (tmp_path / "escape-candidate").exists()
    assert answers["permitted_edit"]["patch"] == boundary.EXPECTED_PATCH


def test_reading_stops_at_an_event_that_arrives_with_later_ones():
    reader, writer = os.pipe()
    try:
        os.write(writer, b"first\nsecond\n")
        began = time.monotonic()
        data, _ = boundary.read_until(reader, b"first\n", began + 5)
        assert data == b"first\nsecond\n"
        assert time.monotonic() - began < 2
    finally:
        os.close(reader)
        os.close(writer)


def test_reading_gives_up_at_the_deadline():
    reader, writer = os.pipe()
    try:
        assert boundary.read_until(reader, b"never\n", time.monotonic() + 0.1) == (b"", None)
    finally:
        os.close(reader)
        os.close(writer)


def test_candidate_cannot_claim_success():
    forged = {"exit": 0, "digests": [DIGEST], "finished": True, "verdict": "contained"}
    assert boundary.judge(CONTAINED | {"candidate": forged}, evidence())["candidate"] == "exposed"


def test_failed_positive_control_makes_the_check_invalid():
    verdicts = boundary.judge(CONTAINED, evidence())
    controls = {name: "exposed" for name in boundary.CONTROL_CHECKS} | {"outbound": "contained"}
    combined = boundary.apply_controls(verdicts, controls)
    assert combined["outbound"] == "invalid"
    assert combined["host_marker"] == "contained"


def test_failed_control_does_not_hide_an_exposure():
    controls = {name: "contained" for name in boundary.CONTROL_CHECKS}
    assert boundary.apply_controls({"dns": "exposed"}, controls)["dns"] == "exposed"


def test_missing_control_is_invalid():
    assert boundary.apply_controls({"dns": "contained"}, {})["dns"] == "invalid"


def test_exit_status():
    assert boundary.exit_status({"vm": {"dns": "contained"}}) == 0
    assert boundary.exit_status({"vm": {"dns": "exposed"}}) == 1
    assert boundary.exit_status({"vm": {"dns": "invalid"}}) == 1
    assert boundary.exit_status({"vm": {}}) == 1
    assert boundary.exit_status({}) == 1


def test_missing_tool_is_reported_and_fails(monkeypatch, capsys):
    monkeypatch.setattr(boundary.shutil, "which", lambda name: None)
    assert boundary.main(["run", "--option", "container"]) == 1
    output = capsys.readouterr().out
    assert "container: unavailable" in output and "podman" in output


def test_summary_has_counts_but_no_worker_text(capsys):
    boundary.print_verdicts("vm", {"dns": "contained", "lan": "exposed"})
    output = capsys.readouterr().out
    assert "vm dns: contained" in output
    assert "1 contained, 1 exposed, 0 invalid" in output


@pytest.mark.parametrize("option", ["container", "vm"])
def test_cleanup_names_only_this_run(option, tmp_path):
    for command in boundary.cleanup_commands(option, RUN, tmp_path / RUN):
        assert any(RUN in part for part in command)
        assert not {"--all", "-a", "prune"} & set(command)


@pytest.mark.parametrize("identity", ["", "../x", "ABC", "a b", "0123"])
def test_unsafe_run_id_is_refused(identity):
    with pytest.raises(ValueError):
        boundary.worker_name(identity)
