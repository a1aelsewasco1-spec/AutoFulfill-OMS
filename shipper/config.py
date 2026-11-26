"""Environment & YAML profile configuration loader (zero hardcoded secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # Pure-stdlib fallback when python-dotenv is not installed
    def load_dotenv(dotenv_path: Path | str | None = None) -> bool:  # type: ignore[misc]
        if not dotenv_path:
            return False
        p = Path(dotenv_path)
        if not p.exists():
            return False
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        return True

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# === Browser Driver Settings (from .env) ===
BROWSER_DRIVER = os.getenv("BROWSER_DRIVER", "roxy").strip().lower()
ROXY_API_BASE = os.getenv("ROXY_API_BASE", "http://127.0.0.1:50000").rstrip("/")
ROXY_API_KEY = os.getenv("ROXY_API_KEY", "").strip()
ROXY_WORKSPACE_ID = os.getenv("ROXY_WORKSPACE_ID", "").strip()
ROXY_DIR_ID = os.getenv("ROXY_DIR_ID", "").strip()
CHROME_CDP_HTTP = os.getenv("CHROME_CDP_HTTP", "http://127.0.0.1:9222").rstrip("/")

# === Platform URLs ===
TIKTOK_BASE = os.getenv("TIKTOK_BASE", "https://seller.us.tiktokshopglobalselling.com").rstrip("/")
TIKTOK_ORDER_DETAIL_URL = TIKTOK_BASE + "/order/detail?order_no={order_no}&shop_region=US"
TIKTOK_ORDER_MANAGE_URL = TIKTOK_BASE + "/order?selected_sort=6&tab=to_ship"
TIKTOK_LABELS_URL = TIKTOK_BASE + "/shipment/labels"

# === Default Warehouse URLs & Settings (overridden by profile YAML) ===
OMS_BASE = os.getenv("OMS_BASE", "https://oms.xlwms.com").rstrip("/")
OMS_CREATE_URL = OMS_BASE + "/warehouse/packet/create"
OMS_LIST_URL = OMS_BASE + "/warehouse/packet"
OMS_WAREHOUSE = os.getenv("OMS_WAREHOUSE", "YOUR_WAREHOUSE_CODE")
OMS_LOGISTICS_CHANNEL = os.getenv("OMS_LOGISTICS_CHANNEL", "上传物流面单 (Upload_Shipping_Label)")
OMS_PLATFORM = os.getenv("OMS_PLATFORM", "TikTok")
OMS_SHOP = os.getenv("OMS_SHOP", "YOUR_SHOP_NAME")
OMS_COUNTRY = os.getenv("OMS_COUNTRY", "United States of America (USA)")

WINIT_BASE = os.getenv("WINIT_BASE", "https://seller.winit.com.cn").rstrip("/")
WINIT_CREATE_URL = WINIT_BASE + "/WHOutbound/createOrder"
WINIT_LIST_URL = WINIT_BASE + "/WHOutbound/index"
WINIT_DEFAULT_WAREHOUSE = os.getenv("WINIT_DEFAULT_WAREHOUSE", "USKY5 Warehouse")
TIKTOK_WINIT_WAREHOUSE_NAME = os.getenv("TIKTOK_WINIT_WAREHOUSE_NAME", "万邑通")

# === Carrier Service Mapping (Strict Guardrail: never silently fallback) ===
CARRIER_SERVICE_MAP: dict[str, str] = {
    "USPS Ground Advantage": "USPS",
}
WINIT_CARRIER_SERVICE_MAP: dict[str, str] = {
    "USPS Ground Advantage": "USPS -3PL- US",
    "USPS": "USPS -3PL- US",
}

# === Fulfillment Policy Defaults ===
DEFAULT_DECLARE_PRICE_MODE = os.getenv("DEFAULT_DECLARE_PRICE_MODE", "oms_default")
DEFAULT_SPLIT_HOUSE_NUMBER = os.getenv("DEFAULT_SPLIT_HOUSE_NUMBER", "false").lower() in ("1", "true", "yes")

# === Local Paths ===
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "~/Downloads")).expanduser()
STATE_DIR = Path(os.getenv("STATE_DIR", str(PROJECT_ROOT / "state"))).expanduser()
STATE_DIR.mkdir(parents=True, exist_ok=True)

# === US 50 States + DC / PR Mapping ===
US_STATES: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
    "PR": "Puerto Rico",
}
US_STATE_NAME_TO_ABBR = {v.lower(): k for k, v in US_STATES.items()}


def format_oms_state(raw_state: str) -> str:
    """Normalize 'California' / 'CA' / 'Nevada(NV)' -> 'California (CA)'."""
    s = (raw_state or "").strip()
    if not s:
        return ""
    if s.upper() in US_STATES:
        abbr = s.upper()
        return f"{US_STATES[abbr]} ({abbr})"
    low = s.lower()
    if low in US_STATE_NAME_TO_ABBR:
        abbr = US_STATE_NAME_TO_ABBR[low]
        return f"{US_STATES[abbr]} ({abbr})"
    for abbr, name in US_STATES.items():
        if name.lower() in low:
            return f"{name} ({abbr})"
    return s


@dataclass
class WarehouseProfile:
    """Declarative YAML profile for any overseas warehouse adapter."""

    warehouse_type: str
    display_name: str
    base_url: str
    create_url: str
    list_url: str
    warehouse_code: str = ""
    logistics_channel: str = ""
    platform: str = "TikTok"
    shop: str = ""
    country: str = "United States of America (USA)"
    tiktok_warehouse_filter: str = ""
    carrier_map: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


def load_profile(profile_path: str | Path) -> WarehouseProfile:
    """Load a WarehouseProfile from a YAML file."""
    path = Path(profile_path)
    if not path.exists():
        raise FileNotFoundError(f"Profile file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    known_keys = {
        "warehouse_type",
        "display_name",
        "base_url",
        "create_url",
        "list_url",
        "warehouse_code",
        "logistics_channel",
        "platform",
        "shop",
        "country",
        "tiktok_warehouse_filter",
        "carrier_map",
    }
    extra = {k: v for k, v in raw.items() if k not in known_keys}
    return WarehouseProfile(
        warehouse_type=str(raw.get("warehouse_type", "")).strip().lower(),
        display_name=str(raw.get("display_name", path.stem)),
        base_url=str(raw.get("base_url", "")).rstrip("/"),
        create_url=str(raw.get("create_url", "")),
        list_url=str(raw.get("list_url", "")),
        warehouse_code=str(raw.get("warehouse_code", "")),
        logistics_channel=str(raw.get("logistics_channel", "")),
        platform=str(raw.get("platform", "TikTok")),
        shop=str(raw.get("shop", "")),
        country=str(raw.get("country", "United States of America (USA)")),
        tiktok_warehouse_filter=str(raw.get("tiktok_warehouse_filter", "")),
        carrier_map=dict(raw.get("carrier_map") or {}),
        extra=extra,
    )


def resolve_profile_path(warehouse: str, explicit_profile: Optional[str] = None) -> Optional[Path]:
    """Find local profile first (`*.local.yaml`), falling back to example YAML."""
    if explicit_profile:
        return Path(explicit_profile)
    profiles_dir = PROJECT_ROOT / "profiles"
    candidates = [
        profiles_dir / f"{warehouse}.local.yaml",
        profiles_dir / f"{warehouse}.yaml",
        profiles_dir / f"{warehouse}.example.yaml",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None
