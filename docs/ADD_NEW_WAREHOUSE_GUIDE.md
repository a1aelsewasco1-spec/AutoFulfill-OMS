# 任意海外仓「手动变自动发货」5 步标准化指南（含 AI 协作 Prompt）

只要你的海外仓有网页后台（领星、万邑通、谷仓 Goodcang、乐歌 Lecangs、递四方 4PX、易仓 ECCANG 或任意自建 WMS），无需等待官方开放 API，按以下 **5 步** 即可在 1~2 小时内接入 `AutoFulfill-OMS`，复用全套 TikTok 查单、100ms 条码解码、防重买与批量调度引擎。

---

## Step 1：自动探测目标仓库的页面结构（1 分钟）

1. 在 RoxyBrowser（或带 `--remote-debugging-port=9222` 的 Chrome/Edge）中登录目标海外仓，打开**「新建出库单」**页面。
2. 运行内置 CDP 探针工具：
   ```bash
   python tools/inspect_warehouse.py --url-keyword <仓库域名关键字> --out probe.json
   ```
3. `probe.json` 会自动输出：
   - 前端框架类型（`element_ui` / `ant_design` / `naive_ui` / `arco_design` / `generic`）
   - 所有可见表单字段的 Label、Input 类型、Placeholder
   - 文件上传控件（`<input type="file">`）与按钮选择器
   - 若为多页签 iframe 后台（如万邑通），会自动扫描所有子 frame。

---

## Step 2：一键生成新仓脚手架（10 秒）

```bash
python tools/scaffold_warehouse.py --name goodcang --display-name "Goodcang US" --ui-kit element_ui
```

自动生成：
- `shipper/adapters/warehouses/goodcang.py`（继承 `BaseWarehouseAdapter`）
- `profiles/goodcang.example.yaml`（仓库配置模板）

---

## Step 3：实现 3 个核心方法（或交给 AI 助手自动完成）

只需实现 `BaseWarehouseAdapter` 的 3 个方法：
1. `prewarm(ctx)`：复用或打开建单页 Tab（若是 iframe 后台，定位当前可见 frame）。
2. `fill_outbound_form(pg, order, quote, label, target_sku, options)`：
   - 选仓 & 渠道
   - 选 SKU 并校验**良品可用库存 >= 订单件数**（不足直接 `raise WorkflowStopError`）
   - 填跟踪号（`label.tracking_no`）并注入本地面单 PDF（`label.pdf_path`）
   - 截图留档，**严格停在「提交」按钮之前**！
3. `submit_and_verify(pg, order_no, expected_tracking_no, expected_sku)`：
   - 点击提交并确认弹窗
   - 切到出库单列表页，**先点「全部」并「重置」历史筛选条件**，再按平台单号查询，抓取正式出库单号与状态并截图。

> 💡 **AI 协作快捷 Prompt**：直接把 `probe.json` + 1 次人工操作录屏/截图发给 Claude / Cursor / Antigravity，附上：
> *「请基于 `probe.json` 和 `shipper/adapters/warehouses/xlwms.py` / `winit.py` 的红线规范，补全 `shipper/adapters/warehouses/<name>.py` 的 `fill_outbound_form` 和 `submit_and_verify`，复用 `shipper/ui_kits/` 控件，严禁硬编码承运商或跳过库存校验。」*

---

## Step 4：安全验证（零扣费试跑 → 人工核对）

```bash
# 1. 零扣费干跑（只查单、读报价，不买面单）
python -m shipper.cli prepare --warehouse goodcang --order <单号> --sku <SKU> --dry-run

# 2. 真实准备（填完表停在提交前，核对 D1 清单与截图）
python -m shipper.cli prepare --warehouse goodcang --order <单号> --sku <SKU>

# 3. 人工确认无误后提交验收
python -m shipper.cli submit --warehouse goodcang --order <单号>
```

---

## Step 5：开启多仓批量无人值守

将待发订单写入 CSV（支持同一批次混跑不同仓库）：

```csv
order_no,sku,warehouse
577000000000000001,SKU-A-M,xlwms
577000000000000002,SKU-B-L,winit
577000000000000003,SKU-C-S,goodcang
```

一键串行执行（遇缺货/尺码不符自动跳过并生成汇总报告）：

```bash
python -m shipper.cli batch --input orders_today.csv
```
