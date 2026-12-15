"""PayNow (SGQR) payloads and QR code matrices for the Tax Invoice.

The QR encoding is done by `segno` (pure Python, no binary dependencies), which
supports every QR version, so long SGQR payloads are never truncated.
"""

from __future__ import annotations

import re

import segno


def _tlv(tag: str, value: str) -> str:
    return f"{tag}{len(value):02d}{value}"


def _crc16_ccitt(data: str) -> str:
    crc = 0xFFFF
    for ch in data.encode("ascii", "replace"):
        crc ^= ch << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def paynow_payload(uen: str, amount: float, merchant_name: str, reference: str = "") -> str:
    """Build a PayNow-to-UEN SGQR payload (EMVCo merchant-presented QR).

    Banking apps in Singapore read the UEN, the fixed amount and the bill reference
    from this payload. The amount is not editable by the payer.
    """
    clean = lambda s: re.sub(r"[^A-Za-z0-9 .\-]", "", str(s or ""))[:25]
    account = _tlv("00", "SG.PAYNOW") + _tlv("01", "2") + _tlv("02", str(uen).strip()) + _tlv("03", "0")
    payload = (
        _tlv("00", "01")
        + _tlv("01", "12")
        + _tlv("26", account)
        + _tlv("52", "0000")
        + _tlv("53", "702")
        + _tlv("54", f"{round(float(amount), 2):.2f}")
        + _tlv("58", "SG")
        + _tlv("59", clean(merchant_name) or "MERCHANT")
        + _tlv("60", "Singapore")
    )
    ref = clean(reference).replace(" ", "")
    if ref:
        payload += _tlv("62", _tlv("01", ref))
    payload += "6304"
    return payload + _crc16_ccitt(payload)


def make_qr_matrix(text: str) -> list[list[int]]:
    """Return the QR module matrix (1 = dark) without a quiet zone."""
    qr = segno.make_qr(text, error="m", boost_error=False)
    return [[1 if cell else 0 for cell in row] for row in qr.matrix]


def qr_to_svg(text: str, box_px: int = 96) -> str:
    mat = make_qr_matrix(text)
    n = len(mat)
    quiet = 2
    total = n + quiet * 2
    rects = []
    for r in range(n):
        for c in range(n):
            if mat[r][c]:
                rects.append(f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{box_px}" height="{box_px}" '
        f'viewBox="0 0 {total} {total}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(rects)}</g></svg>'
    )
