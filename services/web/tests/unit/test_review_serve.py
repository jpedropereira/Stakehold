"""review_pages.py --serve (RT-4): the review app with its fake data, kept running to explore by
hand or through the Playwright MCP, and the fake logins it offers."""

import asyncio
import os
import runpy
import signal
import socket
from pathlib import Path

import httpx
import pytest
from web.auth_client.errors import InvalidCredentials

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(_SCRIPTS))


@pytest.fixture
def review_auth(scripts):
    from review_fakes import fakes

    auth, _ = fakes()
    return auth


@pytest.mark.parametrize(
    ("email", "token"), [("ann@example.com", "admin-tok"), ("bo@example.com", "user-tok")]
)
def test_fake_login_signs_in_each_review_viewer_with_any_password(review_auth, email, token):
    result = asyncio.run(review_auth.login(email=email, password="anything", client_ip="127.0.0.1"))
    assert result.set_cookie.startswith(f"stakehold_session={token};")
    assert result.user.email == email


def test_fake_login_rejects_an_unknown_email(review_auth):
    with pytest.raises(InvalidCredentials):
        asyncio.run(review_auth.login(email="eve@example.com", password="x", client_ip="127.0.0.1"))


def test_fake_logout_succeeds(review_auth):
    asyncio.run(review_auth.logout(cookie_header="stakehold_session=admin-tok"))


def test_serve_runs_the_review_app_on_loopback_until_interrupted(scripts, capsys):
    module = runpy.run_path(str(_SCRIPTS / "review_pages.py"))
    seen = {}

    def block():
        out = capsys.readouterr().out
        seen["out"] = out
        url = next(word for word in out.split() if word.startswith("http://"))
        seen["url"] = url
        seen["login"] = httpx.get(f"{url}/login").status_code
        cookies = {"stakehold_session": "admin-tok"}
        seen["page"] = httpx.get(f"{url}/portfolio/contributions", cookies=cookies).status_code
        raise KeyboardInterrupt

    module["main"].__globals__["_block"] = block
    assert module["main"](["--serve"]) == 0

    assert seen["url"].startswith("http://127.0.0.1:")
    assert (seen["login"], seen["page"]) == (200, 200)
    assert "ann@example.com (admin)" in seen["out"]
    assert "bo@example.com (user)" in seen["out"]
    assert "Stopped." in capsys.readouterr().out
    port = int(seen["url"].rsplit(":", 1)[1])
    with socket.socket() as probe, pytest.raises(ConnectionRefusedError):
        probe.connect(("127.0.0.1", port))


def test_serve_takes_a_port(scripts, capsys):
    module = runpy.run_path(str(_SCRIPTS / "review_pages.py"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def block():
        raise KeyboardInterrupt

    module["main"].__globals__["_block"] = block
    assert module["main"](["--serve", "--port", str(port)]) == 0
    assert f"http://127.0.0.1:{port}" in capsys.readouterr().out


def test_serve_stops_cleanly_on_sigterm_and_restores_the_handlers(scripts, capsys):
    module = runpy.run_path(str(_SCRIPTS / "review_pages.py"))
    before = signal.getsignal(signal.SIGTERM)

    def block():
        os.kill(os.getpid(), signal.SIGTERM)
        signal.pause()

    module["main"].__globals__["_block"] = block
    assert module["main"](["--serve"]) == 0
    assert "Stopped." in capsys.readouterr().out
    assert signal.getsignal(signal.SIGTERM) is before
