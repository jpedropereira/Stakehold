"""Run an authenticated Stakehold browser smoke check and capture local screenshots."""

import argparse
import json
import secrets
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

FONT_DIR = Path(__file__).with_name("fonts")
FONT_ORIGIN = "https://fonts.gstatic.com/stakehold-worktree/"


def offline_fonts(context):
    context.route(
        "https://fonts.googleapis.com/**",
        lambda route: route.fulfill(path=FONT_DIR / "verification.css", content_type="text/css"),
    )
    files = {FONT_ORIGIN + font.name: font for font in FONT_DIR.glob("*.woff2")}

    def font_response(route):
        path = files.get(route.request.url)
        if path is None:
            route.abort()
        else:
            route.fulfill(
                path=path,
                content_type="font/woff2",
                headers={"access-control-allow-origin": "*"},
            )

    context.route(FONT_ORIGIN + "*", font_response)


def verify_fonts(page):
    loaded = page.evaluate("""
        async () => {
            const fonts = ['600 16px Fraunces', '400 16px Inter',
                           '400 16px "IBM Plex Mono"', '500 16px "IBM Plex Mono"'];
            const faces = await Promise.all(fonts.map(name => document.fonts.load(name)));
            await document.fonts.ready;
            return faces.every(group => group.length > 0);
        }
    """)
    if not loaded:
        raise RuntimeError("The offline verification fonts did not load")


def submit(page, action):
    page.locator(f'form[action="{action}"] button[type="submit"]').click()


def exercise(page, base):
    email = f"worktree-{uuid.uuid4().hex}@example.com"
    password = secrets.token_urlsafe(24)
    page.goto(base + "/signup")
    page.locator("#display_name").fill("Worktree Demo")
    page.locator("#email").fill(email)
    page.locator("#password").fill(password)
    submit(page, "/signup")
    page.wait_for_url(lambda url: urlsplit(url).path != "/signup")

    page.goto(base + "/login")
    if urlsplit(page.url).path == "/login":
        page.locator("#email").fill(email)
        page.locator("#password").fill(password)
        submit(page, "/login")
        page.wait_for_url(lambda url: urlsplit(url).path != "/login")

    page.goto(base + "/accounts")
    page.locator("#broker").select_option("__custom__")
    page.locator("#custom_broker").fill("Worktree Broker")
    page.locator("#account_label").fill("Worktree Demo")
    submit(page, "/accounts")
    expect(
        page.get_by_role("link", name="Worktree Demo holdings", exact=True).first
    ).to_be_visible()

    page.goto(base + "/transactions/new?account=Worktree%20Demo")
    page.locator("#transaction_type").select_option("BUY")
    fields = {
        "broker_transaction_ref": "worktree-buy",
        "trade_datetime": "2024-01-03T12:00",
        "instrument_identifier": "WTDEMO",
        "quantity": "2",
        "price": "100",
        "native_currency": "USD",
        "fx_rate": "1.1",
    }
    for field, value in fields.items():
        page.locator(f"#{field}").fill(value)
    with page.expect_response(
        lambda response: urlsplit(response.url).path == "/transactions/new"
        and response.request.method == "POST"
    ):
        submit(page, "/transactions/new")
    expect(page.get_by_text("Transaction saved.", exact=True)).to_be_visible()

    page.goto(base + "/portfolio?account=Worktree%20Demo")
    expect(page.get_by_text("WTDEMO", exact=True).first).to_be_visible()

    page.goto(base + "/settings/pedro")
    expect(page.get_by_role("heading", name="AI processing", exact=True)).to_be_visible()
    expect(page.locator("#ai-processing fieldset")).to_be_enabled()

    model = page.locator("#pedro-model")
    use_default = model.get_by_role("radio", name="Use default (Haiku 5.5)", exact=True)
    opus = model.get_by_role("radio", name="Opus 5.5", exact=False)
    expect(use_default).to_be_checked()
    opus.check()
    submit(page, "/settings/pedro/model")
    expect(model.get_by_text("Saved.", exact=True)).to_be_visible()
    expect(opus).to_be_checked()
    use_default.check()
    # "Saved." is still on screen from the first save, so wait for this save's own response;
    # leaving the page sooner would cut the request off.
    with page.expect_response(
        lambda response: urlsplit(response.url).path == "/settings/pedro/model"
        and response.request.method == "POST"
    ) as saved:
        submit(page, "/settings/pedro/model")
    saved.value.finished()
    expect(model.get_by_text("Saved.", exact=True)).to_be_visible()
    expect(use_default).to_be_checked()
    expect(page.locator("#ai-processing input[value=off]")).to_be_checked()
    page.goto(base + "/settings/pedro")
    expect(use_default).to_be_checked()


def run(base, directory, command, path):
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
        or any(ord(char) < 32 for char in path)
    ):
        raise SystemExit("Pass a local application path beginning with one slash")
    output = directory / uuid.uuid4().hex
    output.mkdir(mode=0o700)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for name, viewport in (("desktop", (1440, 900)), ("mobile", (390, 844))):
                context = browser.new_context(
                    viewport=dict(zip(("width", "height"), viewport, strict=True)),
                    device_scale_factor=1,
                    locale="en-US",
                    timezone_id="UTC",
                    color_scheme="light",
                    reduced_motion="reduce",
                    is_mobile=name == "mobile",
                    has_touch=name == "mobile",
                )
                offline_fonts(context)
                page = context.new_page()

                # Keep credentials, response bodies and query strings out of diagnostics.
                page.on("pageerror", lambda _: errors.append("Uncaught page exception"))
                page.on(
                    "console",
                    lambda event: (
                        errors.append("Browser console error") if event.type == "error" else None
                    ),
                )
                page.on(
                    "requestfailed",
                    lambda request: (
                        errors.append(f"Failed request: {urlsplit(request.url).path}")
                        if request.url.startswith(base + "/")
                        else None
                    ),
                )
                page.on(
                    "response",
                    lambda response: (
                        errors.append(f"HTTP {response.status}: {urlsplit(response.url).path}")
                        if response.status >= 400 and response.url.startswith(base + "/")
                        else None
                    ),
                )
                try:
                    exercise(page, base)
                    if command == "screenshot":
                        if urlsplit(page.url).path != path:
                            page.goto(base + path)
                        if not page.url.startswith(base + "/"):
                            raise RuntimeError("Capture navigation left the worktree")
                        verify_fonts(page)
                        target = output / f"{name}.png"
                        page.screenshot(path=target, animations="disabled", full_page=True)
                        print(target)
                except Exception:
                    errors.append(f"{name} scenario did not finish")
                    raise
                finally:
                    context.close()
        finally:
            browser.close()
            report = output / "report.json"
            report.write_text(json.dumps({"url": base, "errors": errors}, indent=2) + "\n")
            print(report)
            # CI keeps neither the report nor the directory, so the log has to say what failed.
            for error in errors:
                print(f"Browser error: {error}", file=sys.stderr)
    if errors:
        raise SystemExit("Browser verification reported errors. See report.json.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("directory", type=Path)
    parser.add_argument("command", choices=["test-e2e", "screenshot"])
    parser.add_argument("--path", default="/settings/pedro")
    arguments = parser.parse_args()
    run(arguments.url, arguments.directory, arguments.command, arguments.path)
