"""Fast local shipping label PDF decoder (~100ms, zero LLM/OCR cost).

USPS Ground Advantage labels embed a standard GS1-128 barcode:
    420<5-digit ZIP>\x1d<22-digit USPS tracking number>
Local PyMuPDF + pyzbar decoding extracts both:
  1. Verified 22-digit USPS (or UPS 1Z / FedEx 12-15 digit) tracking number;
  2. 5-digit destination ZIP code for instant cross-check against order address.
"""

from __future__ import annotations

import io
import re
import time
from pathlib import Path

import pymupdf
from PIL import Image
from pyzbar.pyzbar import decode as zbar_decode

from shipper.models import LabelInfo


def extract_from_barcode_text(raw: str) -> tuple[str, str, str]:
    """Parse raw barcode string into (tracking_no, zip5, carrier_hint)."""
    cleaned = (raw or "").strip()

    # 1. USPS GS1-128: 420<ZIP5>\x1d<20~26-digit tracking>
    m = re.match(r"^420(\d{5})[\x1d\s]+(9\d{19,25})$", cleaned)
    if m:
        return m.group(2), m.group(1), "USPS"

    # Compact GS1-128 without GS separator: 420<ZIP5><22-digit USPS>
    digits = re.sub(r"\D", "", cleaned)
    m2 = re.match(r"^420(\d{5})(9\d{21})$", digits)
    if m2:
        return m2.group(2), m2.group(1), "USPS"

    # 2. Pure 22-digit USPS tracking number
    if re.fullmatch(r"9[0-5]\d{20}", digits):
        return digits, "", "USPS"

    # 3. UPS: 1Z + 16 alphanumeric chars
    alnum = re.sub(r"[^A-Za-z0-9]", "", cleaned).upper()
    if re.fullmatch(r"1Z[A-Z0-9]{16}", alnum):
        return alnum, "", "UPS"

    # 4. FedEx: 12 or 15 digits
    if re.fullmatch(r"\d{12}|\d{15}", digits):
        return digits, "", "FEDEX"

    return "", "", ""


def parse_label_pdf(
    pdf_path: str | Path,
    export_png_path: str | Path | None = None,
) -> LabelInfo:
    """Decode a shipping label PDF locally (~100ms at 200 DPI, fallback 300 DPI)."""
    t0 = time.perf_counter()
    pdf_file = Path(pdf_path)
    if not pdf_file.exists():
        raise FileNotFoundError(f"Label PDF not found: {pdf_file}")

    raw_bytes = pdf_file.read_bytes()
    if raw_bytes[:4] != b"%PDF":
        raise ValueError(f"Not a valid PDF file (header={raw_bytes[:8]!r}): {pdf_file}")

    doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
    try:
        page = doc[0]
        # 1. Fast embedded text layer check (~0.5ms)
        text = page.get_text("text") or ""
        if len(text.strip()) > 30:
            compact = re.sub(r"\s+", "", text)
            m = re.search(r"(9[0-5]\d{20})", compact)
            if m:
                return LabelInfo(
                    pdf_path=str(pdf_file),
                    tracking_no=m.group(1),
                    zip5="",
                    carrier_hint="USPS",
                    raw_barcodes=[],
                    method="pdf_text",
                    elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

        # 2. Local barcode decoding (200 DPI first, then 300 DPI)
        raw_barcodes: list[str] = []
        last_png_bytes: bytes | None = None
        for dpi in (200, 300):
            pix = page.get_pixmap(dpi=dpi)
            png_bytes = pix.tobytes("png")
            last_png_bytes = png_bytes
            img = Image.open(io.BytesIO(png_bytes))
            results = zbar_decode(img)
            for r in results:
                val = r.data.decode("utf-8", errors="ignore")
                if val and val not in raw_barcodes:
                    raw_barcodes.append(val)
                tracking, zip5, carrier = extract_from_barcode_text(val)
                if tracking:
                    preview_path = None
                    if export_png_path:
                        Path(export_png_path).write_bytes(png_bytes)
                        preview_path = str(export_png_path)
                    return LabelInfo(
                        pdf_path=str(pdf_file),
                        tracking_no=tracking,
                        zip5=zip5,
                        carrier_hint=carrier,
                        raw_barcodes=raw_barcodes,
                        method=f"barcode_{dpi}dpi",
                        elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                        preview_png=preview_path,
                    )

        preview_path = None
        if export_png_path and last_png_bytes:
            Path(export_png_path).write_bytes(last_png_bytes)
            preview_path = str(export_png_path)

        return LabelInfo(
            pdf_path=str(pdf_file),
            tracking_no="",
            zip5="",
            carrier_hint="",
            raw_barcodes=raw_barcodes,
            method="barcode_not_found",
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            preview_png=preview_path,
        )
    finally:
        doc.close()
