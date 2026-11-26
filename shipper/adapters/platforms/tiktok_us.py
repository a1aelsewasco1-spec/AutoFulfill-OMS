"""TikTok 美区卖家中心极速操作模块（查单 + 买面单 + 侧边栏直印下载）。

提速关键：
1. 条件等待替代所有 8~12s 固定 sleep；
2. 列表页直接通过搜索框定位单号（只出 1 行），不翻 227 条列表；
3. 买完面单后在「物流面单创建成功」侧边栏直接点「打印单据」拦截 easesafe 新标签下载 PDF，
   省去跳转 /shipment/labels 重打印的 15~25 秒（同时保留 /shipment/labels 作为断点续跑兜底）；
4. 支持断点续跑：如果该单已经买过面单，直接跳去下载面单，绝不重复扣费。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from playwright.sync_api import BrowserContext, Page

from shipper.config import (
    CARRIER_SERVICE_MAP,
    DOWNLOAD_DIR,
    STATE_DIR,
    TIKTOK_BASE,
    TIKTOK_LABELS_URL,
    TIKTOK_ORDER_DETAIL_URL,
    format_oms_state,
)
from shipper.label_parser import LabelInfo, parse_label_pdf


class WorkflowStopError(RuntimeError):
    """命中红线或需要人工介入，必须立即停止。"""


@dataclass
class OrderDetail:
    order_no: str
    status: str
    warehouse_name: str
    warehouse_id: str
    product_name: str
    size: str
    seller_sku: str
    quantity: int
    item_paid_price: str
    order_total: str
    recipient: str
    phone: str
    street_line1: str
    street_line2: str
    city: str
    state_raw: str
    state_oms: str
    country: str
    zip_code: str
    existing_tracking_no: str = ""
    raw_address_lines: list[str] | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ShipmentQuote:
    recommended_service: str
    oms_carrier: str
    estimated_fee: str
    package_weight: str
    package_dimensions: str
    batch_id: str = ""
    already_shipped: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _check_login_or_captcha(pg: Page) -> None:
    url = (pg.url or "").lower()
    if any(k in url for k in ("login", "passport", "captcha", "verify")):
        raise WorkflowStopError(f"检测到登录/验证页面 ({pg.url})，请人工完成后再重试。")
    has_captcha = pg.evaluate(
        """() => {
            const txt = (document.body?.innerText || '');
            return txt.includes('请完成安全验证') || txt.includes('Drag the slider')
                || !!document.querySelector('#captcha-verify-image, .captcha_verify_container');
        }"""
    )
    if has_captcha:
        raise WorkflowStopError("检测到验证码/人机校验弹窗，请人工处理后再继续。")


def _normalize_phone(raw: str) -> str:
    s = (raw or "").strip()
    # (+1)5550101234 -> +1 5550101234
    m = re.match(r"^\(\+?1\)\s*(\d[\d\s\-]+)$", s)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        return f"+1 {digits}"
    return s


def _parse_order_detail_text(order_no: str, text: str) -> OrderDetail:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # 状态
    status = ""
    for candidate in ("待发货", "待揽收", "已发货", "已完成", "已取消", "Awaiting shipment", "Awaiting collection"):
        if candidate in text:
            status = candidate
            break

    # 仓库名称 & 编号
    warehouse_name = ""
    warehouse_id = ""
    for idx, ln in enumerate(lines):
        if ln == "仓库名称" and idx + 1 < len(lines):
            warehouse_name = lines[idx + 1]
        elif ln == "仓库编号" and idx + 1 < len(lines):
            warehouse_id = lines[idx + 1]

    # 商家 SKU
    seller_sku = ""
    m_sku = re.search(r"商家\s*SKU[:：]\s*([A-Za-z0-9_\-]+)", text)
    if m_sku:
        seller_sku = m_sku.group(1).strip()

    # 数量：优先读「包含 N 件商品」，兜底读「$103.43 x 1」
    quantity = 1
    m_qty = re.search(r"包含\s*(\d+)\s*件商品", text)
    if m_qty:
        quantity = int(m_qty.group(1))
    else:
        m_qty2 = re.search(r"\$\s*[\d,.]+\s*[x×]\s*(\d+)", text)
        if m_qty2:
            quantity = int(m_qty2.group(1))

    # 商品名称与尺码（SKU ID: xxx 下一行通常是商品名，紧接着是尺码，再接着是商家 SKU）
    product_name = ""
    size = ""
    for idx, ln in enumerate(lines):
        if ln.startswith("SKU ID"):
            # 往后找几行
            window = lines[idx + 1 : idx + 7]
            for w in window:
                if w.startswith("商家") or w.startswith("物流保障"):
                    break
                if re.fullmatch(r"(XXS|XS|S|M|L|XL|XXL|2XL|3XL|One Size|均码|\d+)", w, re.I):
                    size = w.upper()
                elif not product_name and not w.startswith("$") and not w.startswith("USD"):
                    product_name = re.sub(r"\s*\$[\d,.]+\s*[x×]\s*\d+\s*$", "", w).strip()
            break

    # 金额
    item_paid_price = ""
    order_total = ""
    for idx, ln in enumerate(lines):
        if ln == "商品实付价" and idx + 1 < len(lines):
            m_p = re.search(r"([\d,.]+)", lines[idx + 1])
            if m_p:
                item_paid_price = m_p.group(1).replace(",", "")
        elif ln == "全部合计" and idx + 1 < len(lines):
            m_t = re.search(r"([\d,.]+)", lines[idx + 1])
            if m_t:
                order_total = m_t.group(1).replace(",", "")

    # 已存在的跟踪号（如果已经买过面单）
    existing_tracking_no = ""
    m_trk = re.search(r"\b(9[0-5]\d{20})\b", re.sub(r"[\s\-]+", "", text))
    if m_trk:
        existing_tracking_no = m_trk.group(1)

    # 收货地址块解析
    addr_lines: list[str] = []
    for idx, ln in enumerate(lines):
        if ln in ("收货地址", "Shipping address"):
            # 取后面最多 7 行，直到遇到邮编行结束
            for sub in lines[idx + 1 : idx + 9]:
                if sub in ("复制", "编辑", "Copy", "Edit", "备注", "买家留言"):
                    continue
                addr_lines.append(sub)
                if re.fullmatch(r"\d{5}(?:-\d{4})?", sub):
                    break
            break

    if len(addr_lines) < 4:
        raise WorkflowStopError(
            f"无法完整解析订单 {order_no} 的收货地址，抓取到的行: {addr_lines}。"
            f"请确认订单详情页是否完全加载或地址是否被脱敏。"
        )

    recipient = addr_lines[0]
    phone = _normalize_phone(addr_lines[1])
    zip_code = addr_lines[-1]
    city_state_country = addr_lines[-2]
    street_parts = addr_lines[2:-2]
    street_line1 = street_parts[0] if street_parts else ""
    street_line2 = ", ".join(street_parts[1:]) if len(street_parts) > 1 else ""

    # 解析 "Las Vegas,Nevada,United States" 或 "Vallejo, California, United States"
    cs_parts = [p.strip() for p in city_state_country.split(",") if p.strip()]
    city = cs_parts[0] if len(cs_parts) >= 1 else ""
    state_raw = cs_parts[1] if len(cs_parts) >= 2 else ""
    country = cs_parts[2] if len(cs_parts) >= 3 else "United States"
    state_oms = format_oms_state(state_raw)

    if not recipient or not street_line1 or not city or not state_oms or not zip_code:
        raise WorkflowStopError(
            f"订单 {order_no} 地址关键字段缺失: recipient={recipient!r}, "
            f"street={street_line1!r}, city={city!r}, state={state_raw!r}, zip={zip_code!r}"
        )

    return OrderDetail(
        order_no=order_no,
        status=status,
        warehouse_name=warehouse_name,
        warehouse_id=warehouse_id,
        product_name=product_name,
        size=size,
        seller_sku=seller_sku,
        quantity=quantity,
        item_paid_price=item_paid_price,
        order_total=order_total,
        recipient=recipient,
        phone=phone,
        street_line1=street_line1,
        street_line2=street_line2,
        city=city,
        state_raw=state_raw,
        state_oms=state_oms,
        country=country,
        zip_code=zip_code,
        existing_tracking_no=existing_tracking_no,
        raw_address_lines=addr_lines,
    )


def fetch_order_detail(
    pg: Page,
    order_no: str,
    timeout_ms: int = 40000,
    already_navigated: bool = False,
) -> tuple[OrderDetail, float]:
    """极速打开并解析订单详情（支持前置非阻塞并发导航，条件等待替代固定 sleep）。"""
    t0 = time.perf_counter()
    url = TIKTOK_ORDER_DETAIL_URL.format(order_no=order_no)
    for attempt in range(2):
        if attempt > 0 or not already_navigated or order_no not in (pg.url or ""):
            pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        _check_login_or_captcha(pg)
        try:
            pg.wait_for_function(
                """(orderNo) => {
                    const t = document.body?.innerText || '';
                    return t.length > 500
                        && t.includes(orderNo)
                        && (t.includes('收货地址') || t.includes('Shipping address'))
                        && (t.includes('商家 SKU') || t.includes('Seller SKU') || t.includes('SKU ID'));
                }""",
                arg=order_no,
                timeout=timeout_ms,
                polling=120,
            )
            break
        except Exception:
            if attempt == 1:
                raise WorkflowStopError(f"订单详情页加载超时（{order_no}），请检查网络或代理状态。")

    # 若收货地址带「查看/眼睛图标」脱敏，尝试自动点开（如果已明文则跳过）
    pg.evaluate(
        """() => {
            const icons = [...document.querySelectorAll('svg, span, button')].filter(el => {
                const label = (el.getAttribute('aria-label') || el.getAttribute('title') || '').toLowerCase();
                return label.includes('view') || label.includes('show') || label.includes('查看');
            });
            if ((document.body?.innerText || '').includes('****')) {
                icons.slice(0, 2).forEach(el => el.click());
            }
        }"""
    )

    body_text = pg.evaluate("() => document.body.innerText")
    detail = _parse_order_detail_text(order_no, body_text)
    return detail, round((time.perf_counter() - t0) * 1000, 1)


def prefetch_order_detail(pg: Page, order_no: str) -> None:
    """非阻塞发起订单详情页跳转（若已是同单号则 reload 防止重跑读到旧的「待发货」缓存 DOM）。"""
    url = TIKTOK_ORDER_DETAIL_URL.format(order_no=order_no)
    if order_no not in (pg.url or ""):
        pg.goto(url, wait_until="commit", timeout=60000)
    else:
        pg.reload(wait_until="commit", timeout=60000)


def _dismiss_open_drawers(pg: Page) -> None:
    """关闭常驻列表页上可能残留的 fixed 抽屉/遮罩（注意 position:fixed 的 offsetParent 恒为 null，必须用 getComputedStyle 判断）。"""
    had_drawer = pg.evaluate(
        """() => {
            const isShown = (el) => {
                if (!el) return false;
                const st = getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
            };
            const wrappers = [...document.querySelectorAll('[data-tid="m4b_drawer"], .core-drawer-wrapper, .arco-drawer-wrapper')]
                .filter(isShown);
            if (!wrappers.length) return false;
            for (const w of wrappers) {
                const closeBtn = w.querySelector('.core-drawer-close-icon, .arco-drawer-close-icon, [class*="close-icon"], button[aria-label="Close"], .core-icon-hover');
                if (closeBtn) {
                    closeBtn.click();
                } else {
                    const mask = w.querySelector('.core-drawer-mask, .arco-drawer-mask');
                    if (mask) mask.click();
                }
            }
            return true;
        }"""
    )
    if had_drawer:
        try:
            pg.keyboard.press("Escape")
        except Exception:
            pass
        try:
            pg.wait_for_function(
                """() => ![...document.querySelectorAll('.core-drawer-mask, [data-tid="m4b_drawer"]')]
                    .some(el => { const st = getComputedStyle(el); return st.display !== 'none' && st.visibility !== 'hidden'; })""",
                timeout=3000,
                polling=80,
            )
        except Exception:
            # 兜底：若抽屉仍未消失，点页面左上角空白遮罩坐标 (100, 100)
            try:
                pg.mouse.click(100, 100)
                time.sleep(0.3)
            except Exception:
                pass


def presearch_order_in_list(pg: Page, order_no: str) -> bool:
    """若常驻列表页已在标准订单视图且搜索框立即可用，立即关闭残留抽屉并发出搜索请求（不阻塞等待结果）。"""
    cur_url = pg.url or ""
    if not cur_url.startswith(f"{TIKTOK_BASE}/order") or "/order/detail" in cur_url or "live_package_shipping" in cur_url:
        return False
    try:
        _dismiss_open_drawers(pg)
        search_loc = pg.locator('input[placeholder*="搜索订单"]').first
        if not search_loc.is_visible(timeout=500):
            return False
        already_here = pg.evaluate(
            """(orderNo) => [...document.querySelectorAll('tr')].some(tr => (tr.innerText || '').includes(orderNo))""",
            order_no,
        )
        if not already_here:
            search_loc.click(timeout=2000)
            search_loc.fill("")
            search_loc.fill(order_no)
            search_loc.press("Enter")
        return True
    except Exception:
        return False


def validate_sku_consistency(order: OrderDetail, target_sku: str, skip_size_check: bool = False) -> None:
    """红线校验：若页面能读到尺码，核对它与人提供的美西仓 SKU 尺码尾码是否一致。"""
    if skip_size_check or not order.size:
        return
    # 从美西仓 SKU 末尾提取尺码，如 LM246LS03-L -> L, LM246LS03-XS -> XS
    m = re.search(r"-(XXS|XS|S|M|L|XL|XXL|2XL|3XL)$", target_sku.strip(), re.I)
    if m:
        sku_size = m.group(1).upper()
        if sku_size != order.size.upper():
            raise WorkflowStopError(
                f"【红线拦截：尺码不一致】TikTok 订单 {order.order_no} 商品尺码为 `{order.size}`"
                f"（商家 SKU: {order.seller_sku}），但您提供的美西仓 SKU `{target_sku}` 尾码为 `{sku_size}`！\n"
                f"已立刻停止，请核对后再重试（如确需忽略可加 --skip-size-check）。"
            )


def _js_click_exact_leaf(pg: Page, text: str, container_filter: str = "") -> str:
    """用 JS 精准点击叶子文本节点（兼容 hover 才显示的按钮，彻底避免 Playwright 原生 click 30s 超时）。"""
    return pg.evaluate(
        """([targetText, rowKeyword]) => {
            let roots = [document];
            if (rowKeyword) {
                const trs = [...document.querySelectorAll('tr')].filter(tr => (tr.innerText || '').includes(rowKeyword));
                if (!trs.length) return 'row_not_found';
                roots = trs;
            }
            for (const root of roots) {
                const allMatches = [...root.querySelectorAll('button, span, a, div')].filter(el => {
                    const txt = (el.innerText || el.textContent || '').trim();
                    if (txt !== targetText) return false;
                    return el.tagName === 'BUTTON' || el.children.length === 0;
                });
                if (!allMatches.length) continue;
                // 优先点可见节点；TikTok 行内「安排发货」默认 hover 才显示（offsetParent===null），直接 click 同样可触发 React onClick
                const visible = allMatches.filter(el => el.offsetParent !== null);
                const target = visible.length ? visible[visible.length - 1] : allMatches[allMatches.length - 1];
                target.click();
                return 'clicked';
            }
            return 'not_found';
        }""",
        [text, container_filter],
    )


def _navigate_and_search_order_in_list(pg: Page, order_no: str) -> None:
    """复用常驻标准「订单」列表页（避免重复加载 2 万条表格，直接原地搜单省 25s）。"""
    target_url = f"{TIKTOK_BASE}/order?view_mode=orders"
    cur_url = pg.url or ""
    # 只有当前不在 /order 列表页时才 goto；已在列表页直接复用原地搜索！
    if not cur_url.startswith(f"{TIKTOK_BASE}/order") or "/order/detail" in cur_url:
        pg.goto(target_url, wait_until="domcontentloaded", timeout=60000)
    _check_login_or_captcha(pg)
    _dismiss_open_drawers(pg)

    # 等待搜索框与至少一行表格渲染完毕（若复用已加载列表页，0ms 直接通过！）
    pg.wait_for_function(
        """() => {
            const hasSearch = [...document.querySelectorAll('input')]
                .some(i => i.offsetParent !== null && (i.placeholder || '').includes('搜索订单'));
            const hasTable = document.querySelectorAll('tr').length > 0;
            return hasSearch && hasTable;
        }""",
        timeout=25000,
        polling=120,
    )

    # 若页面在「包裹发货」(live_package_shipping) 视图，强制点「订单」Tab 切回标准视图
    is_pkg_view = pg.evaluate(
        """() => location.href.includes('live_package_shipping')
            || (document.body?.innerText || '').includes('包裹状态')"""
    )
    if is_pkg_view:
        pg.evaluate(
            """() => {
                const tab = [...document.querySelectorAll('.core-tabs-header-title, .pulse-tabs-pane-title')]
                    .find(el => el.offsetParent !== null && (el.innerText || '').trim() === '订单');
                if (tab) tab.click();
            }"""
        )
        pg.wait_for_function(
            """() => !location.href.includes('live_package_shipping')
                && !(document.body?.innerText || '').includes('包裹状态')
                && document.querySelectorAll('tr').length > 0""",
            timeout=15000,
            polling=120,
        )

    # 若已在当前页命中则跳过搜索
    already_here = pg.evaluate(
        """(orderNo) => [...document.querySelectorAll('tr')].some(tr => (tr.innerText || '').includes(orderNo))""",
        order_no,
    )
    if not already_here:
        search_loc = pg.locator('input[placeholder*="搜索订单"]').first
        search_loc.wait_for(state="visible", timeout=15000)
        search_loc.click()
        search_loc.fill("")
        search_loc.fill(order_no)
        search_loc.press("Enter")

    # 等待表格中出现目标单号行
    pg.wait_for_function(
        """(orderNo) => {
            return [...document.querySelectorAll('tr')].some(tr => (tr.innerText || '').includes(orderNo));
        }""",
        arg=order_no,
        timeout=20000,
        polling=120,
    )


def _extract_sidebar_quote(pg: Page) -> dict:
    """从「安排发货」右侧抽屉解析承运服务、预计运费、尺寸和重量。"""
    text = pg.evaluate(
        """() => {
            const drawers = [...document.querySelectorAll('div[role="dialog"], .arco-drawer, .theme-arco-drawer, .ant-drawer, .core-drawer, [class*="drawer"]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('预计'));
            if (drawers.length) return drawers[drawers.length - 1].innerText || '';
            return document.body.innerText || '';
        }"""
    )
    fee_m = re.search(r"预计(?:费用|运费)[:：]?\s*(\$[\d,.]+)", text)
    weight_m = re.search(r"(\d+(?:\.\d+)?\s*lb(?:\s*\d+\s*oz)?|\d+\s*lb\s*\d+\s*oz)", text, re.I)
    dim_m = re.search(r"(\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:in|cm))", text, re.I)

    # 匹配承运服务名
    service = ""
    for line in (ln.strip() for ln in text.splitlines() if ln.strip()):
        if any(k in line for k in ("USPS", "UPS", "FedEx", "FEDEX", "DHL", "OnTrac", "SpeedX")):
            if "预计" not in line and "承运商" not in line and len(line) < 60:
                service = line
                break

    return {
        "service": service,
        "fee": fee_m.group(1) if fee_m else "",
        "weight": weight_m.group(1) if weight_m else "",
        "dimensions": dim_m.group(1) if dim_m else "",
        "raw_text": text[:1500],
    }


def _match_allowed_carrier(service_name: str, allow_carrier: Optional[str] = None) -> str:
    """红线校验：承运商不硬编码，只放行已知且预期内的承运服务。"""
    for keyword, oms_carrier in CARRIER_SERVICE_MAP.items():
        if keyword.lower() in (service_name or "").lower():
            return oms_carrier
    if allow_carrier:
        return allow_carrier
    raise WorkflowStopError(
        f"【红线拦截：承运服务非预期】TikTok 推荐的承运服务为 `{service_name or '未识别'}`，"
        f"不在默认允许列表 {list(CARRIER_SERVICE_MAP.keys())} 中。\n"
        f"请人工核对运费与承运商后，若确认发该渠道请加 `--allow-carrier <OMS承运商名>` 重试。"
    )


def _download_pdf_from_easesafe_page(
    ctx: BrowserContext,
    pdf_page: Page,
    order_no: str,
) -> Path:
    """等待新标签跳到 easesafe URL，并用 ctx.request.get 带登录态秒下 PDF。"""
    deadline = time.time() + 25
    while time.time() < deadline:
        if "easesafe" in (pdf_page.url or ""):
            break
        time.sleep(0.15)
    if "easesafe" not in (pdf_page.url or ""):
        raise WorkflowStopError(f"等待面单 PDF 标签页超时，当前 URL: {pdf_page.url}")

    pdf_url = pdf_page.url
    resp = ctx.request.get(pdf_url, timeout=60000)
    data = resp.body()
    if data[:4] != b"%PDF":
        raise WorkflowStopError(f"下载的面单不是有效 PDF（status={resp.status}, head={data[:16]!r}）")

    mmdd = dt.datetime.now().strftime("%m-%d")
    out_path = DOWNLOAD_DIR / f"{mmdd}_label_{order_no}.pdf"
    out_path.write_bytes(data)

    # 顺手关闭临时 PDF 预览页，防止长期跑单标签爆炸
    try:
        pdf_page.close()
    except Exception:
        pass
    return out_path


def _fallback_download_from_labels_page(
    ctx: BrowserContext,
    pg: Page,
    order_no: str,
) -> tuple[Path, dict]:
    """兜底/续跑方案：从 /shipment/labels 打印或重新打印面单，同时顺带读取该行的运费/重量/尺寸/承运服务。"""
    if not (pg.url or "").startswith(TIKTOK_LABELS_URL):
        pg.goto(TIKTOK_LABELS_URL, wait_until="domcontentloaded", timeout=60000)
    _check_login_or_captcha(pg)

    # 条件等待目标订单行加载（替代固定 8s sleep）
    pg.wait_for_function(
        """(orderNo) => [...document.querySelectorAll('tr')].some(tr => (tr.innerText || '').includes(orderNo))""",
        arg=order_no,
        timeout=20000,
        polling=150,
    )

    # 顺手抓取该行费用与物流元信息
    row_meta = pg.evaluate(
        """(orderNo) => {
            const tr = [...document.querySelectorAll('tr')].find(t => (t.innerText || '').includes(orderNo));
            const txt = tr ? (tr.innerText || '') : '';
            return { rowText: txt };
        }""",
        order_no,
    )
    row_txt = row_meta.get("rowText", "")
    m_fee = re.search(r"(\$\d+(?:\.\d+)?)", row_txt)
    m_wt = re.search(r"(\d+(?:\.\d+)?\s*lb)", row_txt, re.I)
    m_dim = re.search(r"(\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\s*in)", row_txt, re.I)
    m_svc = re.search(r"(USPS[^\n]*|UPS[^\n]*|FedEx[^\n]*)", row_txt, re.I)
    meta = {
        "fee": m_fee.group(1) if m_fee else "",
        "weight": m_wt.group(1) if m_wt else "",
        "dimensions": m_dim.group(1) if m_dim else "",
        "service": m_svc.group(1).strip() if m_svc else "",
    }

    # 先 hover 该行让右侧操作按钮现身，再点击文本为「打印」或「重新打印」的 <button>
    try:
        pg.locator("tr", has_text=order_no).first.hover(timeout=5000)
    except Exception:
        pass

    res = pg.evaluate(
        """(orderNo) => {
            const tr = [...document.querySelectorAll('tr')].find(t => (t.innerText || '').includes(orderNo));
            if (!tr) return 'row_not_found';
            const btn = [...tr.querySelectorAll('button')].find(b => {
                const t = (b.textContent || '').trim();
                return t === '打印' || t === '重新打印' || t === '打印单据' || t === '打印面单';
            });
            if (btn) { btn.click(); return 'clicked_btn:' + (btn.textContent || '').trim(); }
            const leaf = [...tr.querySelectorAll('div, span, a')].find(e => {
                const t = (e.textContent || '').trim();
                return e.children.length === 0 && (t === '打印' || t === '重新打印');
            });
            if (leaf) { leaf.click(); return 'clicked_leaf'; }
            return 'not_found';
        }""",
        order_no,
    )
    if not str(res).startswith("clicked"):
        raise WorkflowStopError(f"在 /shipment/labels 未能点击订单 {order_no} 的「打印/重新打印」按钮 ({res})。")

    # 等待打印弹窗出现
    pg.wait_for_function(
        """() => [...document.querySelectorAll('div[role=dialog], .ant-modal, .arco-modal, .core-modal, [class*=modal]')]
            .some(d => d.offsetParent !== null && (d.innerText || '').includes('物流面单'))""",
        timeout=12000,
        polling=100,
    )

    # 若未勾选则点一次「物流面单 (A6)」（仅当没有已选中的 A6 checkbox 时点击，防止把默认已勾选的点成取消）
    pg.evaluate(
        """() => {
            const ds = [...document.querySelectorAll('div[role=dialog], .ant-modal, .arco-modal, .core-modal, [class*=modal]')]
                .filter(d => d.offsetParent !== null && (d.innerText || '').includes('物流面单'));
            const d = ds[ds.length - 1];
            const labels = [...d.querySelectorAll('label')].filter(l => (l.innerText || '').includes('物流面单 (A6)'));
            if (labels.length) {
                const cb = labels[0].querySelector('input[type=checkbox]');
                const isChecked = (cb && cb.checked) || labels[0].className.includes('checked');
                if (!isChecked) labels[0].click();
            } else {
                const el = [...d.querySelectorAll('span, div')].find(e => (e.innerText || '').trim() === '物流面单 (A6)');
                if (el) el.click();
            }
        }"""
    )

    with ctx.expect_page(timeout=25000) as new_page_info:
        pg.evaluate(
            """() => {
                const ds = [...document.querySelectorAll('div[role=dialog], .ant-modal, .arco-modal, .core-modal, [class*=modal]')]
                    .filter(d => d.offsetParent !== null && (d.innerText || '').includes('物流面单'));
                const d = ds[ds.length - 1];
                const btns = [...d.querySelectorAll('button')]
                    .filter(x => x.offsetParent !== null && ['打印', '打印单据', '确认打印'].includes((x.innerText || '').trim()));
                if (btns.length) btns[btns.length - 1].click();
            }"""
        )
    return _download_pdf_from_easesafe_page(ctx, new_page_info.value, order_no), meta


def arrange_shipment_and_download_label(
    ctx: BrowserContext,
    pg: Page,
    order: OrderDetail,
    allow_carrier: Optional[str] = None,
    dry_run_no_buy: bool = False,
) -> tuple[ShipmentQuote, LabelInfo, dict[str, float]]:
    """安排发货（买面单）+ 侧边栏直印极速下 PDF + 95ms 本地条码解码 + 邮编交叉校验。"""
    timings: dict[str, float] = {}

    # 断点续跑三重保护：本地已有面单 PDF / 已有报价缓存 / 详情页已非待发货或已有跟踪号，绝不重复买面单！
    mmdd = dt.datetime.now().strftime("%m-%d")
    existing_pdf = DOWNLOAD_DIR / f"{mmdd}_label_{order.order_no}.pdf"
    has_valid_local_pdf = existing_pdf.exists() and existing_pdf.read_bytes()[:4] == b"%PDF"
    quote_cache_file = STATE_DIR / f"{order.order_no}_quote.json"
    if (
        has_valid_local_pdf
        or quote_cache_file.exists()
        or order.existing_tracking_no
        or order.status in ("待揽收", "已发货", "Awaiting collection")
    ):
        t_dl = time.perf_counter()
        meta: dict = {}
        if quote_cache_file.exists():
            try:
                meta = json.loads(quote_cache_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        if has_valid_local_pdf:
            pdf_path = existing_pdf
        else:
            pdf_path, label_meta = _fallback_download_from_labels_page(ctx, pg, order.order_no)
            for k, v in label_meta.items():
                if v:
                    meta[k] = v
        timings["download_pdf_ms"] = round((time.perf_counter() - t_dl) * 1000, 1)

        label = parse_label_pdf(pdf_path)
        timings["parse_label_ms"] = label.elapsed_ms
        if not label.tracking_no and order.existing_tracking_no:
            label.tracking_no = order.existing_tracking_no
            label.method = "tiktok_detail_fallback"
        _verify_label_against_order(label, order)
        oms_carrier = label.carrier_hint or meta.get("oms_carrier") or allow_carrier or "USPS"
        quote = ShipmentQuote(
            recommended_service=meta.get("recommended_service") or meta.get("service") or f"{oms_carrier} (已有面单/续跑)",
            oms_carrier=oms_carrier,
            estimated_fee=meta.get("estimated_fee") or meta.get("fee") or "已扣费(续跑)",
            package_weight=meta.get("package_weight") or meta.get("weight", ""),
            package_dimensions=meta.get("package_dimensions") or meta.get("dimensions", ""),
            batch_id=meta.get("batch_id", ""),
            already_shipped=True,
        )
        return quote, label, timings

    # 1. 复用常驻列表页精准搜该单号（若前置并发预搜已命中，几乎 0ms 返回！）
    t1 = time.perf_counter()
    _navigate_and_search_order_in_list(pg, order.order_no)
    timings["search_order_ms"] = round((time.perf_counter() - t1) * 1000, 1)

    # 2. 零等待 JS 触发 mouseenter + 点击官方 data-id="fulfillment.manage_order.single_arrange_shipment" 按钮
    t2 = time.perf_counter()
    click_res = pg.evaluate(
        """(orderNo) => {
            const tr = [...document.querySelectorAll('tr')].find(t => (t.innerText || '').includes(orderNo));
            if (tr) {
                tr.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                tr.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
            }
            const box = document.querySelector(`div[data-log_main_order_id="${orderNo}"]`);
            if (box) {
                const btn = box.querySelector('button[data-id="fulfillment.manage_order.single_arrange_shipment"]')
                    || box.querySelector('button');
                if (btn) { btn.click(); return 'clicked_by_data_id'; }
            }
            if (!tr) return 'row_not_found';
            const btn = [...tr.querySelectorAll('button')].find(b => (b.textContent || '').trim() === '安排发货');
            if (btn) { btn.click(); return 'clicked_button'; }
            return 'not_found';
        }""",
        order.order_no,
    )
    if not str(click_res).startswith("clicked"):
        raise WorkflowStopError(
            f"在订单列表行未找到订单 {order.order_no} 的「安排发货」按钮 ({click_res})，"
            f"请确认该单当前状态为「待发货」。"
        )

    # 条件等待侧边栏出现「预计费用」或「预计运费」（若 3s 内抽屉未弹则补一次 Playwright hover+重点击）
    try:
        pg.wait_for_function(
            """() => {
                const t = document.body?.innerText || '';
                return (t.includes('预计费用') || t.includes('预计运费'))
                    && (t.includes('USPS') || t.includes('UPS') || t.includes('FedEx') || t.includes('承运'));
            }""",
            timeout=15000,
            polling=120,
        )
    except Exception:
        try:
            pg.locator("tr", has_text=order.order_no).first.hover(timeout=3000)
        except Exception:
            pass
        pg.evaluate(
            """(orderNo) => {
                const box = document.querySelector(`div[data-log_main_order_id="${orderNo}"]`);
                const btn = box?.querySelector('button[data-id="fulfillment.manage_order.single_arrange_shipment"]') || box?.querySelector('button');
                if (btn) btn.click();
            }""",
            order.order_no,
        )
        pg.wait_for_function(
            """() => {
                const t = document.body?.innerText || '';
                return (t.includes('预计费用') || t.includes('预计运费'))
                    && (t.includes('USPS') || t.includes('UPS') || t.includes('FedEx') || t.includes('承运'));
            }""",
            timeout=15000,
            polling=120,
        )
    quote_raw = _extract_sidebar_quote(pg)
    oms_carrier = _match_allowed_carrier(quote_raw["service"], allow_carrier=allow_carrier)
    timings["open_drawer_ms"] = round((time.perf_counter() - t2) * 1000, 1)

    quote = ShipmentQuote(
        recommended_service=quote_raw["service"],
        oms_carrier=oms_carrier,
        estimated_fee=quote_raw["fee"],
        package_weight=quote_raw["weight"],
        package_dimensions=quote_raw["dimensions"],
    )

    if dry_run_no_buy:
        raise WorkflowStopError(
            f"[DRY-RUN 停在买面单前] 承运服务={quote.recommended_service}，"
            f"预计运费={quote.estimated_fee}，重量={quote.package_weight}，尺寸={quote.package_dimensions}"
        )

    # 3. 点侧边栏底部「安排发货」确认购买面单
    t3 = time.perf_counter()
    clicked_confirm = pg.evaluate(
        """() => {
            const drawers = [...document.querySelectorAll('div[role="dialog"], .arco-drawer, .theme-arco-drawer, .ant-drawer, .core-drawer, [class*="drawer"]')]
                .filter(d => d.offsetParent !== null);
            const root = drawers.length ? drawers[drawers.length - 1] : document;
            const btns = [...root.querySelectorAll('button')].filter(b => b.offsetParent !== null && (b.innerText || '').trim() === '安排发货');
            if (!btns.length) return false;
            btns[btns.length - 1].click();
            return true;
        }"""
    )
    if not clicked_confirm:
        raise WorkflowStopError("侧边栏底部未找到确认「安排发货」按钮。")

    # 等待「物流面单创建成功」
    pg.wait_for_function(
        """() => (document.body?.innerText || '').includes('物流面单创建成功')""",
        timeout=30000,
        polling=120,
    )
    drawer_text = pg.evaluate("() => document.body.innerText")
    m_batch = re.search(r"批次\s*ID[:：]?\s*(\d+)", drawer_text)
    if m_batch:
        quote.batch_id = m_batch.group(1)
    # 持久化报价缓存，断点续跑时 D1 确认清单仍完整保留真实运费与尺寸
    try:
        quote_cache_file.write_text(json.dumps(quote.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    timings["buy_label_ms"] = round((time.perf_counter() - t3) * 1000, 1)

    # 4. 【核心提速】：直接在「物流面单创建成功」侧边栏点打印按钮（兼容「打印单据 / 打印 / 打印面单」，免跳 /shipment/labels 省 ~20s！）
    t4 = time.perf_counter()
    try:
        pg.wait_for_function(
            """() => [...document.querySelectorAll('button')].some(b => {
                if (b.offsetParent === null) return false;
                const t = (b.innerText || '').trim();
                return t === '打印单据' || t === '打印面单' || t === '打印' || t.includes('打印单据');
            })""",
            timeout=6000,
            polling=100,
        )
        with ctx.expect_page(timeout=12000) as new_page_info:
            clicked_print = pg.evaluate(
                """() => {
                    const drawers = [...document.querySelectorAll('div[role="dialog"], .arco-drawer, .theme-arco-drawer, .ant-drawer, .core-drawer, [class*="drawer"]')]
                        .filter(d => d.offsetParent !== null && (d.innerText || '').includes('物流面单创建成功'));
                    const root = drawers.length ? drawers[drawers.length - 1] : document;
                    const btns = [...root.querySelectorAll('button')].filter(b => {
                        if (b.offsetParent === null) return false;
                        const t = (b.innerText || '').trim();
                        return t === '打印单据' || t === '打印面单' || t === '打印' || t.includes('打印单据');
                    });
                    if (!btns.length) return false;
                    const pri = btns.find(b => (b.className || '').includes('primary')) || btns[btns.length - 1];
                    pri.click();
                    return true;
                }"""
            )
            if not clicked_print:
                raise RuntimeError("侧边栏未找到打印按钮")
        pdf_path = _download_pdf_from_easesafe_page(ctx, new_page_info.value, order.order_no)
        # 顺手关掉发货结果抽屉，保持常驻列表页清爽待命下一单
        _dismiss_open_drawers(pg)
    except Exception:
        # 先检查是否已经打开了 easesafe 标签页（避免重复去 /shipment/labels）
        easesafe_pg = next((x for x in ctx.pages if "easesafe" in (x.url or "")), None)
        if easesafe_pg is not None:
            pdf_path = _download_pdf_from_easesafe_page(ctx, easesafe_pg, order.order_no)
        else:
            pdf_path, _ = _fallback_download_from_labels_page(ctx, pg, order.order_no)
    timings["download_pdf_ms"] = round((time.perf_counter() - t4) * 1000, 1)

    # 5. 95ms 本地条码解码 + 邮编交叉校验
    label = parse_label_pdf(pdf_path)
    timings["parse_label_ms"] = label.elapsed_ms
    if not label.tracking_no:
        # 兜底从订单列表或详情读跟踪号
        detail2, _ = fetch_order_detail(pg, order.order_no)
        if detail2.existing_tracking_no:
            label.tracking_no = detail2.existing_tracking_no
            label.method = "tiktok_detail_fallback"
        else:
            raise WorkflowStopError(
                f"面单已下载 ({pdf_path})，但本地条码解码与页面均未提取到跟踪号，请人工核查面单！"
            )

    _verify_label_against_order(label, order)
    return quote, label, timings


def _verify_label_against_order(label: LabelInfo, order: OrderDetail) -> None:
    """红线校验：用面单 GS1-128 条码里的 5 位邮编与订单邮编交叉核对，不符立刻中止！"""
    order_zip5 = re.sub(r"\D", "", order.zip_code)[:5]
    if label.zip5 and order_zip5 and label.zip5 != order_zip5:
        raise WorkflowStopError(
            f"【红线拦截：面单地址与订单不符】面单条码邮编为 `{label.zip5}`，"
            f"但 TikTok 订单 {order.order_no} 收件邮编为 `{order_zip5}`！\n"
            f"已立刻中止建单，请人工核对面单文件: {label.pdf_path}"
        )
