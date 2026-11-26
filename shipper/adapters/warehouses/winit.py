"""Winit (万邑通) overseas warehouse adapter with multi-tab iframe support."""

from __future__ import annotations

import time
from typing import Any, Optional

from playwright.sync_api import BrowserContext, Frame, Page

from shipper.adapters.warehouses import winit_ops
from shipper.adapters.warehouses.base import BaseWarehouseAdapter
from shipper.adapters.warehouses.registry import register_warehouse
from shipper.config import WINIT_CREATE_URL, WINIT_DEFAULT_WAREHOUSE, WINIT_LIST_URL, WarehouseProfile
from shipper.models import LabelInfo, OrderDetail, OutboundSummary, ShipmentQuote, VerifyResult


def get_winit_page(ctx: BrowserContext, create_url: str = WINIT_CREATE_URL) -> Page:
    """Reuse existing seller.winit.com.cn tab or open a new one."""
    for pg in ctx.pages:
        if "winit.com.cn" in (pg.url or ""):
            return pg
    pg = ctx.new_page()
    pg.goto(create_url, wait_until="domcontentloaded", timeout=60000)
    return pg


def get_winit_create_frame(page: Page, create_url: str = WINIT_CREATE_URL, timeout_ms: int = 20000) -> Frame:
    """Locate the currently visible Winit createOrder iframe."""
    def _find_ready_frame() -> Optional[Frame]:
        frames = [page.main_frame] + [f for f in page.frames if f != page.main_frame]
        for f in frames:
            if "WHOutbound/createOrder" in (f.url or ""):
                try:
                    for sel in ("#customerOrderNo", "#autoCompleteCode", "#warehouse_info", ".winitd-steps", "button.winitd-btn-primary"):
                        loc = f.locator(sel)
                        if loc.count() > 0 and loc.first.is_visible():
                            return f
                except Exception:
                    pass
        return None

    ready = _find_ready_frame()
    if ready:
        return ready

    triggered = False
    try:
        triggered = bool(
            page.evaluate(
                """() => {
                    const tab = [...document.querySelectorAll('.pageTabs-tab')].find(t => (t.innerText || '').includes('新增出库单'));
                    if (tab) { tab.click(); return true; }
                    const link = document.querySelector("a[href*='/WHOutbound/createOrder']");
                    if (link) { link.click(); return true; }
                    return false;
                }"""
            )
        )
    except Exception:
        triggered = False

    if not triggered and "WHOutbound/createOrder" not in (page.url or ""):
        try:
            page.goto(create_url, wait_until="domcontentloaded", timeout=30000)
        except Exception:
            pass

    t0 = time.time()
    while time.time() - t0 < timeout_ms / 1000.0:
        ready = _find_ready_frame()
        if ready:
            return ready
        time.sleep(0.5)

    for f in page.frames:
        if "WHOutbound/createOrder" in (f.url or ""):
            return f
    raise RuntimeError("Could not find WHOutbound/createOrder frame in Winit. Ensure you are logged in.")


def get_winit_list_frame(page: Page, list_url: str = WINIT_LIST_URL, timeout_ms: int = 20000) -> Frame:
    """Locate the currently visible Winit outbound order list iframe."""
    def _find_ready_list() -> Optional[Frame]:
        frames = [page.main_frame] + [f for f in page.frames if f != page.main_frame]
        for f in frames:
            if "WHOutbound/index" in (f.url or ""):
                try:
                    loc = f.locator("#keywordValue")
                    if loc.count() > 0 and loc.first.is_visible():
                        return f
                except Exception:
                    pass
        return None

    ready = _find_ready_list()
    if ready:
        return ready

    try:
        clicked = bool(
            page.evaluate(
                """() => {
                    const tab = [...document.querySelectorAll('.pageTabs-tab')].find(t => (t.innerText || '').includes('出库全部订单'));
                    if (tab) { tab.click(); return true; }
                    return false;
                }"""
            )
        )
    except Exception:
        clicked = False

    t0 = time.time()
    while time.time() - t0 < timeout_ms / 1000.0:
        ready = _find_ready_list()
        if ready:
            return ready
        if not clicked and (time.time() - t0) > 2.0:
            try:
                page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
                clicked = True
            except Exception:
                pass
        time.sleep(0.5)

    for f in page.frames:
        if "WHOutbound/index" in (f.url or ""):
            return f
    raise RuntimeError("Could not find WHOutbound/index frame in Winit.")


@register_warehouse
class WinitAdapter(BaseWarehouseAdapter):
    """Adapter for Winit (万邑通) 3PL self-pickup label fulfillment."""

    warehouse_type = "winit"

    def __init__(self, profile: WarehouseProfile):
        super().__init__(profile)
        if profile.create_url:
            winit_ops.WINIT_CREATE_URL = profile.create_url
        if profile.list_url:
            winit_ops.WINIT_LIST_URL = profile.list_url
        if profile.warehouse_code:
            winit_ops.WINIT_DEFAULT_WAREHOUSE = profile.warehouse_code

    def prewarm(self, ctx: BrowserContext) -> Page:
        create_url = self.profile.create_url or WINIT_CREATE_URL
        pg = get_winit_page(ctx, create_url=create_url)
        return pg

    def get_page_for_submit(self, ctx: BrowserContext) -> Page:
        return self.prewarm(ctx)

    def fill_outbound_form(
        self,
        pg: Page,
        order: OrderDetail,
        quote: ShipmentQuote,
        label: LabelInfo,
        target_sku: str,
        options: dict[str, Any] | None = None,
    ) -> tuple[OutboundSummary, dict[str, float]]:
        opts = options or {}
        warehouse = opts.get("warehouse") or self.profile.warehouse_code or WINIT_DEFAULT_WAREHOUSE
        create_url = self.profile.create_url or WINIT_CREATE_URL
        create_frame = get_winit_create_frame(pg, create_url=create_url)

        winit_summary, timings = winit_ops.fill_winit_outbound_form(
            page=pg,
            frame=create_frame,
            order=order,
            quote=quote,
            label=label,
            target_sku=target_sku,
            warehouse=warehouse,
        )
        summary = OutboundSummary(
            warehouse_type=self.warehouse_type,
            warehouse=winit_summary.warehouse,
            order_no=winit_summary.order_no,
            sku=winit_summary.sku,
            product_name=winit_summary.product_name,
            available_stock_before=winit_summary.available_stock_before,
            outbound_qty=winit_summary.outbound_qty,
            tracking_no=winit_summary.tracking_no,
            label_filename=winit_summary.label_filename,
            screenshot_path=winit_summary.screenshot_path,
            carrier_or_product=winit_summary.winit_product,
            estimated_fee=winit_summary.estimated_fee,
            extra={
                "delivery_type": winit_summary.delivery_type,
                "fulfillment_scenario": winit_summary.fulfillment_scenario,
                "stock_grade": winit_summary.stock_grade,
            },
        )
        return summary, timings

    def submit_and_verify(
        self,
        pg: Page,
        order_no: str,
        expected_tracking_no: str,
        expected_sku: str,
    ) -> tuple[VerifyResult, dict[str, float]]:
        create_url = self.profile.create_url or WINIT_CREATE_URL
        list_url = self.profile.list_url or WINIT_LIST_URL
        create_frame = get_winit_create_frame(pg, create_url=create_url)
        res, timings = winit_ops.submit_and_verify_winit(
            page=pg,
            create_frame=create_frame,
            get_list_frame_fn=lambda p: get_winit_list_frame(p, list_url=list_url),
            order_no=order_no,
            expected_tracking_no=expected_tracking_no,
            expected_sku=expected_sku,
        )
        return (
            VerifyResult(
                warehouse_type=self.warehouse_type,
                outbound_no=res.outbound_no,
                status=res.status,
                order_no=res.order_no,
                tracking_no=res.tracking_no,
                sku_text=res.sku_text,
                verified=res.verified,
                note=res.note,
                screenshot_path=res.screenshot_path,
                fee=res.fee,
                carrier_or_product=res.winit_product,
            ),
            timings,
        )
