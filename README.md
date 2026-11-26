# 🚀 AutoFulfill-OMS

**跨境海外仓全自动一件代发引擎 | TikTok Shop → 万邑通 (Winit) / 美西仓 (XLWMS) 50 秒端到端闭环 · 任意手工仓一键升级全自动 · 支持私人订制**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Playwright CDP](https://img.shields.io/badge/Engine-Playwright%20CDP-2EAD33?logo=playwright&logoColor=white)](https://playwright.dev/)
[![Warehouses](https://img.shields.io/badge/Warehouses-Winit%20%7C%20XLWMS%20%7C%20Custom-orange)](#已内置海外仓与扩展能力)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## ✨ 为什么做 AutoFulfill-OMS？

跨境卖家在运营 **TikTok Shop 美区 / 多平台店铺** 时，大量第三方海外仓（**万邑通、美西领星仓、谷仓、乐歌、4PX、自建仓**）仍需要人工每天重复：

> 查单 → 核对尺码 SKU → 购买/下载面单 → 肉眼抄写 22 位运单号 → 切海外仓后台填表 → 查库存 → 上传面单 PDF → 提交 → 列表页核对出库单号……

人工一单耗时 **3~5 分钟**，极易抄错运单号、发错尺码、重复买面单扣费。

**AutoFulfill-OMS** 通过 **浏览器 CDP 接管（零二次登录） + 三页并发预热 + 100ms 本地 GS1-128 条码直解 + 强红线风控状态机**，把整套手工发货流程压缩到 **单单 ~50 秒无人值守闭环**：

- ⚡ **极速零 OCR 成本**：PyMuPDF + `pyzbar` 本地 **~100ms** 直接解码面单 PDF 中的 GS1-128 条码，同时提取 **22 位跟踪号 + 5 位收件邮编** 做交叉核验，零视觉大模型 Token 消耗。
- 🛡️ **五重金融级安全红线**：
  1. **尺码/SKU 尾码不一致**：买面单前直接拦截，**零运费损失**；
  2. **断点防重买**：已买过面单或「待揽收」订单自动复用本地/线上 PDF，**绝不二次扣费**；
  3. **库存与良品校验**：查无 SKU 或良品可用库存不足自动跳过（万邑通自动过滤不良品行），**绝不换码强发**；
  4. **承运商白名单 & 邮编核验**：未知承运服务或面单邮编与订单不符立刻暂停报人；
  5. **Human-in-the-Loop 双模式**：默认停在「提交」前输出 D1 核对清单 + 全页截图，确认后再提交；也可授权 `--auto-submit` 串行批量无人值守。
- 🧩 **插件化多仓架构**：任何新海外仓只需实现 3 个标准方法（配合内置 **CDP 页面探针 + 脚手架生成器**），1~2 小时即可把「手工仓」变成「全自动发货仓」。
- 🖥️ **CLI + 本地 Web 可视化工作台 + AI Agent 友好**：既适合运营人员打开浏览器点按钮发货，也支持 Claude / Cursor / Antigravity 等 AI 助手直接调用。

---

## 🏗️ 系统架构

```mermaid
flowchart LR
    U["运营人员 (Web 工作台) / AI Agent (CLI)"] --> DRV["浏览器 CDP 驱动层\nRoxyBrowser API | Chrome/Edge CDP"]
    DRV --> CORE["核心发货引擎 & 红线风控\n三页并发预热 -> 查单校验 -> 100ms条码直解 -> D1/D3验收"]
    CORE <--> PL["上游平台适配器\nTikTok Shop US (内置)\nShopify / Amazon / ERP (可扩展)"]
    CORE <--> WH["下游海外仓插件 (BaseWarehouseAdapter)\n1. 美西仓 XLWMS (内置)\n2. 万邑通 Winit (内置)\n3. 任意自定义海外仓 (脚手架一键扩展)"]
    WH --> UI["通用前端控件库\nElement UI | Ant Design | Iframe"]
```

---

## 📦 已内置海外仓与扩展能力

| 海外仓 / 系统 | 适配器标识 | 支持特性 | 状态 |
| :--- | :--- | :--- | :---: |
| **美西仓（领星 / 星链 OMS `oms.xlwms.com`）** | `xlwms` | Element UI 极速下拉、批量填表、PDF 面单上传、列表重置验收 `OBS` 单号 | ✅ 已内置 |
| **万邑通（Winit `seller.winit.com.cn`）** | `winit` | 多页签 iframe 精准定位、自提出库第三方面单、自动过滤不良品、预估运费校验、验收 `WO` 单号 | ✅ 已内置 |
| **谷仓 / 乐歌 / 4PX / 易仓 / 任意自建 WMS** | `custom` | 通过 `inspect_warehouse.py` + `scaffold_warehouse.py` 快速接入 | 🔧 开放扩展 / 支持定制 |

---

## 🚀 5 分钟快速开始

### 1. 安装依赖

```bash
git clone https://github.com/a1aelsewasco1-spec/AutoFulfill-OMS.git
cd AutoFulfill-OMS
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

> Windows 用户若提示缺少 `zbar` 动态库，请确认已安装 `pyzbar` 对应 VC++ 运行库（一般随 `pip install pyzbar` 自带）。

### 2. 配置环境变量与仓库 Profile（零硬编码敏感信息）

```bash
# 1) 复制环境变量模板，填入 RoxyBrowser API Token 或 Chrome CDP 端口
cp .env.example .env

# 2) 复制对应仓库配置模板，填入你自己的仓库代码与店铺名
cp profiles/xlwms_us_west.example.yaml profiles/xlwms_us_west.local.yaml
cp profiles/winit_us.example.yaml profiles/winit_us.local.yaml
```

> `.env` 和 `profiles/*.local.yaml` 已全部加入 `.gitignore`，绝不会被误提交。

### 3. 环境自检（确认浏览器 CDP 已接管）

```bash
python -m shipper.cli check
```

### 4. 开始发货（单单确认 / 免确认直发 / CSV 批量 / Web 看板）

```bash
# 【模式 A】单笔安全模式（填完表停在提交前，输出 D1 核对清单与截图）
python -m shipper.cli prepare --warehouse xlwms --order 577000000000000001 --sku SKU-EXAMPLE-M
python -m shipper.cli submit  --warehouse xlwms --order 577000000000000001

# 【模式 B】万邑通单笔全自动直发
python -m shipper.cli prepare --warehouse winit --order 577000000000000002 --sku SKU-EXAMPLE-L --auto-submit

# 【模式 C】多仓库混跑批量发货（按 CSV 逐单串行，缺货/错码自动跳过并汇总）
python -m shipper.cli batch --input profiles/orders.example.csv

# 【模式 D】启动本地可视化 Web 发货工作台
python -m shipper.cli workbench
```

---

## 🛠️ 任意仓库「手动变自动」工具链

想要接入新的海外仓（如谷仓、乐歌、4PX 或任意小众/自建 WMS）？无需从头写起，详见 [任意仓库 5 步接入指南](docs/ADD_NEW_WAREHOUSE_GUIDE.md)：

```bash
# 1. 在浏览器打开目标仓库「新建出库单」页，自动探测前端框架与表单字段
python tools/inspect_warehouse.py --url-keyword your-wms-domain.com --out probe.json

# 2. 一键生成新仓库适配器骨架 + YAML 配置模板
python tools/scaffold_warehouse.py --name goodcang --display-name "Goodcang US" --ui-kit element_ui

# 3. 零扣费干跑验证（只查单读报价，不买面单）
python -m shipper.cli prepare --warehouse goodcang --order <单号> --sku <SKU> --dry-run
```

---

## 💼 私人订制 & 商业自动化服务（Custom Automation）

如果你是跨境卖家、海外仓服务商或 ERP 运营团队，希望把现有的**任意手工发货 / 导表 / 调拨 / 改价 / 同步库存流程**升级为全自动工作流，**本项目提供一对一私人订制与私有化部署支持**：

- ✅ **任意第三方海外仓 / 自建 WMS 适配**：谷仓、乐歌、4PX、易仓、飞鸟、极兔、自建网页后台等，支持 **网页 CDP 自动化** 或 **官方 OpenAPI 直连**；
- ✅ **多平台店铺打通**：TikTok Shop（美区/英区/东南亚）、Shopify、Amazon、Temu、SHEIN、聚水潭 / 领星 ERP；
- ✅ **企业级定制需求**：多店轮询、缺货自动转仓（例如美西仓缺货自动切万邑通）、飞书/企微/钉钉实时播报、独立桌面可视化工作台打包；
- ✅ **交付标准**：源码交付 / 私有部署 / 零敏感数据外传 / 跑通真实订单闭环验收。

> 📩 **定制咨询联系方式**（欢迎注明：目标平台 + 目标海外仓名称 + 日均单量）：
> - **微信 / WeChat**：`15957695948`
> - **邮箱 / Email**：`a1aelsewasco1@gmail.com`
> - **GitHub Issues**：直接在本仓库提交 [Customization Request](../../issues/new)

---

## 🔒 安全与合规声明

- 本项目仅操作用户本地已授权登录的浏览器会话，**不收集、不上传任何账号密码、Cookie、客户隐私或订单数据**。
- 仓库内置 `python tools/check_secrets.py` 敏感信息防呆扫描，所有真实订单、截图、面单 PDF 均保存在本地被忽略的 `state/` 目录中。
- 请遵守各电商平台与海外仓服务商的使用条款，合理控制执行频率（本项目默认严格单笔串行执行，禁止高并发刷接口）。

---

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。欢迎 Star ⭐、Fork 或提交 PR 贡献更多海外仓适配器！
