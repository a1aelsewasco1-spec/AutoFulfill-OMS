"""Automated tests for AutoFulfill-OMS core modules, adapters, and secret hygiene."""

from __future__ import annotations

from pathlib import Path

from shipper.adapters.warehouses.registry import create_warehouse_adapter, list_warehouses
from shipper.config import PROJECT_ROOT, format_oms_state, load_profile
from shipper.label_parser import extract_from_barcode_text
from tools.check_secrets import scan_repo


def test_usps_gs1_barcode_parsing() -> None:
    raw = "42090210\x1d9200190396055200012345"
    tracking, zip5, carrier = extract_from_barcode_text(raw)
    assert tracking == "9200190396055200012345"
    assert zip5 == "90210"
    assert carrier == "USPS"


def test_ups_and_fedex_barcode_parsing() -> None:
    tracking, zip5, carrier = extract_from_barcode_text("1Z999AA10123456784")
    assert tracking == "1Z999AA10123456784"
    assert carrier == "UPS"
    assert zip5 == ""

    tracking2, _, carrier2 = extract_from_barcode_text("123456789012")
    assert tracking2 == "123456789012"
    assert carrier2 == "FEDEX"


def test_us_state_formatting() -> None:
    assert format_oms_state("CA") == "California (CA)"
    assert format_oms_state("california") == "California (CA)"
    assert format_oms_state("Nevada(NV)") == "Nevada (NV)"
    assert format_oms_state("NY") == "New York (NY)"


def test_builtin_warehouse_registry_and_profiles() -> None:
    warehouses = list_warehouses()
    assert "xlwms" in warehouses
    assert "winit" in warehouses

    xl_profile = load_profile(PROJECT_ROOT / "profiles" / "xlwms_us_west.example.yaml")
    xl_adapter = create_warehouse_adapter(xl_profile)
    assert xl_adapter.warehouse_type == "xlwms"

    wi_profile = load_profile(PROJECT_ROOT / "profiles" / "winit_us.example.yaml")
    wi_adapter = create_warehouse_adapter(wi_profile)
    assert wi_adapter.warehouse_type == "winit"


def test_zero_secrets_or_pii_leaks() -> None:
    findings = scan_repo(PROJECT_ROOT)
    assert findings == [], f"Secret/PII leak detected: {findings}"
