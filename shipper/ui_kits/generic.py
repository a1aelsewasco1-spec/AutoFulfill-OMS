"""Generic DOM & Ant Design helpers for custom warehouse portals."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Union

from playwright.sync_api import Frame, Page

PageOrFrame = Union[Page, Frame]


def upload_file_input(target: PageOrFrame, selector: str, file_path: str | Path) -> None:
    """Inject a local file (e.g. shipping label PDF) into an <input type='file'> element."""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Upload file not found: {p}")
    target.locator(selector).first.set_input_files(str(p))


def wait_until_visible(target: PageOrFrame, selector: str, timeout_ms: int = 15000) -> None:
    """Wait until selector is visible without fixed sleeps."""
    target.locator(selector).first.wait_for(state="visible", timeout=timeout_ms)


def pick_antd_select(
    target: PageOrFrame,
    selector: str,
    option_text: str,
    timeout_ms: int = 8000,
) -> str:
    """Click an Ant Design / Winitd select trigger and select matching option text."""
    target.locator(selector).first.click(force=True)
    deadline = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < deadline:
        picked = target.evaluate(
            """(optText) => {
                const items = [...document.querySelectorAll(
                    '.ant-select-item-option, .ant-select-dropdown-menu-item, .winitd-select-item-option'
                )].filter(el => el.offsetParent !== null);
                const hit = items.find(el => (el.innerText || '').trim() === optText)
                    || items.find(el => (el.innerText || '').includes(optText));
                if (hit) {
                    hit.click();
                    return (hit.innerText || '').trim();
                }
                return null;
            }""",
            option_text,
        )
        if picked:
            return str(picked)
        time.sleep(0.1)
    raise RuntimeError(f"Option '{option_text}' not found in AntD select '{selector}'")
