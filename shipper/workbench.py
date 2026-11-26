"""Unified local Web Workbench for AutoFulfill-OMS (supports XLWMS, Winit, and custom adapters)."""

from __future__ import annotations

import http.server
import json
import socketserver
import subprocess
import sys
import webbrowser
from typing import Any

from shipper.adapters.warehouses.registry import list_warehouses

HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>AutoFulfill-OMS 海外仓全自动发货工作台</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; background: #f8fafc; color: #0f172a; margin: 0; padding: 24px; }
  .wrap { max-width: 960px; margin: 0 auto; }
  .card { background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
  h1 { margin: 0 0 6px; font-size: 22px; }
  .sub { color: #64748b; font-size: 13px; margin-bottom: 16px; }
  .row { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; }
  label { display: flex; flex-direction: column; font-size: 13px; font-weight: 600; flex: 1; min-width: 180px; }
  input, select { margin-top: 6px; padding: 9px 12px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 14px; }
  .actions { display: flex; gap: 10px; flex-wrap: wrap; }
  button { padding: 10px 16px; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; font-size: 14px; }
  .btn-primary { background: #2563eb; color: #fff; }
  .btn-warn { background: #d97706; color: #fff; }
  .btn-ok { background: #059669; color: #fff; }
  .btn-sec { background: #e2e8f0; color: #0f172a; }
  pre { background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 8px; overflow-x: auto; min-height: 220px; font-size: 13px; line-height: 1.5; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>AutoFulfill-OMS 海外仓全自动发货工作台</h1>
    <div class="sub">统一驾驶舱：支持 美西仓 (XLWMS) / 万邑通 (Winit) 及任意自定义海外仓插件 · 默认停在提交前人工核对</div>
    <div class="row">
      <label>目标海外仓 (Warehouse Adapter)
        <select id="warehouse"></select>
      </label>
      <label>平台订单号 (Order No)
        <input id="order" placeholder="例如 577000000000000001" />
      </label>
      <label>海外仓 SKU
        <input id="sku" placeholder="例如 SKU-EXAMPLE-M" />
      </label>
    </div>
    <div class="actions">
      <button class="btn-sec" onclick="runCmd('check')">1. 环境自检 (CDP)</button>
      <button class="btn-primary" onclick="runCmd('prepare')">2. 准备建单（停在提交前）</button>
      <button class="btn-ok" onclick="runCmd('submit')">3. 确认提交并验收</button>
      <button class="btn-warn" onclick="runCmd('auto')">⚡ 跳过确认直接提交</button>
    </div>
  </div>
  <div class="card">
    <div style="font-weight:600;margin-bottom:8px;">实时执行日志</div>
    <pre id="log">就绪。请先点击「环境自检」确认浏览器已连接。</pre>
  </div>
</div>
<script>
async function init() {
  const res = await fetch('/api/warehouses');
  const data = await res.json();
  const sel = document.getElementById('warehouse');
  data.warehouses.forEach(w => {
    const opt = document.createElement('option');
    opt.value = w;
    opt.textContent = w;
    sel.appendChild(opt);
  });
}
async function runCmd(action) {
  const log = document.getElementById('log');
  log.textContent = '执行中，请稍候...';
  const body = {
    action,
    warehouse: document.getElementById('warehouse').value,
    order: document.getElementById('order').value.trim(),
    sku: document.getElementById('sku').value.trim(),
  };
  const res = await fetch('/api/run', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await res.json();
  log.textContent = `[exit=${data.returncode}]\n` + (data.output || '');
}
init();
</script>
</body>
</html>
"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        if self.path == "/api/warehouses":
            self._send_json({"warehouses": list_warehouses()})
            return
        body = HTML_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/api/run":
            self._send_json({"error": "not found"}, status=404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        req = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        action = req.get("action")
        wh = req.get("warehouse", "xlwms")
        order = req.get("order", "")
        sku = req.get("sku", "")

        cmd = [sys.executable, "-m", "shipper.cli"]
        if action == "check":
            cmd.append("check")
        elif action == "prepare":
            cmd.extend(["prepare", "--warehouse", wh, "--order", order, "--sku", sku])
        elif action == "auto":
            cmd.extend(["prepare", "--warehouse", wh, "--order", order, "--sku", sku, "--auto-submit"])
        elif action == "submit":
            cmd.extend(["submit", "--warehouse", wh, "--order", order])
        else:
            self._send_json({"returncode": 1, "output": f"Unknown action: {action}"})
            return

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        self._send_json({"returncode": proc.returncode, "output": proc.stdout or ""})


def start_workbench(port: int = 18765, open_browser: bool = True) -> None:
    url = f"http://127.0.0.1:{port}"
    print(f"[AutoFulfill-OMS] Local Web Workbench running at {url} (Ctrl+C to stop)")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    with socketserver.TCPServer(("127.0.0.1", port), _Handler) as httpd:
        httpd.serve_forever()
