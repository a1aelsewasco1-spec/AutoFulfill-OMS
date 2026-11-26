"""领星 OMS 极速新建一件代发出库单 + 提交 + 自动验收模块。

提速关键：
1. 表单页已在 TikTok 跑单期间后台预加载，切过来 0~0.5 秒即可开始填表；
2. 条件等待下拉选择（100~300ms/个，替代原来的 2500ms 死等 × 7 个 = 17.5s）；
3. 所有纯文本字段通过单次 JS evaluate 批量填入 + 原生事件触发（<50ms）；
4. 严格红线：fill_oms_form 停在提交前，不点「确定/提交」；人工确认后由 submit_and_verify 执行提交与验收。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from playwright.sync_api import Page

from shipper.config import (
    DEFAULT_DECLARE_PRICE_MODE,
    DEFAULT_SPLIT_HOUSE_NUMBER,
    OMS_COUNTRY,
    OMS_CREATE_URL,
    OMS_LIST_URL,
    OMS_LOGISTICS_CHANNEL,
    OMS_PLATFORM,
    OMS_SHOP,
    OMS_WAREHOUSE,
    STATE_DIR,
)
from shipper.label_parser import LabelInfo
from shipper.adapters.platforms.tiktok_us import OrderDetail, ShipmentQuote, WorkflowStopError


@dataclass
class OmsFormSummary:
    warehouse: str
    logistics_channel: str
    carrier: str
    tracking_no: str
    platform: str
    shop: str
    platform_order_no: str
    label_filename: str
    sku: str
    product_name: str
    available_stock_before: int
    outbound_qty: int
    declare_price: str
    declare_price_source: str
    screenshot_path: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OmsVerifyResult:
    outbound_no: str
    status: str
    platform_order_no: str
    tracking_no: str
    sku_text: str
    verified: bool
    note: str
    screenshot_path: str

    def to_dict(self) -> dict:
        return asdict(self)


def _wait_oms_form_ready(pg: Page, timeout_ms: int = 25000) -> None:
    for attempt in range(2):
        if attempt > 0 or not pg.url.startswith(OMS_CREATE_URL):
            pg.goto(OMS_CREATE_URL, wait_until="domcontentloaded", timeout=60000)
        if "login" in (pg.url or "").lower():
            raise WorkflowStopError(f"领星 OMS 未登录 ({pg.url})，请先人工登录后再继续。")
        # 清除上次异常残留的弹窗遮罩（如有）
        pg.evaluate(
            """() => {
                const closes = [...document.querySelectorAll('.el-dialog__headerbtn, .el-message-box__headerbtn')]
                    .filter(b => b.offsetParent !== null);
                closes.forEach(b => b.click());
            }"""
        )
        try:
            pg.wait_for_function(
                """() => {
                    const labels = [...document.querySelectorAll('label.el-form-item__label')]
                        .map(el => (el.innerText || '').replace(/^[*\\s]+/, '').trim());
                    const loading = document.querySelector('.el-loading-mask');
                    const isLoading = loading && loading.offsetParent !== null;
                    return !isLoading && labels.includes('仓库') && labels.includes('物流渠道');
                }""",
                timeout=timeout_ms,
                polling=100,
            )
            return
        except Exception:
            if attempt == 1:
                raise


def _pick_el_select(
    pg: Page,
    label_text: str,
    option_text: str,
    type_filter: Optional[str] = None,
    timeout_ms: int = 8000,
) -> str:
    """极速 Element UI 下拉选择器：现算 label 索引 + 已选自动跳过 + 异步字典重试 + 条件轮询。"""
    # 0. 先检查当前值是否已匹配（忽略空格与括号差异，如 "YOUR_WAREHOUSE_CODE" == "YOUR_WAREHOUSE_CODE"、"New York(NY)" == "New York (NY)"）
    current_match = pg.evaluate(
        """([lab, target]) => {
            const norm = (s) => (s || '').replace(/[\\s()（）]+/g, '').toLowerCase();
            const items = [...document.querySelectorAll('div.el-form-item')];
            const item = items.find(f => {
                const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                    .replace(/^[*\\s]+/, '').trim();
                return l === lab;
            });
            if (!item) return '';
            const cur = (item.querySelector('input')?.value || '').trim();
            if (cur && norm(cur) === norm(target)) return cur;
            return '';
        }""",
        [label_text, option_text],
    )
    if current_match:
        return current_match

    def _open_dropdown() -> str:
        return pg.evaluate(
            """([lab, filterTxt]) => {
                const items = [...document.querySelectorAll('div.el-form-item')];
                const item = items.find(f => {
                    const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                        .replace(/^[*\\s]+/, '').trim();
                    return l === lab;
                });
                if (!item) return 'label_not_found';
                const inp = item.querySelector('input');
                if (!inp) return 'input_not_found';
                inp.scrollIntoView({ block: 'center' });
                inp.click();
                if (filterTxt && !inp.readOnly) {
                    inp.focus();
                    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, filterTxt);
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
                return 'opened';
            }""",
            [label_text, type_filter or ""],
        )

    opened = _open_dropdown()
    if opened != "opened":
        raise WorkflowStopError(f"OMS 表单未找到下拉项 `{label_text}` ({opened})")

    # 2. 轮询可见 .el-select-dropdown，支持长列表滚动项及异步字典加载（绝不把已打开的下拉点关）
    deadline = time.perf_counter() + max(timeout_ms, 12000) / 1000.0
    reopened_count = 0
    last_open_ts = time.perf_counter()
    while time.perf_counter() < deadline:
        res = pg.evaluate(
            """(target) => {
                const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                const normNoSpace = (s) => (s || '').replace(/[\\s()（）]+/g, '').toLowerCase();
                const tExact = norm(target);
                const tLoose = normNoSpace(target);
                const dds = [...document.querySelectorAll('.el-select-dropdown')]
                    .filter(d => d.offsetParent !== null);
                if (!dds.length) return '__NO_DD__';
                for (const pass of [1, 2, 3]) {
                    for (const dd of dds) {
                        const lis = [...dd.querySelectorAll('li.el-select-dropdown__item, li')]
                            .filter(li => !li.classList.contains('is-disabled'));
                        for (const li of lis) {
                            const txt = norm(li.innerText || li.textContent);
                            if (!txt) continue;
                            if (pass === 1 && txt === tExact) { li.scrollIntoView({block:'nearest'}); li.click(); return txt; }
                            if (pass === 2 && normNoSpace(txt) === tLoose) { li.scrollIntoView({block:'nearest'}); li.click(); return txt; }
                            if (pass === 3 && normNoSpace(txt).includes(tLoose)) { li.scrollIntoView({block:'nearest'}); li.click(); return txt; }
                        }
                    }
                }
                return '';
            }""",
            option_text,
        )
        if res and res != "__NO_DD__":
            return res
        # 只有在下拉压根没展开（__NO_DD__）时才重新点开，绝不把已打开等待异步数据的下拉点关！
        if res == "__NO_DD__" and reopened_count < 3 and (time.perf_counter() - last_open_ts) > 0.8:
            reopened_count += 1
            last_open_ts = time.perf_counter()
            _open_dropdown()
        time.sleep(0.1)

    raise WorkflowStopError(f"OMS 下拉 `{label_text}` 未找到选项 `{option_text}`（超时 {timeout_ms}ms）")


def _batch_set_form_inputs(pg: Page, fields: dict[str, str]) -> dict[str, str]:
    """单次 JS evaluate 批量填入所有普通文本框并回读校验（<50ms）。"""
    return pg.evaluate(
        """(fieldMap) => {
            const result = {};
            const items = [...document.querySelectorAll('div.el-form-item')];
            const findItem = (lab) => items.find(f => {
                const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                    .replace(/^[*\\s]+/, '').trim();
                return l === lab;
            });
            for (const [lab, val] of Object.entries(fieldMap)) {
                if (val === undefined || val === null || val === '') continue;
                const item = findItem(lab);
                if (!item) { result[lab] = '__NOT_FOUND__'; continue; }
                const el = item.querySelector('input:not([type=file]), textarea');
                if (!el) { result[lab] = '__NO_INPUT__'; continue; }
                const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, String(val));
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
                result[lab] = el.value;
            }
            return result;
        }""",
        fields,
    )


def _split_street_address(street: str, split_house_number: bool) -> tuple[str, str]:
    """根据策略返回 (house_no, address_1)。"""
    s = (street or "").strip()
    if not split_house_number:
        return "", s
    m = re.match(r"^(\d+[A-Za-z\-]*)\s+(.+)$", s)
    if m:
        return m.group(1), m.group(2)
    return "", s


def _select_oms_product(pg: Page, sku: str, required_qty: int) -> tuple[str, int]:
    """弹窗搜索 SKU → 校验可用库存 ≥ required_qty → 勾选 .vxe-cell--checkbox → 确定。"""
    # 1. 点击「选择产品」
    clicked = pg.evaluate(
        """() => {
            const btns = [...document.querySelectorAll('button')]
                .filter(b => b.offsetParent !== null && (b.innerText || '').trim() === '选择产品');
            if (!btns.length) return false;
            btns[0].scrollIntoView({ block: 'center' });
            btns[0].click();
            return true;
        }"""
    )
    if not clicked:
        raise WorkflowStopError("OMS 页面未找到「选择产品」按钮。")

    # 2. 等待弹窗初始化完毕（搜索框可见且初始商品列表至少渲染出 1 行，避免刚打开时 reset 清空搜索词）
    pg.wait_for_function(
        """() => {
            const dialogs = [...document.querySelectorAll('.el-dialog, div[role=dialog]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('选择产品'));
            if (!dialogs.length) return false;
            const d = dialogs[dialogs.length - 1];
            const loading = d.querySelector('.el-loading-mask');
            if (loading && loading.offsetParent !== null) return false;
            return !!d.querySelector('input[placeholder*="SKU"], input[placeholder*="产品"]')
                && d.querySelectorAll('tbody tr, .vxe-body--row').length > 0;
        }""",
        timeout=15000,
        polling=120,
    )

    # 3. 精准定位当前可见的「选择产品」弹窗内的搜索框，填入 SKU 并触发搜索（Enter + 点搜索图标）
    pg.evaluate(
        """(sku) => {
            const dialogs = [...document.querySelectorAll('.el-dialog, div[role=dialog]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('选择产品'));
            const d = dialogs[dialogs.length - 1];
            const inp = d.querySelector('input[placeholder*="SKU"], input[placeholder*="产品"]');
            inp.focus();
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, sku);
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            inp.dispatchEvent(new Event('change', { bubbles: true }));
            // 触发 Enter 键事件并点击搜索放大镜图标
            inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
            inp.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
            const icon = d.querySelector('.el-icon-search, .el-input__suffix i, .el-input-group__append button');
            if (icon) icon.click();
        }""",
        sku,
    )
    pg.keyboard.press("Enter")

    # 4~5. 原子化等待+勾选（防搜索接口回包触发 vxe-table DOM 重绘的瞬间竞态）
    time.sleep(0.35)
    pick_info: dict = {}
    deadline = time.perf_counter() + 15.0
    while time.perf_counter() < deadline:
        pick_info = pg.evaluate(
            """(sku) => {
                const dialogs = [...document.querySelectorAll('.el-dialog, div[role=dialog]')]
                    .filter(d => d.offsetParent !== null && (d.innerText || '').includes('选择产品'));
                if (!dialogs.length) return { ok: false, retry: true, reason: 'no_dialog' };
                const d = dialogs[dialogs.length - 1];
                const loading = d.querySelector('.el-loading-mask');
                if (loading && loading.offsetParent !== null) return { ok: false, retry: true, reason: 'loading' };
                const rows = [...d.querySelectorAll('tbody tr, .vxe-body--row')];
                const targetRow = rows.find(r => {
                    const cells = [...r.querySelectorAll('td')].map(td => (td.innerText || '').trim());
                    return cells.some(c => c.toUpperCase() === sku.toUpperCase());
                });
                if (!targetRow) return { ok: false, retry: true, reason: 'sku_row_not_found' };
                const cells = [...targetRow.querySelectorAll('td')].map(td => (td.innerText || '').trim());
                const skuIdx = cells.findIndex(c => c.toUpperCase() === sku.toUpperCase());
                const prodName = cells[skuIdx + 1] || '';
                const stockRaw = cells[skuIdx + 2] || cells[cells.length - 1] || '0';
                const stockNum = parseInt(stockRaw.replace(/[^\\d-]/g, ''), 10);

                const cb = targetRow.querySelector('td.col--checkbox span.vxe-cell--checkbox, .vxe-cell--checkbox, input[type=checkbox]');
                if (!cb) return { ok: false, retry: false, reason: 'checkbox_not_found', cells };
                cb.click();
                return { ok: true, prodName, stock: isNaN(stockNum) ? -1 : stockNum, cells };
            }""",
            sku,
        )
        if pick_info.get("ok") or not pick_info.get("retry"):
            break
        time.sleep(0.15)

    if not pick_info.get("ok"):
        raise WorkflowStopError(f"在 OMS 选择产品弹窗中勾选 SKU `{sku}` 失败: {pick_info}")

    stock = int(pick_info["stock"])
    if stock >= 0 and stock < required_qty:
        raise WorkflowStopError(
            f"【红线拦截：库存不足】美西仓 SKU `{sku}` 可用库存为 `{stock}`，小于订单出库数量 `{required_qty}`！"
        )

    # 等待弹窗底部出现「已选 1 个产品」（兼容 &nbsp; \u00a0 空白）
    pg.wait_for_function(
        """() => {
            const dialogs = [...document.querySelectorAll('.el-dialog, div[role=dialog]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('选择产品'));
            if (!dialogs.length) return false;
            return /已选[\\s\\u00a0]*1[\\s\\u00a0]*个/.test(dialogs[dialogs.length - 1].innerText || '');
        }""",
        timeout=8000,
        polling=80,
    )

    # 点弹窗内的「确定」
    pg.evaluate(
        """() => {
            const dialogs = [...document.querySelectorAll('.el-dialog, div[role=dialog]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('选择产品'));
            const d = dialogs[dialogs.length - 1];
            const btn = [...d.querySelectorAll('button')]
                .find(b => b.offsetParent !== null && (b.innerText || '').trim() === '确定');
            if (btn) btn.click();
        }"""
    )

    # 等待主表出现该 SKU 行
    pg.wait_for_function(
        """(sku) => [...document.querySelectorAll('tr')].some(
            tr => (tr.innerText || '').toUpperCase().includes(sku.toUpperCase())
               && (tr.innerText || '').includes('移除')
        )""",
        arg=sku,
        timeout=8000,
        polling=100,
    )
    return pick_info.get("prodName", ""), stock


def fill_oms_outbound_form(
    pg: Page,
    order: OrderDetail,
    quote: ShipmentQuote,
    label: LabelInfo,
    target_sku: str,
    declare_price_mode: str = DEFAULT_DECLARE_PRICE_MODE,
    declare_price_override: Optional[str] = None,
    split_house_number: bool = DEFAULT_SPLIT_HOUSE_NUMBER,
) -> tuple[OmsFormSummary, dict[str, float]]:
    """极速填完 OMS 出库单并停在最终提交前（红线：绝不点提交）。"""
    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    pg.bring_to_front()
    _wait_oms_form_ready(pg)
    timings["oms_ready_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    # C1 基础信息下拉（动态联动：仓库 -> 物流渠道 -> 等待承运商出现 -> 承运商 -> 平台 -> 店铺）
    t1 = time.perf_counter()
    _pick_el_select(pg, "仓库", OMS_WAREHOUSE)
    _pick_el_select(pg, "物流渠道", OMS_LOGISTICS_CHANNEL)

    # 等待动态字段「物流承运商」和「物流跟踪号」插入
    pg.wait_for_function(
        """() => {
            const labels = [...document.querySelectorAll('label.el-form-item__label')]
                .map(el => (el.innerText || '').replace(/^[*\\s]+/, '').trim());
            return labels.includes('物流承运商') && labels.includes('物流跟踪号');
        }""",
        timeout=8000,
        polling=80,
    )

    _pick_el_select(pg, "物流承运商", quote.oms_carrier)
    _pick_el_select(pg, "销售平台", OMS_PLATFORM)
    _pick_el_select(pg, "店铺", OMS_SHOP)
    timings["oms_c1_selects_ms"] = round((time.perf_counter() - t1) * 1000, 1)

    # C2 上传面单 PDF（第 0 个 input[type=file]，若该文件已上传则跳过）
    t2 = time.perf_counter()
    pdf_file = Path(label.pdf_path)
    already_uploaded = pg.evaluate(
        """(fname) => (document.body?.innerText || '').includes(fname)""",
        pdf_file.name,
    )
    if not already_uploaded:
        pg.locator("input[type=file]").nth(0).set_input_files(str(pdf_file))
        pg.wait_for_function(
            """(fname) => (document.body?.innerText || '').includes(fname)""",
            arg=pdf_file.name,
            timeout=12000,
            polling=100,
        )
    timings["oms_upload_label_ms"] = round((time.perf_counter() - t2) * 1000, 1)

    # C3 收件信息下拉：国家/地区 -> 省/州（先选国家才会出州列表）
    t3 = time.perf_counter()
    _pick_el_select(pg, "国家/地区", OMS_COUNTRY, type_filter="United States")
    # 稍等州列表异步加载
    _pick_el_select(pg, "省/州", order.state_oms, type_filter=order.state_raw)
    timings["oms_c3_selects_ms"] = round((time.perf_counter() - t3) * 1000, 1)

    # 一次性批量填入全部普通文本框（<50ms）
    t4 = time.perf_counter()
    house_no, addr1 = _split_street_address(order.street_line1, split_house_number)
    text_fields = {
        "物流跟踪号": label.tracking_no,
        "平台单号": order.order_no,
        "收件人": order.recipient,
        "电话": order.phone,
        "城市名称": order.city,
        "邮编": order.zip_code,
        "地址-1": addr1,
    }
    if house_no:
        text_fields["门牌号"] = house_no
    if order.street_line2:
        text_fields["地址-2"] = order.street_line2

    set_results = _batch_set_form_inputs(pg, text_fields)
    # 校验必填文本框全部写入成功
    for k in ("物流跟踪号", "平台单号", "收件人", "电话", "城市名称", "邮编", "地址-1"):
        if set_results.get(k) in ("__NOT_FOUND__", "__NO_INPUT__", None, ""):
            raise WorkflowStopError(f"OMS 必填字段 `{k}` 写入失败: {set_results}")
    timings["oms_batch_inputs_ms"] = round((time.perf_counter() - t4) * 1000, 1)

    # C4 选产品 + 校验库存
    t5 = time.perf_counter()
    prod_name, stock_before = _select_oms_product(pg, target_sku, required_qty=order.quantity)
    timings["oms_select_product_ms"] = round((time.perf_counter() - t5) * 1000, 1)

    # C5 申报价 & 出库数量
    t6 = time.perf_counter()
    desired_declare: Optional[str] = None
    declare_source = "oms_default"
    if declare_price_override:
        desired_declare = declare_price_override
        declare_source = "cli_override"
    elif declare_price_mode == "order_paid" and order.item_paid_price:
        desired_declare = order.item_paid_price
        declare_source = "order_paid"

    row_res = pg.evaluate(
        """([sku, desiredDeclare, qty]) => {
            const tr = [...document.querySelectorAll('tr')].find(
                t => (t.innerText || '').toUpperCase().includes(sku.toUpperCase())
                  && (t.innerText || '').includes('移除')
            );
            if (!tr) return { ok: false, reason: 'product_row_not_found' };
            const ins = [...tr.querySelectorAll('input')];
            if (ins.length < 2) return { ok: false, reason: 'inputs_less_than_2', count: ins.length };
            const setInp = (el, v) => {
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, String(v));
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
            };
            if (desiredDeclare !== null && desiredDeclare !== '') {
                setInp(ins[0], desiredDeclare);
            }
            setInp(ins[1], qty);
            return { ok: true, declareVal: ins[0].value, qtyVal: ins[1].value };
        }""",
        [target_sku, desired_declare, str(order.quantity)],
    )
    if not row_res.get("ok"):
        raise WorkflowStopError(f"填写 OMS 产品明细数量/申报价失败: {row_res}")
    timings["oms_fill_qty_ms"] = round((time.perf_counter() - t6) * 1000, 1)

    # 截图留证（供人一眼复核，页面停留在提交前）
    shot_path = STATE_DIR / f"{order.order_no}_oms_ready.png"
    pg.screenshot(path=str(shot_path), full_page=True)

    summary = OmsFormSummary(
        warehouse=OMS_WAREHOUSE,
        logistics_channel=OMS_LOGISTICS_CHANNEL,
        carrier=quote.oms_carrier,
        tracking_no=label.tracking_no,
        platform=OMS_PLATFORM,
        shop=OMS_SHOP,
        platform_order_no=order.order_no,
        label_filename=pdf_file.name,
        sku=target_sku,
        product_name=prod_name,
        available_stock_before=stock_before,
        outbound_qty=order.quantity,
        declare_price=str(row_res.get("declareVal", "")),
        declare_price_source=declare_source,
        screenshot_path=str(shot_path),
    )
    return summary, timings


def submit_and_verify_oms(
    pg: Page,
    order_no: str,
    expected_tracking_no: str,
    expected_sku: str,
) -> tuple[OmsVerifyResult, dict[str, float]]:
    """人工确认后执行最终提交，并在列表页自动验收结果。"""
    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    pg.bring_to_front()

    if not pg.url.startswith(OMS_CREATE_URL):
        raise WorkflowStopError(
            f"当前 OMS 页面不在建单页（{pg.url}），为防重复提交或误操作已停止，请检查浏览器状态。"
        )

    # 点击底部操作栏主提交按钮（兼容录屏中的「确定」以及手册中的「提交」/「创建出库单」）
    clicked_text = pg.evaluate(
        """() => {
            const allowTexts = ['确定', '提交', '创建出库单'];
            const btns = [...document.querySelectorAll('button')].filter(b => {
                if (b.offsetParent === null) return false;
                // 排除弹窗里的按钮
                if (b.closest('.el-dialog, .el-message-box')) return false;
                const txt = (b.innerText || '').trim();
                return allowTexts.includes(txt);
            });
            // 优先带 el-button--primary 样式的蓝色主按钮
            const primary = btns.find(b => b.className.includes('el-button--primary')) || btns[btns.length - 1];
            if (!primary) return '';
            primary.scrollIntoView({ block: 'center' });
            primary.click();
            return (primary.innerText || '').trim();
        }"""
    )
    if not clicked_text:
        raise WorkflowStopError("未在 OMS 建单页底部找到「确定/提交」主按钮。")

    # 若弹出 .el-message-box 二次确认框（注意 position:fixed 的 offsetParent 恒为 null，必须用 getComputedStyle！），自动点确定
    time.sleep(0.5)
    pg.evaluate(
        """() => {
            const box = document.querySelector('.el-message-box__wrapper');
            if (box && getComputedStyle(box).display !== 'none') {
                const ok = [...box.querySelectorAll('button')]
                    .find(b => ['确定', '确认', '提交'].includes((b.innerText || '').trim()));
                if (ok) ok.click();
            }
        }"""
    )

    # 等待跳转回 /warehouse/packet 列表页（同时检测前端校验报错 toast）
    deadline = time.perf_counter() + 25.0
    while time.perf_counter() < deadline:
        if pg.url.rstrip("/").endswith("/warehouse/packet") or "/warehouse/packet?" in pg.url:
            break
        err_toast = pg.evaluate(
            """() => {
                const errs = [...document.querySelectorAll('.el-message--error, .el-form-item__error')]
                    .filter(e => e.offsetParent !== null)
                    .map(e => (e.innerText || '').trim())
                    .filter(Boolean);
                return errs.join(' | ');
            }"""
        )
        if err_toast:
            raise WorkflowStopError(f"OMS 提交时前端校验报错: {err_toast}")
        time.sleep(0.15)
    else:
        raise WorkflowStopError(f"OMS 提交后 25s 未跳转出库单列表页，当前 URL: {pg.url}")

    timings["oms_submit_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    # 自动验收：确保切到「全部」Tab 并重置筛选项（防止残留旧单筛选或停留在草稿空视图）
    t1 = time.perf_counter()
    pg.evaluate(
        """() => {
            const tabs = [...document.querySelectorAll('.el-tabs__item, div[role="tab"], span, div')]
                .filter(el => el.offsetParent !== null && (el.innerText || '').trim() === '全部');
            const topTab = tabs.find(el => {
                const r = el.getBoundingClientRect();
                return r.top > 40 && r.top < 160 && r.left > 150;
            });
            if (topTab) topTab.click();

            const resetBtn = [...document.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '重置');
            if (resetBtn) resetBtn.click();
        }"""
    )

    pg.wait_for_function(
        """([orderNo, trk]) => {
            const bodyTxt = document.body?.innerText || '';
            return bodyTxt.includes('OBS') && (bodyTxt.includes(orderNo) || (trk && bodyTxt.includes(trk)));
        }""",
        arg=[order_no, expected_tracking_no],
        timeout=20000,
        polling=200,
    )

    # 等待该单完成「前置计费处理中」（刚提交前几秒可能短暂显示「草稿 + 时钟图标」，约 5~10s 自动变为「仓库处理中」）
    row_data = None
    poll_end = time.perf_counter() + 18.0
    refreshed_once = False
    while time.perf_counter() < poll_end:
        row_data = pg.evaluate(
            """([orderNo, trk]) => {
                const mainBody = document.querySelector('.vxe-table--main-wrapper tbody') || document.querySelector('tbody');
                const leftBody = document.querySelector('.vxe-table--fixed-left-wrapper tbody');
                const rightBody = document.querySelector('.vxe-table--fixed-right-wrapper tbody');
                if (!mainBody) return null;
                const mainRows = [...mainBody.querySelectorAll('tr')];
                const leftRows = leftBody ? [...leftBody.querySelectorAll('tr')] : [];
                const rightRows = rightBody ? [...rightBody.querySelectorAll('tr')] : [];

                let idx = mainRows.findIndex(r => {
                    const t = r.innerText || '';
                    return t.includes(orderNo) || (trk && t.includes(trk));
                });
                if (idx < 0) idx = 0;
                if (!mainRows[idx]) return null;
                const merged = [
                    leftRows[idx]?.innerText || '',
                    mainRows[idx]?.innerText || '',
                    rightRows[idx]?.innerText || '',
                ].join(' ').replace(/\\s+/g, ' ').trim();
                return { fullText: merged };
            }""",
            [order_no, expected_tracking_no],
        )
        if row_data and "仓库处理中" in row_data["fullText"]:
            break
        # 若该单停在「草稿」且右侧操作列有可点击的「提交」按钮（未带时钟图标），自动补点一次行内「提交」+「确定」
        if row_data and "草稿" in row_data["fullText"] and "提交" in row_data["fullText"]:
            pg.evaluate(
                """() => {
                    const submitLink = [...document.querySelectorAll('tbody button, tbody span, tbody a')]
                        .find(el => el.offsetParent !== null && !el.disabled && (el.innerText || '').trim() === '提交');
                    if (submitLink) submitLink.click();
                }"""
            )
            time.sleep(0.6)
            pg.evaluate(
                """() => {
                    if ((document.body?.innerText || '').includes('确认提交')) {
                        const btns = [...document.querySelectorAll('button')]
                            .filter(b => b.getBoundingClientRect().width > 0 && ['确定', '确认'].includes((b.innerText || '').trim()));
                        if (btns.length) btns[btns.length - 1].click();
                    }
                }"""
            )
        if not refreshed_once and (poll_end - time.perf_counter()) < 10.0:
            refreshed_once = True
            # 点列表右上角刷新图标刷新最新状态
            pg.evaluate(
                """() => {
                    const icon = document.querySelector('.el-icon-refresh, [class*="refresh"]');
                    if (icon) icon.click();
                }"""
            )
        time.sleep(1.2)
    timings["oms_verify_ms"] = round((time.perf_counter() - t1) * 1000, 1)

    shot_path = STATE_DIR / f"{order_no}_oms_submitted.png"
    pg.screenshot(path=str(shot_path))

    if not row_data:
        return OmsVerifyResult(
            outbound_no="",
            status="未在列表首屏找到",
            platform_order_no=order_no,
            tracking_no=expected_tracking_no,
            sku_text="",
            verified=False,
            note="已跳转列表页，但未能自动匹配到对应行，请看截图核对。",
            screenshot_path=str(shot_path),
        ), timings

    full_txt = row_data["fullText"]
    m_obs = re.search(r"(OBS[A-Z0-9]+)", full_txt)
    outbound_no = m_obs.group(1) if m_obs else ""

    status = ""
    for st in ("仓库处理中", "前置计费处理中", "待审核", "待处理", "已出库", "草稿"):
        if st in full_txt:
            status = st
            break

    trk_ok = (not expected_tracking_no) or (expected_tracking_no in full_txt)
    sku_ok = expected_sku.upper() in full_txt.upper()
    verified = bool(outbound_no and trk_ok)

    notes = []
    if not trk_ok:
        notes.append("列表行未直接显示跟踪号(可能列被折叠)")
    if not sku_ok:
        notes.append("列表行未直接显示SKU(可能显示为多个或列被折叠)")

    return OmsVerifyResult(
        outbound_no=outbound_no,
        status=status or "已受理(请看列表)",
        platform_order_no=order_no,
        tracking_no=expected_tracking_no,
        sku_text=expected_sku if sku_ok else "",
        verified=verified,
        note="; ".join(notes) if notes else "出库单号与跟踪号核对一致",
        screenshot_path=str(shot_path),
    ), timings
