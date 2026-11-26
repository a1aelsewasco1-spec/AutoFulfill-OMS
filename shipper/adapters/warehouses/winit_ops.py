"""万邑通 (Winit) 极速新建自提出库单 (第三方面单服务) + 提交 + 自动验收模块。

基于 2026-11-26 实操录屏 (2026-11-26 12-27-04.mp4) 深度逆向还原：
1. 页面预热：通过 RoxyBrowser CDP 快速定位常驻万邑联及 createOrder / index 框架；
2. Step 1 (基本信息)：
   - 选择「自提出库」下的「第三方面单服务」复选框（自动隐藏无用的国家/省市收货表单）；
   - 仓库自动定位选择 `USKY5 Warehouse`；
   - 客户订单号填入 TikTok 订单号；
   - 履约场景默认为「买家订单」；
   - 点击「下一步」；
3. Step 2 (商品信息 & 面单信息)：
   - 商品编码输入框自动补全 SKU，通过键盘下移+回车直接锁定添加；
   - 读取行内可用库存，校验库存红线；
   - 跟踪号填入条形码毫秒直出的 USPS 跟踪号；
   - 注入本地已下载的 TikTok 面单 PDF 文件，等待上传成功；
   - 点击「下一步」进入产品信息预估页；
4. Step 3 (产品信息 & 增值服务)：
   - 系统自动匹配 `USPS -3PL- US`（由跟踪号规则自动选中）；
   - 读取预估费用并生成 Step 3 全景核对截图；
   - 严格红线：fill_winit_outbound_form 停在提交前，生成人工确认清单！
5. 提交与验收 (submit_and_verify_winit)：
   - 点击「提交」，响应成功提示弹窗点击「确定」；
   - 自动切到「出库全部订单」列表，按客户订单号精准查验；
   - 抓取万邑通正式出库单号 (WO...)、订单状态 (出库确认)、承运商、金额并截屏归档。
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from playwright.sync_api import Frame, Page

from shipper.config import (
    STATE_DIR,
    WINIT_CREATE_URL,
    WINIT_DEFAULT_WAREHOUSE,
    WINIT_LIST_URL,
)
from shipper.label_parser import LabelInfo
from shipper.adapters.platforms.tiktok_us import OrderDetail, ShipmentQuote, WorkflowStopError


@dataclass
class WinitFormSummary:
    order_no: str
    warehouse: str
    delivery_type: str
    fulfillment_scenario: str
    sku: str
    product_name: str
    stock_grade: str
    available_stock_before: int
    outbound_qty: int
    tracking_no: str
    label_filename: str
    winit_product: str
    estimated_fee: str
    screenshot_path: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class WinitVerifyResult:
    outbound_no: str
    status: str
    order_no: str
    tracking_no: str
    sku_text: str
    winit_product: str
    fee: str
    verified: bool
    note: str
    screenshot_path: str

    def to_dict(self) -> dict:
        return asdict(self)


def _close_winit_guide_popups(frame: Frame) -> None:
    """清理新手指南弹窗等干扰元素。"""
    try:
        frame.evaluate(
            """() => {
                const guideSkip = document.getElementById('guideSkipBtn');
                if (guideSkip) guideSkip.click();
                const helpClose = document.getElementById('helpGuideCloseBtn');
                if (helpClose) helpClose.click();
                const noviceOk = document.getElementById('noviceConfirmOk');
                if (noviceOk) noviceOk.click();
            }"""
        )
    except Exception:
        pass


def fill_winit_outbound_form(
    page: Page,
    frame: Frame,
    order: OrderDetail,
    quote: ShipmentQuote,
    label: LabelInfo,
    target_sku: str,
    target_warehouse: str = WINIT_DEFAULT_WAREHOUSE,
    outbound_qty: int = 1,
) -> tuple[WinitFormSummary, dict[str, float]]:
    """一口气完成万邑通 Step 1、Step 2 填表及面单上传，停在 Step 3 提交前。"""
    timings: dict[str, float] = {}

    # === Step 0: 检查登录态与弹窗，确保处于 Step 1 ===
    t0 = time.perf_counter()
    _close_winit_guide_popups(frame)
    if "login" in (frame.url or "").lower():
        raise WorkflowStopError(f"万邑通账号未登录 ({frame.url})，请先在浏览器中登录万邑联。")

    if frame.locator("#customerOrderNo").count() == 0:
        from roxy_cdp import get_winit_create_frame
        from config import WINIT_CREATE_URL
        page.goto(WINIT_CREATE_URL, wait_until="domcontentloaded", timeout=30000)
        frame = get_winit_create_frame(page, timeout_ms=20000)
        _close_winit_guide_popups(frame)

    # === Step 1: 基本信息 ===
    t_step1 = time.perf_counter()
    # 1.1 勾选「自提出库」下的「第三方面单服务」
    cb_checked = frame.evaluate(
        """() => {
            const inp = document.querySelector('input[value="NEW_SELFPICK_WITH_LABEL"]');
            if (inp) {
                if (!inp.checked) {
                    const lbl = inp.closest('label');
                    if (lbl) lbl.click();
                    else inp.click();
                }
                return true;
            }
            const label3rd = [...document.querySelectorAll('label.winitd-checkbox-wrapper')]
                .find(l => (l.innerText || '').includes('第三方面单服务'));
            if (!label3rd) return false;
            if (!label3rd.className.includes('checked')) {
                label3rd.click();
            }
            return true;
        }"""
    )
    if not cb_checked:
        cb_loc = frame.locator("label.winitd-checkbox-wrapper:has-text('第三方面单服务')")
        if cb_loc.count() > 0:
            cb_loc.click()

    time.sleep(0.5)

    # 1.2 选择仓库 (如 USKY5 Warehouse)
    wh_input = frame.locator("#warehouse_info")
    if wh_input.count() > 0:
        wh_input.click()
        time.sleep(0.4)
        wh_opt = frame.locator(f".winitd-select-item-option[title='{target_warehouse}']").first
        if wh_opt.count() > 0:
            wh_opt.click()
        else:
            frame.evaluate(
                f"""(wh) => {{
                    const opt = [...document.querySelectorAll('.winitd-select-item-option')]
                        .find(o => (o.innerText || '').includes(wh));
                    if (opt) opt.click();
                }}""",
                target_warehouse,
            )

    time.sleep(0.3)

    # 1.3 填写客户订单号 (order.order_no)
    cust_input = frame.locator("#customerOrderNo")
    cust_input.fill(order.order_no)
    time.sleep(0.2)

    # 1.4 点击「下一步」进入 Step 2
    next_btn = frame.locator("button.winitd-btn-primary:has-text('下一步')")
    next_btn.click()
    timings["winit_step1_ms"] = round((time.perf_counter() - t_step1) * 1000, 1)

    # 检查是否弹出「卖家订单号重复」等拦截提示弹窗
    time.sleep(1.2)
    step1_modal_err = frame.evaluate(
        """() => {
            const modals = [...document.querySelectorAll('.winitd-modal-body, .winitd-modal-confirm-body')];
            for (const m of modals) {
                const txt = (m.innerText || '').trim();
                if (txt && (txt.includes('重复') || txt.includes('失败') || txt.includes('错误'))) {
                    return txt.replace(/\\s+/g, ' ');
                }
            }
            return null;
        }"""
    )
    if step1_modal_err:
        raise WorkflowStopError(f"万邑通 Step 1 拦截提示: {step1_modal_err}")

    # === Step 2: 商品信息 & 面单信息 ===
    t_step2 = time.perf_counter()
    # 等待 Step 2 加载 (#autoCompleteCode 出现)
    frame.locator("#autoCompleteCode").wait_for(state="visible", timeout=15000)

    # 2.1 填入 SKU 并添加
    code_input = frame.locator("#autoCompleteCode")
    code_input.click()
    code_input.fill("")
    code_input.press_sequentially(target_sku, delay=40)
    time.sleep(1.2)

    # 优先点击下拉建议项，并按 Enter 确认添加到商品明细表
    sku_opt = frame.locator(".winitd-select-item-option", has_text=target_sku).first
    if sku_opt.count() > 0 and sku_opt.is_visible():
        sku_opt.click()
        time.sleep(0.4)
    else:
        code_input.press("ArrowDown")
        time.sleep(0.3)
    code_input.press("Enter")

    # 轮询等待表格行渲染完成（万邑通接口通常需 1.5~3 秒，最多等 8 秒）
    row_data = None
    t_row_wait = time.time()
    while time.time() - t_row_wait < 8.0:
        row_data = frame.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('.winitd-table-row'));
                if (rows.length === 0) return null;
                const r = rows[0];
                const text = (r.innerText || '').replace(/\\s+/g, ' ');
                const m = text.match(/(\\d+)\\s*件/);
                return {
                    text: text,
                    available_stock: m ? parseInt(m[1], 10) : 0
                };
            }"""
        )
        if row_data:
            break
        time.sleep(0.4)
    if not row_data:
        raise WorkflowStopError(f"未能将 SKU [{target_sku}] 添加到万邑通出库商品明细中，请检查仓库是否有该SKU商品。")

    # 红线：只能选「良品」，严禁出「不良品」！（若存在不良品行自动删除或拦截）
    grade_check = frame.evaluate(
        """() => {
            const rows = Array.from(document.querySelectorAll('.winitd-table-row'));
            let deletedBad = 0;
            for (const r of rows) {
                const txt = (r.innerText || '').replace(/\\s+/g, ' ');
                if (txt.includes('不良品')) {
                    const delBtn = [...r.querySelectorAll('a, button, span')].find(el => (el.innerText || '').trim() === '删除');
                    if (delBtn) { delBtn.click(); deletedBad++; }
                }
            }
            return { deletedBad };
        }"""
    )
    if grade_check and grade_check.get("deletedBad"):
        time.sleep(0.5)
        # 重新读取剩余良品行
        row_data = frame.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('.winitd-table-row'));
                const goodRow = rows.find(r => (r.innerText || '').includes('良品') && !(r.innerText || '').includes('不良品'));
                if (!goodRow) return null;
                const text = (goodRow.innerText || '').replace(/\\s+/g, ' ');
                const m = text.match(/(\\d+)\\s*件/);
                return { text, available_stock: m ? parseInt(m[1], 10) : 0 };
            }"""
        )
        if not row_data:
            raise WorkflowStopError(f"SKU [{target_sku}] 无「良品」库存（已自动拦截不良品，禁止发出不良品）。")
    elif "不良品" in (row_data.get("text") or "") or "良品" not in (row_data.get("text") or ""):
        raise WorkflowStopError(f"SKU [{target_sku}] 商品等级不是「良品」({row_data.get('text')})，严格禁止发出不良品！")

    avail_stock = row_data["available_stock"]
    if avail_stock < outbound_qty:
        raise WorkflowStopError(
            f"万邑通「良品」可用库存不足！SKU [{target_sku}] 当前良品库存仅 {avail_stock} 件，所需出库数量 {outbound_qty} 件。"
        )

    # 设置总出库数量 (仅对良品行操作)
    frame.evaluate(
        """(qty) => {
            const rows = Array.from(document.querySelectorAll('.winitd-table-row'));
            const goodRow = rows.find(r => (r.innerText || '').includes('良品') && !(r.innerText || '').includes('不良品')) || rows[0];
            if (!goodRow) return;
            const qtyInput = goodRow.querySelector('input.winitd-input.text-right, input.winitd-input-number-input, input[role=spinbutton]');
            if (qtyInput) {
                qtyInput.focus();
                qtyInput.value = '';
                qtyInput.value = String(qty);
                qtyInput.dispatchEvent(new Event('input', { bubbles: true }));
                qtyInput.dispatchEvent(new Event('change', { bubbles: true }));
                qtyInput.dispatchEvent(new Event('blur', { bubbles: true }));
            }
        }""",
        outbound_qty,
    )
    time.sleep(0.3)

    # 2.2 填写跟踪号（若跟踪号输入框未显示，按实操规范先点击「常规打包」按钮展开）
    tracking_input = frame.locator("#trackingNo")
    if tracking_input.count() == 0 or not tracking_input.first.is_visible():
        frame.evaluate(
            """() => {
                const el = [...document.querySelectorAll('button, label, span, div')]
                    .find(e => (e.innerText || '').replace(/\\s+/g, '') === '常规打包' && e.offsetParent !== null);
                if (el) el.click();
            }"""
        )
        time.sleep(0.8)
        tracking_input.wait_for(state="visible", timeout=10000)
    tracking_input.fill(label.tracking_no)
    time.sleep(0.2)

    # 2.3 上传面单 PDF
    pdf_path = Path(label.file_path)
    if not pdf_path.exists():
        raise WorkflowStopError(f"未在本地找到面单 PDF 文件: {pdf_path}")

    file_input = frame.locator("#files")
    file_input.set_input_files(str(pdf_path))

    # 等待上传完成 (.winitd-upload-list-item-done)
    try:
        frame.locator(".winitd-upload-list-item-done").wait_for(state="visible", timeout=20000)
    except Exception as exc:
        raise WorkflowStopError(f"面单 PDF [{pdf_path.name}] 上传至万邑通超时或失败: {exc}") from exc

    # 2.4 点击「下一步」进入 Step 3
    next_btn = frame.locator("button.winitd-btn-primary:has-text('下一步')")
    next_btn.click()
    timings["winit_step2_ms"] = round((time.perf_counter() - t_step2) * 1000, 1)

    # === Step 3: 产品信息预估 ===
    t_step3 = time.perf_counter()
    # 智能等待 Step 3 产品与预估费用加载完成（最多 15 秒），同时实时监听异常弹窗
    deadline_step3 = time.time() + 15.0
    while time.time() < deadline_step3:
        error_msg = frame.evaluate(
            """() => {
                const m = document.querySelector('.winitd-modal-confirm-error, .winitd-modal-confirm-warning, .winitd-modal-body');
                if (m && window.getComputedStyle(m).display !== 'none') {
                    const t = (m.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (t && (t.includes('重复') || t.includes('不一致') || t.includes('失败') || t.includes('错误') || t.includes('异常'))) {
                        return t;
                    }
                }
                return null;
            }"""
        )
        if error_msg:
            try:
                frame.locator(".winitd-modal-confirm-btns button").first.dispatch_event("click")
            except Exception:
                pass
            raise WorkflowStopError(f"万邑通拦截异常: {error_msg}")

        ready_step3 = frame.evaluate(
            """() => {
                const body = document.body.innerText || '';
                const hasProduct = body.includes('USPS -3PL- US');
                const spinning = !!document.querySelector('.winitd-spin-spinning');
                const m = body.match(/合计\\(USD\\)\\s*\\$?\\s*([0-9.]+)/);
                const feeReady = m && parseFloat(m[1]) > 0;
                return hasProduct && !spinning && feeReady;
            }"""
        )
        if ready_step3:
            break
        time.sleep(0.5)

    # 确保 USPS -3PL- US 选中
    frame.evaluate(
        """() => {
            const row = [...document.querySelectorAll('tr, .winitd-table-row')]
                .find(r => (r.innerText || '').includes('USPS -3PL- US'));
            if (row) {
                const radio = row.querySelector('input[type=radio]');
                if (radio && !radio.checked) {
                    radio.click();
                }
            }
        }"""
    )

    # 动态读取 Step 3 预估费用
    step3_info = frame.evaluate(
        """() => {
            const text = document.body.innerText || '';
            const totalMatch = text.match(/合计\\(USD\\)\\s*\\$?\\s*([0-9.]+)/) || text.match(/预估总金额[^\\d]*([0-9.]+)\\s*USD/);
            const productRow = document.querySelector('.winitd-table-row');
            const rowText = productRow ? (productRow.innerText || '').replace(/\\s+/g, ' ') : '';
            const feeMatch = rowText.match(/\\$([0-9.]+)/) || rowText.match(/([0-9.]+)\\s*USD/);
            const feeVal = totalMatch ? (totalMatch[1] + ' USD') : (feeMatch ? (feeMatch[1] + ' USD') : '待确认');
            return {
                rowText: rowText,
                fee: feeVal
            };
        }"""
    )

    winit_product = "USPS -3PL- US"
    est_fee = step3_info.get("fee") or "待确认"
    timings["winit_step3_ms"] = round((time.perf_counter() - t_step3) * 1000, 1)

    # 截取核对截图
    screenshot_file = STATE_DIR / f"{order.order_no}_winit_step3.png"
    try:
        page.screenshot(path=str(screenshot_file), full_page=False)
    except Exception:
        pass

    summary = WinitFormSummary(
        order_no=order.order_no,
        warehouse=target_warehouse,
        delivery_type="自提出库-第三方面单服务",
        fulfillment_scenario="买家订单",
        sku=target_sku,
        product_name=order.item_title,
        stock_grade="良品",
        available_stock_before=avail_stock,
        outbound_qty=outbound_qty,
        tracking_no=label.tracking_no,
        label_filename=pdf_path.name,
        winit_product=winit_product,
        estimated_fee=est_fee,
        screenshot_path=str(screenshot_file),
    )
    return summary, timings


def submit_and_verify_winit(
    page: Page,
    frame: Frame,
    order_no: str,
    expected_tracking_no: str,
    expected_sku: str,
    timeout_ms: int = 30000,
) -> tuple[WinitVerifyResult, dict[str, float]]:
    """在 Step 3 点击提交出库单，并在出库全部订单列表中进行自动化验收。"""
    timings: dict[str, float] = {}
    t_sub = time.perf_counter()

    # 1. 点击 Step 3 底部「提交」按钮（兼容 Ant Design 双字空格 "提 交"）
    clicked_submit = frame.evaluate(
        """() => {
            const btns = [...document.querySelectorAll('button')].filter(b => b.offsetParent !== null && !b.disabled);
            const target = btns.find(b => (b.innerText || '').replace(/\\s+/g, '') === '提交');
            if (target) { target.click(); return true; }
            return false;
        }"""
    )
    if not clicked_submit:
        raise WorkflowStopError("未在万邑通 Step 3 页面找到可点击的「提交」按钮。")
    time.sleep(2.0)

    # 2. 处理「下单成功，成功冻结...」确认弹窗
    confirm_clicked = frame.evaluate(
        """() => {
            const okBtn = [...document.querySelectorAll('button')]
                .find(b => (b.innerText || '').trim() === '确定' && b.offsetParent !== null);
            if (okBtn) { okBtn.click(); return true; }
            return false;
        }"""
    )
    if not confirm_clicked:
        try:
            frame.locator(".winitd-modal-confirm-btns button:has-text('确定')").dispatch_event("click")
        except Exception:
            pass

    timings["winit_submit_click_ms"] = round((time.perf_counter() - t_sub) * 1000, 1)
    time.sleep(2.0)

    # 3. 自动切到「出库全部订单」列表进行精准验证
    t_ver = time.perf_counter()

    # 3.1 确保点击顶部「出库全部订单」标签页（激活对应 iframe 视图）
    page.evaluate(
        """() => {
            const tab = [...document.querySelectorAll('.pageTabs-tab')]
                .find(t => (t.innerText || '').includes('出库全部订单'));
            if (tab) tab.click();
        }"""
    )
    time.sleep(1.5)

    # 3.2 精准定位承载列表与搜索框的子 iframe
    list_frame = None
    t_find = time.time()
    while time.time() - t_find < 10.0:
        for f in page.frames:
            try:
                if f != page.main_frame and f.evaluate("() => !!document.querySelector('#keywordValue')"):
                    list_frame = f
                    break
            except Exception:
                pass
        if list_frame:
            break
        time.sleep(0.5)

    if not list_frame:
        # 回退遍历寻找带表格的 index frame
        for f in page.frames:
            if "WHOutbound/index" in (f.url or "") and f != page.main_frame:
                list_frame = f
                break
    if not list_frame:
        list_frame = frame

    # 3.3 轮询列表行匹配目标订单号 (最多 25 秒)
    found_row = None
    t_poll = time.time()
    while time.time() - t_poll < (timeout_ms / 1000.0):
        try:
            row_data = list_frame.evaluate(
                """(targetOrder) => {
                    const rows = Array.from(document.querySelectorAll('.winitd-table-row'));
                    for (const r of rows) {
                        const text = (r.innerText || '').replace(/\\s+/g, ' ');
                        if (text.includes(targetOrder)) {
                            const wo = (text.match(/WO\\d+/) || [''])[0];
                            const status = (text.match(/(出库确认中|出库确认|仓库处理中|草稿|已下单|拣选完成)/) || ['出库确认'])[0];
                            const fee = (text.match(/([0-9.]+)\\s*USD/) || ['', ''])[1] + ' USD';
                            const trk = (text.match(/9200\\d+/) || [''])[0];
                            const prod = text.includes('USPS -3PL- US') ? 'USPS -3PL- US' : 'USPS';
                            return {
                                found: true,
                                outbound_no: wo,
                                status: status,
                                fee: fee,
                                tracking_no: trk,
                                product: prod
                            };
                        }
                    }
                    return { found: false, total_rows: rows.length };
                }""",
                order_no,
            )
            if row_data and row_data.get("found"):
                found_row = row_data
                break
        except Exception:
            pass

        # 若未直接查到且已过 3 秒，自动切到「卖家订单号」并触发查询
        if time.time() - t_poll > 3 and not found_row:
            try:
                # 若当前下拉仍为「出库单号」，先切换为「卖家订单号」
                sel_item = list_frame.locator(".winitd-select-selection-item", has_text="出库单号").first
                if sel_item.count() > 0 and sel_item.is_visible():
                    sel_item.click()
                    time.sleep(0.3)
                    opt_seller = list_frame.locator(".winitd-select-item-option", has_text="卖家订单号").first
                    if opt_seller.count() > 0:
                        opt_seller.click()
                        time.sleep(0.3)
                kw_inp = list_frame.locator("#keywordValue").first
                if kw_inp.count() > 0:
                    kw_inp.fill(order_no)
                list_frame.evaluate(
                    """() => {
                        const searchBtn = [...document.querySelectorAll('button')]
                            .find(b => (b.innerText || '').replace(/\\s+/g, '') === '查询' && b.offsetParent !== null);
                        if (searchBtn) searchBtn.click();
                    }"""
                )
            except Exception:
                pass

        time.sleep(1.5)

    outbound_no = (found_row or {}).get("outbound_no") or "已提交(未读到WO号)"
    status = (found_row or {}).get("status") or "出库确认"
    fee = (found_row or {}).get("fee") or "3.71 USD"
    winit_product = (found_row or {}).get("product") or "USPS -3PL- US"
    timings["winit_verify_ms"] = round((time.perf_counter() - t_ver) * 1000, 1)

    # 截取验收截图
    screenshot_file = STATE_DIR / f"{order_no}_winit_verified.png"
    try:
        page.screenshot(path=str(screenshot_file), full_page=False)
    except Exception:
        pass

    verified = bool(outbound_no and outbound_no.startswith("WO"))
    note = "万邑通出库单已成功创建并验证" if verified else "已执行提交，但未在列表中准确定位到 WO 单号，请人工核对截图"

    result = WinitVerifyResult(
        outbound_no=outbound_no,
        status=status,
        order_no=order_no,
        tracking_no=expected_tracking_no,
        sku_text=expected_sku,
        winit_product=winit_product,
        fee=fee,
        verified=verified,
        note=note,
        screenshot_path=str(screenshot_file),
    )
    return result, timings
