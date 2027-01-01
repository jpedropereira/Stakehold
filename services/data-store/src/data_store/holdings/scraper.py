import json
from datetime import datetime
from urllib.parse import urlencode, urlsplit, urlunsplit

from playwright.sync_api import sync_playwright

# iShares shows a Terms & Conditions modal and a separate OneTrust cookie banner on first
# visit; both can intercept clicks on the actual page if left open. Neither is guaranteed to
# appear (e.g. a persisted consent cookie can skip them), so both are dismissed best-effort.
TNC_MODAL_SELECTOR = ".oneds-tnc-modal"
TNC_ACCEPT_SELECTOR = ".oneds-tnc-modal a.oneds-button-v2-primary"
COOKIE_BANNER_SELECTOR = "#onetrust-accept-btn-handler"

HOLDINGS_CONTEXT_SELECTOR = 'walrus-render-on-client[componentkey="HoldingsTable"]'
DOWNLOAD_HOLDINGS_BUTTON_SELECTOR = 'button[aria-label="Download Holdings"]'
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class ScraperError(Exception):
    """Raised when the holdings CSV download link can't be resolved from the fund page."""


def get_holdings_csv_url(fund_url: str, *, timeout_ms: int = 60000) -> str:
    """Resolve the current holdings CSV using the fund page's report date and context.

    Current iShares pages publish the HoldingsTable component's input in the server-rendered
    page. This allows the same document URL as the download button to be resolved even when
    the table fails to render. Older pages still use the browser's download request.
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                locale="en-GB",
                timezone_id="Europe/London",
                user_agent=USER_AGENT,
            )
            page = context.new_page()
            page.set_default_timeout(timeout_ms)
            page.goto(fund_url, wait_until="domcontentloaded")

            _dismiss_if_present(page, TNC_MODAL_SELECTOR, TNC_ACCEPT_SELECTOR)
            _dismiss_if_present(page, COOKIE_BANNER_SELECTOR, COOKIE_BANNER_SELECTOR)

            document_url = _holdings_context_url(page)
            if document_url is not None:
                return document_url

            try:
                with page.expect_request(_is_holdings_document_request) as request_info:
                    page.locator(DOWNLOAD_HOLDINGS_BUTTON_SELECTOR).click()
            except Exception as e:
                raise ScraperError(
                    f"Could not resolve the holdings CSV download link on {fund_url}: {e}"
                ) from e

            return request_info.value.url
        finally:
            browser.close()


def _holdings_context_url(page) -> str | None:
    context_element = page.locator(HOLDINGS_CONTEXT_SELECTOR)
    if context_element.count() != 1:
        return None

    try:
        properties = json.loads(context_element.get_attribute("componentprops") or "{}")
        context = properties["context"]
        report_date = properties["initAsOfDates"]["all"]
        datetime.strptime(report_date, "%Y%m%d")
        api = urlsplit(properties["apiHost"])
        suffix = "/v2/get-product-data"
        if (
            api.scheme != "https"
            or api.netloc != "www.blackrock.com"
            or not api.path.startswith("/varnish-api/")
            or not api.path.endswith(suffix)
            or context["appSubType"] != "ISHARES"
            or not context["productId"].isdigit()
        ):
            return None
        query = urlencode(
            {
                "appType": "PRODUCT_PAGE",
                "appSubType": context["appSubType"],
                "targetSite": context["targetSite"],
                "locale": context["locale"],
                "portfolioId": context["productId"],
                "userType": context["userType"],
                "asOfDate": report_date,
                "component": "holdings",
            }
        )
    except AttributeError, KeyError, TypeError, ValueError:
        return None
    path = api.path.removesuffix(suffix) + "/v1/get-fund-document"
    return urlunsplit((api.scheme, api.netloc, path, query, ""))


def _is_holdings_document_request(request) -> bool:
    return "get-fund-document" in request.url and "component=holdings" in request.url


def _dismiss_if_present(page, wait_selector: str, click_selector: str) -> None:
    try:
        page.wait_for_selector(wait_selector, timeout=8000)
        page.click(click_selector)
    except Exception:
        pass  # not shown this run (e.g. consent already recorded) — nothing to dismiss
