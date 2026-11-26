"""XLWMS (领星 / 美西海外仓 OMS) warehouse adapter."""

from __future__ import annotations

from typing import Any

from playwright.sync_api import BrowserContext, Page

from shipper.adapters.warehouses import xlwms_ops
from shipper.adapters.warehouses.base import BaseWarehouseAdapter
from shipper.adapters.warehouses.registry import register_warehouse
from shipper.config import DEFAULT_DECLARE_PRICE_MODE, DEFAULT_SPLIT_HOUSE_NUMBER, WarehouseProfile
from shipper.drivers.cdp import find_or_open_page
from shipper.models import LabelInfo, OrderDetail, OutboundSummary, ShipmentQuote, VerifyResult


@register_warehouse
class XlwmsAdapter(BaseWarehouseAdapter):
    """Adapter for XLWMS / Lingxing Overseas Warehouse OMS (e.g. US West MX001)."""

    warehouse_type = "xlwms"

    def __init__(self, profile: WarehouseProfile):
        super().__init__(profile)
        # Apply profile overrides onto xlwms_ops module-level config
        if profile.create_url:
            xlwms_ops.OMS_CREATE_URL = profile.create_url
        if profile.list_url:
            xlwms_ops.OMS_LIST_URL = profile.list_url
        if profile.warehouse_code:
            xlwms_ops.OMS_WAREHOUSE = profile.warehouse_code
        if profile.logistics_channel:
            xlwms_ops.OMS_LOGISTICS_CHANNEL = profile.logistics_channel
        if profile.platform:
            xlwms_ops.OMS_PLATFORM = profile.platform
        if profile.shop:
            xlwms_ops.OMS_SHOP = profile.shop
        if profile.country:
            xlwms_ops.OMS_COUNTRY = profile.country

    def prewarm(self, ctx: BrowserContext) -> Page:
        create_url = self.profile.create_url or xlwms_ops.OMS_CREATE_URL
        list_url = self.profile.list_url or xlwms_ops.OMS_LIST_URL
        base_host = (self.profile.base_url or "oms.xlwms.com").replace("https://", "").replace("http://", "")
        pg = find_or_open_page(
            ctx,
            url_keyword=base_host,
            fallback_url=create_url,
            prefer_exact_prefix=create_url,
        )
        cur = (pg.url or "").rstrip("/")
        if cur == list_url.rstrip("/") or "/warehouse/packet?" in cur:
            clicked_new = pg.evaluate(
                """() => {
                    const btn = [...document.querySelectorAll('button')]
                        .find(b => b.offsetParent !== null && (b.innerText || '').trim() === '新建');
                    if (btn) { btn.click(); return true; }
                    return false;
                }"""
            )
            if clicked_new:
                return pg
        if not (pg.url or "").startswith(create_url):
            pg.goto(create_url, wait_until="commit", timeout=60000)
        else:
            pg.reload(wait_until="commit", timeout=60000)
        return pg

    def get_page_for_submit(self, ctx: BrowserContext) -> Page:
        create_url = self.profile.create_url or xlwms_ops.OMS_CREATE_URL
        return find_or_open_page(
            ctx,
            url_keyword=create_url.replace("https://", "").replace("http://", ""),
            fallback_url=create_url,
        )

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
        oms_summary, timings = xlwms_ops.fill_oms_outbound_form(
            pg=pg,
            order=order,
            quote=quote,
            label=label,
            target_sku=target_sku,
            declare_price_mode=opts.get("declare_mode", DEFAULT_DECLARE_PRICE_MODE),
            declare_price_override=opts.get("declare_price"),
            split_house_number=bool(opts.get("split_house_number", DEFAULT_SPLIT_HOUSE_NUMBER)),
        )
        summary = OutboundSummary(
            warehouse_type=self.warehouse_type,
            warehouse=oms_summary.warehouse,
            order_no=oms_summary.platform_order_no,
            sku=oms_summary.sku,
            product_name=oms_summary.product_name,
            available_stock_before=oms_summary.available_stock_before,
            outbound_qty=oms_summary.outbound_qty,
            tracking_no=oms_summary.tracking_no,
            label_filename=oms_summary.label_filename,
            screenshot_path=oms_summary.screenshot_path,
            carrier_or_product=oms_summary.carrier,
            estimated_fee=quote.estimated_fee,
            extra={
                "logistics_channel": oms_summary.logistics_channel,
                "platform": oms_summary.platform,
                "shop": oms_summary.shop,
                "declare_price": oms_summary.declare_price,
                "declare_price_source": oms_summary.declare_price_source,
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
        res, timings = xlwms_ops.submit_and_verify_oms(
            pg=pg,
            order_no=order_no,
            expected_tracking_no=expected_tracking_no,
            expected_sku=expected_sku,
        )
        return (
            VerifyResult(
                warehouse_type=self.warehouse_type,
                outbound_no=res.outbound_no,
                status=res.status,
                order_no=res.platform_order_no,
                tracking_no=res.tracking_no,
                sku_text=res.sku_text,
                verified=res.verified,
                note=res.note,
                screenshot_path=res.screenshot_path,
            ),
            timings,
        )
