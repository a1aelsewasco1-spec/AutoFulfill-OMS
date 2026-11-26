"""Unified CLI entrypoint for AutoFulfill-OMS."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from shipper.adapters.platforms.tiktok_us import WorkflowStopError
from shipper.adapters.warehouses.registry import list_warehouses
from shipper.config import WarehouseProfile, load_profile, resolve_profile_path
from shipper.drivers.cdp import connect_browser, get_cdp_ws_endpoint
from shipper.label_parser import parse_label_pdf
from shipper.models import BrowserConnectionError
from shipper.pipeline import prepare_order, run_batch_from_csv, submit_order


def _load_warehouse_profile(warehouse: str, explicit_profile: str | None) -> WarehouseProfile:
    # Friendly alias mapping
    alias = {
        "xlwms": "xlwms_us_west",
        "us-west": "xlwms_us_west",
        "winit": "winit_us",
    }.get(warehouse.lower(), warehouse.lower())
    path = resolve_profile_path(alias, explicit_profile)
    if path and path.exists():
        return load_profile(path)
    return WarehouseProfile(
        warehouse_type=warehouse.lower(),
        display_name=warehouse,
        base_url="",
        create_url="",
        list_url="",
    )


def cmd_check(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    ws = get_cdp_ws_endpoint(auto_open=args.auto_open)
    print(f"[OK] Connected to CDP endpoint ({round((time.perf_counter()-t0)*1000, 1)}ms): {ws}")
    with sync_playwright() as p:
        browser, ctx, _ = connect_browser(p, ws_override=ws)
        print(f"[OK] Attached to browser with {len(ctx.pages)} open tab(s):")
        for idx, pg in enumerate(ctx.pages):
            print(f"  [{idx}] {(pg.title() or '')[:35]} -> {pg.url}")
        browser.close()
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    profile = _load_warehouse_profile(args.warehouse, args.profile)
    state, code = prepare_order(
        profile=profile,
        order_no=args.order,
        sku=args.sku,
        allow_carrier=args.allow_carrier,
        declare_mode=args.declare_mode,
        declare_price=args.declare_price,
        split_house_number=args.split_house_number,
        skip_size_check=args.skip_size_check,
        dry_run=args.dry_run,
        auto_submit=args.auto_submit,
        auto_open=args.auto_open,
        ws_override=args.ws,
    )
    if args.json:
        print(json.dumps(state, ensure_ascii=False))
    return code


def cmd_submit(args: argparse.Namespace) -> int:
    profile = _load_warehouse_profile(args.warehouse, args.profile)
    state, code = submit_order(profile=profile, order_no=args.order, ws_override=args.ws)
    if args.json:
        print(json.dumps(state, ensure_ascii=False))
    return code


def cmd_batch(args: argparse.Namespace) -> int:
    results = run_batch_from_csv(
        csv_path=args.input,
        default_warehouse=args.warehouse,
        profile_override=args.profile,
    )
    ok = sum(1 for r in results if r["status"] == "SUCCESS")
    print(f"\n=== 批量完成: 成功 {ok} / 总计 {len(results)} ===")
    return 0 if ok == len(results) else 2


def cmd_parse_label(args: argparse.Namespace) -> int:
    info = parse_label_pdf(args.pdf)
    print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_list_warehouses(_args: argparse.Namespace) -> int:
    print("Registered warehouse adapters:")
    for name in list_warehouses():
        print(f"  - {name}")
    return 0


def cmd_workbench(args: argparse.Namespace) -> int:
    from shipper.workbench import start_workbench

    start_workbench(port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autofulfill",
        description="AutoFulfill-OMS: Cross-border overseas warehouse auto-fulfillment CLI",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Check browser CDP connection and open tabs")
    p_chk.add_argument("--auto-open", action="store_true", help="Auto-launch browser profile if closed")
    p_chk.set_defaults(func=cmd_check)

    p_wh = sub.add_parser("list-warehouses", help="List all registered warehouse adapters")
    p_wh.set_defaults(func=cmd_list_warehouses)

    p_prep = sub.add_parser("prepare", help="Prepare single order (stop before Submit by default)")
    p_prep.add_argument("--warehouse", "-w", default="xlwms", help="Warehouse adapter: xlwms | winit | <custom>")
    p_prep.add_argument("--profile", "-p", default=None, help="Path to YAML profile file")
    p_prep.add_argument("--order", required=True, help="Platform order number")
    p_prep.add_argument("--sku", required=True, help="Target warehouse SKU")
    p_prep.add_argument("--allow-carrier", default=None, help="Explicitly allow non-USPS carrier")
    p_prep.add_argument("--declare-mode", choices=["oms_default", "order_paid"], default=None)
    p_prep.add_argument("--declare-price", default=None)
    p_prep.add_argument("--split-house-number", action="store_true")
    p_prep.add_argument("--skip-size-check", action="store_true")
    p_prep.add_argument("--dry-run", action="store_true", help="Read quote only, do not buy label")
    p_prep.add_argument("--auto-submit", action="store_true", help="Submit & verify without pausing")
    p_prep.add_argument("--auto-open", action="store_true")
    p_prep.add_argument("--ws", default=None)
    p_prep.add_argument("--json", action="store_true")
    p_prep.set_defaults(func=cmd_prepare)

    p_sub = sub.add_parser("submit", help="Submit a prepared order and verify outbound ID")
    p_sub.add_argument("--warehouse", "-w", default="xlwms", help="Warehouse adapter: xlwms | winit | <custom>")
    p_sub.add_argument("--profile", "-p", default=None)
    p_sub.add_argument("--order", required=True)
    p_sub.add_argument("--ws", default=None)
    p_sub.add_argument("--json", action="store_true")
    p_sub.set_defaults(func=cmd_submit)

    p_bat = sub.add_parser("batch", help="Serial batch fulfillment from CSV file")
    p_bat.add_argument("--input", "-i", required=True, help="CSV file with order_no,sku[,warehouse]")
    p_bat.add_argument("--warehouse", "-w", default="xlwms", help="Default warehouse when omitted in CSV")
    p_bat.add_argument("--profile", "-p", default=None)
    p_bat.set_defaults(func=cmd_batch)

    p_lbl = sub.add_parser("parse-label", help="Test local 100ms barcode decoding on a label PDF")
    p_lbl.add_argument("pdf", help="Path to shipping label PDF")
    p_lbl.set_defaults(func=cmd_parse_label)

    p_wb = sub.add_parser("workbench", help="Launch local Web visual workbench")
    p_wb.add_argument("--port", type=int, default=18765)
    p_wb.add_argument("--no-browser", action="store_true")
    p_wb.set_defaults(func=cmd_workbench)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (WorkflowStopError, BrowserConnectionError, KeyError, FileNotFoundError) as exc:
        print(f"\n[STOP] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
