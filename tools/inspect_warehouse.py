"""CDP DOM & UI-framework probe for onboarding ANY manual overseas warehouse portal.

Usage:
    python tools/inspect_warehouse.py --url-keyword goodcang.com
    python tools/inspect_warehouse.py --url-keyword seller.winit.com.cn --out probe.json

Attaches to your currently logged-in browser (RoxyBrowser or Chrome CDP), scans the matching
WMS tab (including visible iframes), detects the frontend UI kit (Element UI / Ant Design /
Vue / React), and exports all form labels, inputs, file uploaders, and action buttons as JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shipper.drivers.cdp import connect_browser  # noqa: E402

PROBE_JS = r"""() => {
  const isVis = (el) => !!(el && el.offsetParent !== null);
  const framework = {
    element_ui: document.querySelectorAll('.el-form-item, .el-select').length,
    ant_design: document.querySelectorAll('.ant-form-item, .ant-select, .winitd-select').length,
    naive_ui: document.querySelectorAll('.n-form-item, .n-select').length,
    arco_design: document.querySelectorAll('.arco-form-item, .arco-select').length,
  };
  const detected = Object.entries(framework).sort((a, b) => b[1] - a[1])[0];

  const fields = [];
  const formItems = document.querySelectorAll('.el-form-item, .ant-form-item, .n-form-item, .arco-form-item, .form-group');
  formItems.forEach((item, idx) => {
    if (!isVis(item)) return;
    const labelEl = item.querySelector('label, .el-form-item__label, .ant-form-item-label');
    const label = (labelEl?.innerText || '').replace(/^[*:\s]+|[:\s]+$/g, '').trim();
    const inputs = [...item.querySelectorAll('input, textarea, select')].map(inp => ({
      tag: inp.tagName.toLowerCase(),
      type: inp.type || '',
      id: inp.id || '',
      name: inp.name || '',
      placeholder: inp.placeholder || '',
      readonly: !!inp.readOnly,
    }));
    if (label || inputs.length) {
      fields.push({ index: idx, label, inputs });
    }
  });

  const fileInputs = [...document.querySelectorAll('input[type=file]')].map(f => ({
    id: f.id || '',
    name: f.name || '',
    accept: f.accept || '',
    className: f.className || '',
  }));

  const buttons = [...document.querySelectorAll('button, a.btn, input[type=submit]')]
    .filter(isVis)
    .map(b => ({
      text: (b.innerText || b.value || '').trim().slice(0, 40),
      id: b.id || '',
      className: (b.className || '').toString().slice(0, 80),
    }))
    .filter(b => b.text);

  return {
    url: location.href,
    title: document.title,
    detected_ui_kit: detected && detected[1] > 0 ? detected[0] : 'generic',
    framework_counts: framework,
    field_count: fields.length,
    fields: fields.slice(0, 60),
    file_inputs: fileInputs,
    buttons: buttons.slice(0, 40),
  };
}"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe any open WMS portal page via CDP")
    parser.add_argument("--url-keyword", required=True, help="Substring of target WMS URL (e.g. goodcang, 4px, winit)")
    parser.add_argument("--out", default=None, help="Optional output JSON file path")
    parser.add_argument("--ws", default=None, help="Optional CDP WebSocket override")
    args = parser.parse_args()

    with sync_playwright() as p:
        browser, ctx, _ = connect_browser(p, ws_override=args.ws)
        try:
            target_pg = next((pg for pg in ctx.pages if args.url_keyword.lower() in (pg.url or "").lower()), None)
            if not target_pg:
                print(f"[ERROR] No open tab matches '{args.url_keyword}'. Open tabs:")
                for pg in ctx.pages:
                    print(f"  - {pg.url}")
                return 1

            report = {
                "page_url": target_pg.url,
                "frames": [],
            }
            for frame in [target_pg.main_frame] + [f for f in target_pg.frames if f != target_pg.main_frame]:
                try:
                    info = frame.evaluate(PROBE_JS)
                    if info.get("field_count", 0) > 0 or info.get("file_inputs") or frame == target_pg.main_frame:
                        report["frames"].append(info)
                except Exception:
                    pass

            text = json.dumps(report, ensure_ascii=False, indent=2)
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8")
                print(f"[OK] Saved WMS probe report to {args.out}")
            else:
                print(text)
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
