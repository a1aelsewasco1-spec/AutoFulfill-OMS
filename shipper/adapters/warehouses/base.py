"""Abstract base class for all overseas warehouse adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from playwright.sync_api import BrowserContext, Page

from shipper.config import WarehouseProfile
from shipper.models import LabelInfo, OrderDetail, OutboundSummary, ShipmentQuote, VerifyResult


class BaseWarehouseAdapter(ABC):
    """Unified 4-method contract for plugging any overseas warehouse into AutoFulfill-OMS.

    To automate a new manual warehouse (e.g. Goodcang, Lecangs, 4PX, ECCANG, or custom WMS),
    subclass BaseWarehouseAdapter and register it in `shipper/adapters/warehouses/registry.py`.
    """

    warehouse_type: str = ""

    def __init__(self, profile: WarehouseProfile):
        self.profile = profile

    @abstractmethod
    def prewarm(self, ctx: BrowserContext) -> Page:
        """Non-blocking prewarm/open of the warehouse outbound order creation page."""

    @abstractmethod
    def fill_outbound_form(
        self,
        pg: Page,
        order: OrderDetail,
        quote: ShipmentQuote,
        label: LabelInfo,
        target_sku: str,
        options: dict[str, Any] | None = None,
    ) -> tuple[OutboundSummary, dict[str, float]]:
        """Fill outbound form, check stock guardrail, upload label PDF, screenshot, STOP before Submit."""

    @abstractmethod
    def submit_and_verify(
        self,
        pg: Page,
        order_no: str,
        expected_tracking_no: str,
        expected_sku: str,
    ) -> tuple[VerifyResult, dict[str, float]]:
        """Click Submit, switch to order list, reset filters, and verify outbound order ID & status."""

    def get_page_for_submit(self, ctx: BrowserContext) -> Page:
        """Locate the active warehouse page before calling submit_and_verify."""
        return self.prewarm(ctx)
