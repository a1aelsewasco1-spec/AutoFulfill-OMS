"""Browser CDP drivers (RoxyBrowser local API + generic Chrome/Edge CDP)."""

from __future__ import annotations

import time
from typing import Optional

import requests
from playwright.sync_api import Browser, BrowserContext, Page, Playwright

from shipper.config import (
    BROWSER_DRIVER,
    CHROME_CDP_HTTP,
    ROXY_API_BASE,
    ROXY_API_KEY,
    ROXY_DIR_ID,
    ROXY_WORKSPACE_ID,
    TIKTOK_BASE,
)
from shipper.models import BrowserConnectionError


def _ws_from_http_debug(http_addr: str) -> str:
    base = http_addr if http_addr.startswith("http") else f"http://{http_addr}"
    try:
        r = requests.get(f"{base.rstrip('/')}/json/version", timeout=3)
        r.raise_for_status()
        ws = r.json().get("webSocketDebuggerUrl")
    except Exception as exc:
        raise BrowserConnectionError(f"Failed to query CDP endpoint {base}/json/version: {exc}") from exc
    if not ws:
        raise BrowserConnectionError(f"Missing webSocketDebuggerUrl in {base}/json/version")
    return ws


def _open_roxy_window(dir_id: str) -> str:
    headers = {"token": ROXY_API_KEY, "Content-Type": "application/json"}
    body = {"workspaceId": ROXY_WORKSPACE_ID, "dirId": dir_id}
    resp = requests.post(f"{ROXY_API_BASE}/browser/open", json=body, headers=headers, timeout=30)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        raise BrowserConnectionError(f"RoxyBrowser auto-open failed: {payload}")
    data = payload.get("data") or {}
    ws = data.get("ws") or data.get("webSocketDebuggerUrl")
    if ws:
        return ws
    if data.get("http"):
        return _ws_from_http_debug(data["http"])
    time.sleep(2)
    return get_cdp_ws_endpoint(dir_id=dir_id, auto_open=False, driver="roxy")


def get_cdp_ws_endpoint(
    dir_id: str = ROXY_DIR_ID,
    auto_open: bool = False,
    timeout: float = 5.0,
    driver: str = BROWSER_DRIVER,
) -> str:
    """Resolve CDP WebSocket URL for either RoxyBrowser or standard Chrome/Edge CDP."""
    if driver == "chrome_cdp":
        return _ws_from_http_debug(CHROME_CDP_HTTP)

    if not ROXY_API_KEY or not dir_id:
        raise BrowserConnectionError(
            "Missing ROXY_API_KEY or ROXY_DIR_ID in .env. "
            "Copy .env.example to .env and fill in your browser settings, or set BROWSER_DRIVER=chrome_cdp."
        )

    headers = {"token": ROXY_API_KEY}
    url = f"{ROXY_API_BASE}/browser/connection_info"
    try:
        resp = requests.get(url, params={"dirIds": dir_id}, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        raise BrowserConnectionError(
            f"RoxyBrowser local API unreachable ({ROXY_API_BASE}). Ensure RoxyBrowser is running: {exc}"
        ) from exc

    rows = payload.get("data") or []
    for row in rows:
        ws = row.get("ws") or row.get("webSocketDebuggerUrl")
        if ws:
            return ws
        http_addr = row.get("http")
        if http_addr:
            return _ws_from_http_debug(http_addr)

    if auto_open:
        return _open_roxy_window(dir_id)

    raise BrowserConnectionError(
        f"RoxyBrowser profile dirId={dir_id} is not open. "
        f"Open it in RoxyBrowser (or pass --auto-open) and retry."
    )


def connect_browser(
    playwright: Playwright,
    ws_override: Optional[str] = None,
    auto_open: bool = False,
    driver: str = BROWSER_DRIVER,
) -> tuple[Browser, BrowserContext, str]:
    """Attach Playwright to an existing Chromium/RoxyBrowser session preserving cookies."""
    ws = ws_override or get_cdp_ws_endpoint(auto_open=auto_open, driver=driver)
    browser = playwright.chromium.connect_over_cdp(ws, timeout=60000)
    if not browser.contexts:
        raise BrowserConnectionError("Connected to CDP, but no active browser context found.")
    return browser, browser.contexts[0], ws


def find_or_open_page(
    ctx: BrowserContext,
    url_keyword: str,
    fallback_url: str,
    prefer_exact_prefix: Optional[str] = None,
) -> Page:
    """Reuse an existing matching tab to avoid memory bloat and redundant logins."""
    if prefer_exact_prefix:
        for pg in ctx.pages:
            if (pg.url or "").startswith(prefer_exact_prefix):
                return pg
    for pg in ctx.pages:
        if url_keyword in (pg.url or ""):
            return pg
    pg = ctx.new_page()
    pg.goto(fallback_url, wait_until="domcontentloaded", timeout=60000)
    return pg


def get_tiktok_list_page(ctx: BrowserContext) -> Page:
    """Reuse a persistent TikTok order list tab (avoids reloading 20k-row tables per order)."""
    for pg in ctx.pages:
        url = pg.url or ""
        if "tiktokshopglobalselling.com/order" in url and "/order/detail" not in url and "live_package_shipping" not in url:
            return pg
    for pg in ctx.pages:
        url = pg.url or ""
        if "tiktokshopglobalselling.com/order" in url and "/order/detail" not in url:
            return pg
    pg = ctx.new_page()
    pg.goto(f"{TIKTOK_BASE}/order?view_mode=orders", wait_until="commit", timeout=60000)
    return pg


def get_tiktok_detail_page(ctx: BrowserContext, list_page: Optional[Page] = None) -> Page:
    """Reuse a dedicated TikTok order detail tab separate from the list tab."""
    for pg in ctx.pages:
        if pg is list_page:
            continue
        url = pg.url or ""
        if "tiktokshopglobalselling.com/order/detail" in url or "tiktokshopglobalselling.com/shipment/labels" in url:
            return pg
    return ctx.new_page()
