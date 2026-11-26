"""Shared data models and domain exceptions for AutoFulfill-OMS."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


class WorkflowStopError(RuntimeError):
    """Raised when a safety guardrail is triggered or human intervention is required."""


class BrowserConnectionError(RuntimeError):
    """Raised when CDP browser connection fails or target window is not open."""


@dataclass
class OrderDetail:
    order_no: str
    status: str
    warehouse_name: str
    warehouse_id: str
    product_name: str
    size: str
    seller_sku: str
    quantity: int
    item_paid_price: str
    order_total: str
    recipient: str
    phone: str
    street_line1: str
    street_line2: str
    city: str
    state_raw: str
    state_oms: str
    country: str
    zip_code: str
    existing_tracking_no: str = ""
    raw_address_lines: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ShipmentQuote:
    recommended_service: str
    oms_carrier: str
    estimated_fee: str
    package_weight: str
    package_dimensions: str
    batch_id: str = ""
    already_shipped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LabelInfo:
    pdf_path: str
    tracking_no: str
    zip5: str
    carrier_hint: str
    raw_barcodes: list[str]
    method: str
    elapsed_ms: float
    preview_png: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OutboundSummary:
    warehouse_type: str
    warehouse: str
    order_no: str
    sku: str
    product_name: str
    available_stock_before: int
    outbound_qty: int
    tracking_no: str
    label_filename: str
    screenshot_path: str
    carrier_or_product: str = ""
    estimated_fee: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerifyResult:
    warehouse_type: str
    outbound_no: str
    status: str
    order_no: str
    tracking_no: str
    sku_text: str
    verified: bool
    note: str
    screenshot_path: str
    fee: str = ""
    carrier_or_product: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
