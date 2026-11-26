"""Reusable Element UI / Element Plus automation helpers (used by XLWMS, ECCANG, many Chinese WMS portals)."""

from __future__ import annotations

import time
from typing import Optional

from playwright.sync_api import Page


def close_stale_dialogs(pg: Page) -> None:
    """Close any visible Element UI modal/message-box left over from previous runs."""
    pg.evaluate(
        """() => {
            const closes = [...document.querySelectorAll('.el-dialog__headerbtn, .el-message-box__headerbtn')]
                .filter(b => b.offsetParent !== null);
            closes.forEach(b => b.click());
        }"""
    )


def pick_el_select(
    pg: Page,
    label_text: str,
    option_text: str,
    type_filter: Optional[str] = None,
    timeout_ms: int = 8000,
) -> str:
    """Fast condition-polled Element UI dropdown selector (skips if already matched)."""
    current_match = pg.evaluate(
        """([lab, target]) => {
            const norm = (s) => (s || '').replace(/[\\s()（）]+/g, '').toLowerCase();
            const items = [...document.querySelectorAll('div.el-form-item')];
            const item = items.find(f => {
                const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                    .replace(/^[*\\s]+/, '').trim();
                return l === lab;
            });
            if (!item) return null;
            const inp = item.querySelector('input');
            const cur = (inp?.value || '').trim();
            if (cur && (cur === target || cur.includes(target) || target.includes(cur) || norm(cur) === norm(target))) {
                return cur;
            }
            return null;
        }""",
        [label_text, option_text],
    )
    if current_match:
        return str(current_match)

    target_idx = pg.evaluate(
        """(lab) => {
            const items = [...document.querySelectorAll('div.el-form-item')];
            return items.findIndex(f => {
                const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                    .replace(/^[*\\s]+/, '').trim();
                return l === lab;
            });
        }""",
        label_text,
    )
    if target_idx is None or target_idx < 0:
        raise RuntimeError(f"Element UI form field not found: '{label_text}'")

    item_loc = pg.locator("div.el-form-item").nth(target_idx)
    inp_loc = item_loc.locator("input").first
    inp_loc.click(force=True)
    if type_filter:
        inp_loc.fill("")
        inp_loc.type(type_filter, delay=15)

    deadline = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < deadline:
        picked = pg.evaluate(
            """(target) => {
                const norm = (s) => (s || '').replace(/[\\s()（）]+/g, '').toLowerCase();
                const opts = [...document.querySelectorAll('.el-select-dropdown__item')]
                    .filter(el => el.offsetParent !== null && !el.classList.contains('is-disabled'));
                const exact = opts.find(el => (el.innerText || '').trim() === target);
                const fuzzy = exact || opts.find(el => {
                    const t = (el.innerText || '').trim();
                    return t.includes(target) || target.includes(t) || norm(t) === norm(target);
                });
                if (fuzzy) {
                    fuzzy.click();
                    return (fuzzy.innerText || '').trim();
                }
                return null;
            }""",
            option_text,
        )
        if picked:
            return str(picked)
        time.sleep(0.1)

    raise RuntimeError(f"Option '{option_text}' not found in Element UI dropdown '{label_text}'")


def batch_fill_inputs_by_label(pg: Page, label_to_value: dict[str, str]) -> dict[str, bool]:
    """Batch-fill text inputs matched by Element UI label text with native input/change events."""
    return pg.evaluate(
        """(mapping) => {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            const res = {};
            const items = [...document.querySelectorAll('div.el-form-item')];
            for (const [lab, val] of Object.entries(mapping)) {
                const item = items.find(f => {
                    const l = (f.querySelector('label.el-form-item__label')?.innerText || '')
                        .replace(/^[*\\s]+/, '').trim();
                    return l === lab;
                });
                const inp = item?.querySelector('input:not([type=hidden]):not([type=file]), textarea');
                if (inp) {
                    setter.call(inp, val);
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                    inp.dispatchEvent(new Event('change', { bubbles: true }));
                    inp.dispatchEvent(new Event('blur', { bubbles: true }));
                    res[lab] = true;
                } else {
                    res[lab] = false;
                }
            }
            return res;
        }""",
        label_to_value,
    )
