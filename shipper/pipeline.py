"""Warehouse-agnostic auto-fulfillment pipeline & CSV batch runner."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

from playwright.sync_api import sync_playwright

from shipper.adapters.platforms.tiktok_us import (
    WorkflowStopError,
    arrange_shipment_and_download_label,
    fetch_order_detail,
    prefetch_order_detail,
    presearch_order_in_list,
    validate_sku_consistency,
)
from shipper.adapters.warehouses.registry import create_warehouse_adapter
from shipper.config import STATE_DIR, WarehouseProfile
from shipper.drivers.cdp import connect_browser, get_tiktok_detail_page, get_tiktok_list_page


def state_file_for(order_no: str, warehouse_type: str) -> Path:
    return STATE_DIR / f"{order_no}_{warehouse_type}.json"


def print_confirmation_checklist(state: dict[str, Any]) -> None:
    o = state["order"]
    q = state["quote"]
    l = state["label"]
    f = state["outbound_form"]
    t = state["timings_ms"]
    wh_type = f["warehouse_type"]
    total_sec = round(sum(t.values()) / 1000.0, 2)

    print("\n" + "=" * 74)
    print(f"【D1 提交前人工确认清单 · {wh_type.upper()}】（页面已填完，停在「提交」前）")
    print("=" * 74)
    print(f"1. 订单号 / 收件人      : {o['order_no']} | {o['recipient']}")
    print(f"2. 目标仓库 / 承运产品  : {f['warehouse']} | {f.get('carrier_or_product', '-')}")
    print(f"3. 物流跟踪号 (条码直出): {l['tracking_no']} (方式: {l['method']}, 邮编校验: {l['zip5'] or 'N/A'} == {o['zip_code'][:5]})")
    print(f"4. SKU × 数量 / 品名    : {f['sku']} ({f['product_name']}) × {f['outbound_qty']}")
    print(f"   当前可用库存         : {f['available_stock_before']} -> 提交后预计剩余 {f['available_stock_before'] - f['outbound_qty']}")
    print(f"5. TikTok 侧面单费用    : {q['estimated_fee']} ({q['recommended_service']}) | 仓库预估: {f.get('estimated_fee', '-')}")
    print(f"6. 已上传面单 / 截图    : {f['label_filename']} | {f['screenshot_path']}")
    print("-" * 74)
    print(f"⏱  本阶段总耗时: {total_sec}s | 明细(ms): {json.dumps(t, ensure_ascii=False)}")
    print(f"👉 确认无误后执行: python -m shipper.cli submit --warehouse {wh_type} --order {o['order_no']}")
    print("=" * 74 + "\n")


def prepare_order(
    profile: WarehouseProfile,
    order_no: str,
    sku: str,
    *,
    allow_carrier: Optional[str] = None,
    declare_mode: Optional[str] = None,
    declare_price: Optional[str] = None,
    split_house_number: bool = False,
    skip_size_check: bool = False,
    dry_run: bool = False,
    auto_submit: bool = False,
    auto_open: bool = False,
    ws_override: Optional[str] = None,
) -> tuple[dict[str, Any], int]:
    """Execute end-to-end fulfillment for a single order using any registered warehouse adapter."""
    adapter = create_warehouse_adapter(profile)
    timings: dict[str, float] = {}
    t_conn = time.perf_counter()

    with sync_playwright() as p:
        browser, ctx, _ = connect_browser(p, ws_override=ws_override, auto_open=auto_open)
        timings["cdp_connect_ms"] = round((time.perf_counter() - t_conn) * 1000, 1)
        try:
            # Phase 0: 3-tab parallel prewarm
            t_pre = time.perf_counter()
            wh_pg = adapter.prewarm(ctx)
            tt_list_pg = get_tiktok_list_page(ctx)
            tt_detail_pg = get_tiktok_detail_page(ctx, list_page=tt_list_pg)
            prefetch_order_detail(tt_detail_pg, order_no)
            presearch_order_in_list(tt_list_pg, order_no)
            timings["prewarm_ms"] = round((time.perf_counter() - t_pre) * 1000, 1)

            # Phase A1: Fetch order detail & SKU/size guardrail
            tt_detail_pg.bring_to_front()
            order, fetch_ms = fetch_order_detail(tt_detail_pg, order_no, already_navigated=True)
            timings["fetch_order_ms"] = fetch_ms
            validate_sku_consistency(order, sku, skip_size_check=skip_size_check)

            # Phase A2+A3+B: Buy/reuse label PDF + 100ms GS1-128 local barcode decode
            tt_list_pg.bring_to_front()
            quote, label, ship_timings = arrange_shipment_and_download_label(
                ctx=ctx,
                pg=tt_list_pg,
                order=order,
                allow_carrier=allow_carrier,
                dry_run_no_buy=dry_run,
            )
            timings.update(ship_timings)

            # Phase C: Fill warehouse outbound form (stops before Submit)
            wh_pg.bring_to_front()
            options = {
                "declare_mode": declare_mode or profile.extra.get("declare_mode", "oms_default"),
                "declare_price": declare_price,
                "split_house_number": split_house_number or bool(profile.extra.get("split_house_number", False)),
                "warehouse": profile.warehouse_code,
            }
            outbound_summary, wh_timings = adapter.fill_outbound_form(
                pg=wh_pg,
                order=order,
                quote=quote,
                label=label,
                target_sku=sku,
                options=options,
            )
            timings.update(wh_timings)

            state: dict[str, Any] = {
                "order_no": order_no,
                "sku": sku,
                "warehouse_type": profile.warehouse_type,
                "order": order.to_dict(),
                "quote": quote.to_dict(),
                "label": label.to_dict(),
                "outbound_form": outbound_summary.to_dict(),
                "timings_ms": timings,
                "status": "WAITING_HUMAN_CONFIRM",
            }
            sf = state_file_for(order_no, profile.warehouse_type)
            sf.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            print_confirmation_checklist(state)

            if auto_submit:
                verify, sub_timings = adapter.submit_and_verify(
                    pg=wh_pg,
                    order_no=order_no,
                    expected_tracking_no=label.tracking_no,
                    expected_sku=sku,
                )
                state["verify"] = verify.to_dict()
                state["submit_timings_ms"] = sub_timings
                state["status"] = "VERIFIED" if verify.verified else "NEEDS_MANUAL_CHECK"
                sf.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                _print_verify_result(order_no, verify, sub_timings)
                return state, (0 if verify.verified else 2)

            return state, 0
        finally:
            browser.close()


def submit_order(
    profile: WarehouseProfile,
    order_no: str,
    *,
    ws_override: Optional[str] = None,
) -> tuple[dict[str, Any], int]:
    """Submit a prepared outbound order and verify it in the warehouse order list."""
    sf = state_file_for(order_no, profile.warehouse_type)
    if not sf.exists():
        raise WorkflowStopError(f"Prepared state file not found ({sf}). Run `prepare` first.")
    state = json.loads(sf.read_text(encoding="utf-8"))
    adapter = create_warehouse_adapter(profile)

    with sync_playwright() as p:
        browser, ctx, _ = connect_browser(p, ws_override=ws_override)
        try:
            wh_pg = adapter.get_page_for_submit(ctx)
            verify, timings = adapter.submit_and_verify(
                pg=wh_pg,
                order_no=order_no,
                expected_tracking_no=state["label"]["tracking_no"],
                expected_sku=state["sku"],
            )
            state["verify"] = verify.to_dict()
            state["submit_timings_ms"] = timings
            state["status"] = "VERIFIED" if verify.verified else "NEEDS_MANUAL_CHECK"
            sf.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            _print_verify_result(order_no, verify, timings)
            return state, (0 if verify.verified else 2)
        finally:
            browser.close()


def _print_verify_result(order_no: str, verify: Any, timings: dict[str, float]) -> None:
    print("\n" + "=" * 74)
    print(f"【D3 发货与出库验收结果 · {verify.warehouse_type.upper()}】")
    print("=" * 74)
    print(f"TikTok 单号   : {order_no}")
    print(f"仓库出库单号  : {verify.outbound_no or '未自动读取'} | 状态: {verify.status}")
    print(f"物流跟踪号    : {verify.tracking_no}")
    print(f"验收结论      : {'✅ 通过' if verify.verified else '⚠️ 需人工复核'} ({verify.note})")
    print(f"验收截图      : {verify.screenshot_path}")
    print(f"⏱ 提交验收耗时: {round(sum(timings.values())/1000.0, 2)}s")
    print("=" * 74 + "\n")


def run_batch_from_csv(
    csv_path: str | Path,
    default_warehouse: str = "xlwms",
    profile_override: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Run serial batch fulfillment from a CSV file (columns: order_no, sku, [warehouse])."""
    rows: list[tuple[str, str, str]] = []
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            order_no = (row.get("order_no") or "").strip()
            sku = (row.get("sku") or "").strip()
            wh = (row.get("warehouse") or default_warehouse).strip().lower()
            if order_no and sku:
                rows.append((order_no, sku, wh))

    results: list[dict[str, Any]] = []
    print(f"=== 开始串行批量发货: 共 {len(rows)} 笔订单 ===")
    for idx, (order_no, sku, wh) in enumerate(rows, 1):
        print(f"\n>>> [{idx}/{len(rows)}] 订单={order_no} | SKU={sku} | 仓库={wh}")
        cmd = [
            sys.executable,
            "-m",
            "shipper.cli",
            "prepare",
            "--warehouse",
            wh,
            "--order",
            order_no,
            "--sku",
            sku,
            "--auto-submit",
        ]
        if profile_override:
            cmd.extend(["--profile", profile_override])
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        elapsed = round(time.perf_counter() - t0, 1)
        print(proc.stdout or "")

        sf = state_file_for(order_no, wh)
        st = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}
        if proc.returncode == 0:
            results.append(
                {
                    "order_no": order_no,
                    "sku": sku,
                    "warehouse": wh,
                    "status": "SUCCESS",
                    "outbound_no": st.get("verify", {}).get("outbound_no", ""),
                    "tracking_no": st.get("label", {}).get("tracking_no", ""),
                    "elapsed_s": elapsed,
                }
            )
        else:
            lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            results.append(
                {
                    "order_no": order_no,
                    "sku": sku,
                    "warehouse": wh,
                    "status": "SKIPPED",
                    "reason": " | ".join(lines[-2:]) if lines else "Unknown error",
                    "elapsed_s": elapsed,
                }
            )
        (STATE_DIR / "batch_result_latest.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        time.sleep(1.0)
    return results
