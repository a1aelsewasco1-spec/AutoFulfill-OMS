"""Pre-commit / CI secret & PII leak scanner for AutoFulfill-OMS.

Fails with exit code 1 if any real API tokens, store names, phone numbers, real order IDs,
or hardcoded local user paths are detected in tracked source files.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "state", "logs", "node_modules"}
SKIP_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".pdf", ".zip"}

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Hardcoded Roxy API key", re.compile(r"830bf59985720a7ab160bbb2cd560f29", re.I)),
    ("Hardcoded Roxy dirId", re.compile(r"a73344a7f6b584edb563c6d963a7e606", re.I)),
    ("Private shop name", re.compile(r"Lacemadeusa_US|lacemade-英区vpn", re.I)),
    ("Personal Windows path", re.compile(r"C:\\Users\\Administrator|D:\\Program Files\\Tencent\\Marvis|D:\\OneDrive\\Desktop", re.I)),
    ("Real Chinese phone number", re.compile(r"159\s?5769\s?5948|138\s?0898\s?5752")),
    ("Real TikTok order ID", re.compile(r"\b5777\d{14}\b")),
    ("Real Winit outbound ID", re.compile(r"\bWO1247\d{7}\b")),
]


def scan_repo(root: Path = ROOT) -> list[str]:
    findings: list[str] = []
    self_path = Path(__file__).resolve()
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if path.resolve() == self_path:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for label, pattern in FORBIDDEN_PATTERNS:
            for match in pattern.finditer(content):
                line_no = content[: match.start()].count("\n") + 1
                findings.append(f"{path.relative_to(root)}:{line_no} [{label}] -> {match.group(0)}")
    return findings


def main() -> int:
    findings = scan_repo()
    if findings:
        print("[FAIL] Secret / PII leak detected! Do NOT push to GitHub:")
        for f in findings:
            print("  -", f)
        return 1
    print("[OK] Zero secrets, private store names, real orders, or local paths detected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
