"""Pure-Python Vector A4 Tax Invoice PDF & HTML Preview Generator.

Generates crisp, selectable-text A4 PDFs matching the MECPRO PTE LTD Tax Invoice
layout without external binary dependencies.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from .config import INVOICE_DIR
from .qr_gen import make_qr_matrix, paynow_payload as _paynow, qr_to_svg


A4_W = 595.28
A4_H = 841.89


def _pdf_escape(text: str) -> str:
    # Convert non-latin1 safely and escape PDF literal parentheses/backslashes
    clean = text.encode("latin-1", "replace").decode("latin-1")
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _approx_text_width(text: str, size: float, bold: bool = False) -> float:
    # Approximate Helvetica average glyph widths for right-alignment & wrapping
    narrow = set("ilI.,:;!'| ")
    wide = set("MWQGCD@%#")
    factor = 1.05 if bold else 1.0
    total = 0.0
    for ch in text:
        if ch in narrow:
            total += 0.28
        elif ch in wide:
            total += 0.72
        elif ch.isupper():
            total += 0.64
        elif ch.isdigit():
            total += 0.556
        else:
            total += 0.51
    return total * size * factor


def _wrap_text(text: str, max_width: float, size: float, bold: bool = False) -> list[str]:
    out: list[str] = []
    for raw_line in (text or "").splitlines():
        words = raw_line.split()
        if not words:
            out.append("")
            continue
        cur = words[0]
        for w in words[1:]:
            candidate = f"{cur} {w}"
            if _approx_text_width(candidate, size, bold) <= max_width:
                cur = candidate
            else:
                out.append(cur)
                cur = w
        out.append(cur)
    return out or [""]


def _fmt_qty(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}"


def _fmt_money(val: float) -> str:
    return f"{val:,.2f}"


class _PdfCanvas:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def set_line_width(self, w: float) -> None:
        self.ops.append(f"{w:.2f} w")

    def set_stroke_gray(self, g: float) -> None:
        self.ops.append(f"{g:.2f} G")

    def set_fill_gray(self, g: float) -> None:
        self.ops.append(f"{g:.2f} g")

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.ops.append(f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")

    def rect(self, x: float, y: float, w: float, h: float, fill: bool = False, stroke: bool = True) -> None:
        op = "B" if (fill and stroke) else ("f" if fill else "S")
        self.ops.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re {op}")

    def text(self, x: float, y: float, txt: str, size: float = 9.0, bold: bool = False) -> None:
        font = "/F2" if bold else "/F1"
        self.ops.append(f"BT {font} {size:.2f} Tf {x:.2f} {y:.2f} Td ({_pdf_escape(txt)}) Tj ET")

    def text_right(self, x_right: float, y: float, txt: str, size: float = 9.0, bold: bool = False) -> None:
        w = _approx_text_width(txt, size, bold)
        self.text(x_right - w, y, txt, size=size, bold=bold)

    def text_center(self, x_center: float, y: float, txt: str, size: float = 9.0, bold: bool = False) -> None:
        w = _approx_text_width(txt, size, bold)
        self.text(x_center - w / 2.0, y, txt, size=size, bold=bold)

    def draw_qr(self, x: float, y: float, size_pt: float, payload: str) -> None:
        mat = make_qr_matrix(payload)
        n = len(mat)
        quiet = 1
        cell = size_pt / float(n + quiet * 2)
        self.set_fill_gray(1.0)
        self.rect(x, y, size_pt, size_pt, fill=True, stroke=False)
        self.set_fill_gray(0.0)
        for r in range(n):
            for c in range(n):
                if mat[r][c]:
                    rx = x + (c + quiet) * cell
                    ry = y + size_pt - (r + quiet + 1) * cell
                    self.ops.append(f"{rx:.2f} {ry:.2f} {cell + 0.05:.2f} {cell + 0.05:.2f} re f")

    def build_pdf(self) -> bytes:
        stream = "\n".join(self.ops).encode("latin-1")
        objs: list[bytes] = []

        # 1: Catalog
        objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        # 2: Pages
        objs.append(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
        # 3: Page
        objs.append(
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {A4_W:.2f} {A4_H:.2f}] "
            f"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n".encode("ascii")
        )
        # 4: Helvetica
        objs.append(
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n"
        )
        # 5: Helvetica-Bold
        objs.append(
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>\nendobj\n"
        )
        # 6: Content stream
        objs.append(
            f"6 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        )

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for obj in objs:
            offsets.append(len(out))
            out.extend(obj)

        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(out)


def generate_invoice_pdf(order: dict[str, Any], settings: dict[str, str], output_path: Path | None = None) -> Path:
    if output_path is None:
        safe_no = "".join(c for c in str(order.get("invoice_no") or order["id"]) if c.isalnum() or c in "-_")
        output_path = INVOICE_DIR / f"TAX_INVOICE_{safe_no or order['id']}.pdf"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    c = _PdfCanvas()
    left = 42.0
    right = A4_W - 42.0
    width = right - left

    # --- Header: Logo Box + Company Info + TAX INVOICE ---
    c.set_stroke_gray(0.1)
    c.set_fill_gray(0.05)
    c.set_line_width(1.6)
    c.rect(left, 760, 48, 30, fill=False, stroke=True)
    c.text_center(left + 24, 770, settings.get("company_logo_text", "MET"), size=14, bold=True)

    comp_x = left + 56
    c.text(comp_x, 780, settings.get("company_name", "MECPRO PTE LTD"), size=14.5, bold=True)
    c.text(comp_x, 768, settings.get("company_address_1", ""), size=8.2)
    c.text(comp_x, 757, settings.get("company_address_2", ""), size=8.2)
    c.text(comp_x, 746, f"Tel : {settings.get('company_tel', '')}", size=8.2)
    c.text(comp_x, 735, f"Company & GST Reg No : {settings.get('company_reg_no', '')}", size=8.2)

    c.text_right(right, 738, "TAX INVOICE", size=17, bold=True)

    # --- Metadata Box (Top: 722 -> 614) ---
    meta_top = 722.0
    meta_bot = 614.0
    split_x = 342.0
    label_split_x = 428.0
    c.set_line_width(0.8)
    c.rect(left, meta_bot, width, meta_top - meta_bot)
    c.line(split_x, meta_bot, split_x, meta_top)
    c.line(label_split_x, meta_bot, label_split_x, meta_top)

    # Customer left block
    cy = meta_top - 15
    c.text(left + 6, cy, str(order.get("customer_name") or ""), size=9.2, bold=True)
    cy -= 13
    for addr_line in _wrap_text(str(order.get("customer_address") or ""), split_x - left - 14, 8.8):
        if cy < meta_bot + 22:
            break
        c.text(left + 6, cy, addr_line, size=8.8)
        cy -= 12
    attn = str(order.get("customer_attn") or "").strip()
    if attn:
        c.text(left + 6, meta_bot + 8, f"Attn : {attn}", size=8.8)

    # Right 6-row invoice metadata table
    meta_rows = [
        ("Invoice Date", str(order.get("order_date") or "")),
        ("Invoice No.", str(order.get("invoice_no") or order.get("do_no") or "")),
        ("DO No.", str(order.get("do_no") or "")),
        ("P.O. No.", str(order.get("po_no") or "")),
        ("Terms", str(order.get("terms") or "C.O.D")),
        ("Due Date", str(order.get("due_date") or order.get("order_date") or "")),
    ]
    row_h = (meta_top - meta_bot) / len(meta_rows)
    for idx, (k, v) in enumerate(meta_rows):
        ry_top = meta_top - idx * row_h
        if idx > 0:
            c.line(split_x, ry_top, right, ry_top)
        ty = ry_top - 12.5
        c.text(split_x + 6, ty, k, size=8.5)
        c.text(label_split_x + 6, ty, v, size=8.5, bold=(idx in (1, 2)))

    # --- Line Items Table (606 -> 244) ---
    tbl_top = 606.0
    hdr_h = 20.0
    tbl_bot = 244.0
    c.rect(left, tbl_bot, width, tbl_top - tbl_bot)
    c.line(left, tbl_top - hdr_h, right, tbl_top - hdr_h)

    # Column boundaries: Item | Qty | Unit | Description | Rate | Amount
    col_x = [left, left + 34, left + 74, left + 124, left + 394, left + 452, right]
    for cx in col_x[1:-1]:
        c.line(cx, tbl_bot, cx, tbl_top)

    headers = ["Item", "Qty", "Unit", "Description", "Rate", "Amount"]
    for i, h_txt in enumerate(headers):
        center = (col_x[i] + col_x[i + 1]) / 2.0
        c.text_center(center, tbl_top - 13.5, h_txt, size=8.8, bold=True)

    # Render items inside table
    iy = tbl_top - hdr_h - 15
    for idx, item in enumerate(order.get("line_items", []), start=1):
        if iy < tbl_bot + 16:
            break
        item_no = str(item.get("item_no") or idx)
        qty_str = _fmt_qty(float(item.get("qty") or 0))
        unit_str = str(item.get("unit") or "")
        rate_str = _fmt_money(float(item.get("rate") or 0))
        amt_str = _fmt_money(float(item.get("amount") or 0))

        c.text_center((col_x[0] + col_x[1]) / 2.0, iy, item_no, size=8.8)
        c.text_center((col_x[1] + col_x[2]) / 2.0, iy, qty_str, size=8.8)
        c.text_center((col_x[2] + col_x[3]) / 2.0, iy, unit_str, size=8.8)
        c.text_right(col_x[5] - 6, iy, rate_str, size=8.8)
        c.text_right(col_x[6] - 6, iy, amt_str, size=8.8)

        desc_lines = _wrap_text(str(item.get("description") or ""), col_x[4] - col_x[3] - 12, 8.8)
        for d_line in desc_lines:
            if iy < tbl_bot + 12:
                break
            c.text(col_x[3] + 6, iy, d_line, size=8.8)
            iy -= 12.5
        iy -= 8

    # --- Bottom Summary & Payment Box (238 -> 124) ---
    bot_top = 238.0
    bot_mid_y = 124.0
    totals_split_x = col_x[4]  # align left edge of Sub Total box with Rate column
    totals_val_x = col_x[5]

    c.rect(left, bot_mid_y, width, bot_top - bot_mid_y)
    c.line(totals_split_x, bot_mid_y, totals_split_x, bot_top)
    c.line(totals_val_x, bot_mid_y, totals_val_x, bot_top)

    # Totals rows (3 rows)
    t_row_h = (bot_top - bot_mid_y) / 3.0
    currency = settings.get("currency_symbol", "S$")
    gst_rate = float(order.get("gst_rate", 9.0))
    gst_label = f"GST {int(gst_rate) if gst_rate.is_integer() else gst_rate}%"

    totals_rows = [
        ("Sub Total", f"{currency}{_fmt_money(float(order.get('subtotal') or 0))}", False),
        (gst_label, f"{currency}{_fmt_money(float(order.get('gst_amount') or 0))}", False),
        ("TOTAL", f"{currency}{_fmt_money(float(order.get('total_amount') or 0))}", True),
    ]
    for idx, (lbl, val, is_bold) in enumerate(totals_rows):
        ry_top = bot_top - idx * t_row_h
        if idx > 0:
            c.line(totals_split_x, ry_top, right, ry_top)
        ty = ry_top - (t_row_h / 2.0) - 3.5
        c.text(totals_split_x + 6, ty, lbl, size=9.5 if is_bold else 9.0, bold=is_bold)
        c.text_right(right - 6, ty, val, size=9.5 if is_bold else 9.0, bold=is_bold)

    # Bank details + PayNow QR inside left bottom box
    c.text(left + 6, bot_top - 14, "This is an electronically generated document, no signature is required.", size=7.6)
    bank_lines = [
        f"{settings.get('bank_name', 'OCBC Account Number')} : {settings.get('bank_account', '')}",
        f"Bank Code : {settings.get('bank_code', '')}",
        f"Swift code : {settings.get('swift_code', '')}",
        f"Address : {settings.get('bank_address', '')}",
        f"PayNow UEN : {settings.get('paynow_uen', '')}",
    ]
    by = bot_top - 32
    for b_line in bank_lines:
        for wrapped in _wrap_text(b_line, totals_split_x - left - 94, 7.6):
            c.text(left + 6, by, wrapped, size=7.6)
            by -= 11.5

    # PayNow QR code on the right of the left payment box
    qr_size = 66.0
    qr_x = totals_split_x - qr_size - 10
    qr_y = bot_mid_y + 18
    paynow_payload = _paynow(
        settings.get("paynow_uen", ""),
        float(order.get("total_amount") or 0),
        settings.get("company_name", ""),
        str(order.get("invoice_no") or order.get("do_no") or ""),
    )
    c.text_center(qr_x + qr_size / 2.0, qr_y + qr_size + 5, settings.get("company_name", "MECPRO PTE LTD"), size=6.0, bold=True)
    c.draw_qr(qr_x, qr_y, qr_size, paynow_payload)
    c.text_center(qr_x + qr_size / 2.0, qr_y - 9, "SCAN TO PAY", size=6.2, bold=True)

    # --- Footer Notes ---
    c.text(left + 2, bot_mid_y - 16, settings.get("footer_note_1", "Any discrepancy please notify us within 7 days."), size=7.8)
    c.text(
        left + 2,
        bot_mid_y - 29,
        settings.get("footer_note_2", f"Any cheque should be crossed and make payable to {settings.get('company_name', '')}"),
        size=7.8,
        bold=False,
    )

    output_path.write_bytes(c.build_pdf())
    return output_path


def render_invoice_html(order: dict[str, Any], settings: dict[str, str]) -> str:
    """Render an exact HTML preview matching the generated TAX INVOICE PDF."""
    esc = html.escape
    currency = esc(settings.get("currency_symbol", "S$"))
    gst_rate = float(order.get("gst_rate", 9.0))
    gst_label = f"GST {int(gst_rate) if gst_rate.is_integer() else gst_rate}%"
    paynow_payload = _paynow(
        settings.get("paynow_uen", ""),
        float(order.get("total_amount") or 0),
        settings.get("company_name", ""),
        str(order.get("invoice_no") or order.get("do_no") or ""),
    )
    qr_svg = qr_to_svg(paynow_payload, box_px=84)

    items_html = []
    preview_sub = 0.0
    using_placeholder_totals = False
    for idx, item in enumerate(order.get("line_items", []), start=1):
        qty = float(item.get("qty") or 0)
        rate = float(item.get("rate") or 0)
        sugg = float(item.get("suggested_rate") or 0)
        is_ph = rate <= 0 and sugg > 0
        disp_rate = sugg if is_ph else rate
        disp_amt = round(qty * disp_rate, 2)
        preview_sub += disp_amt
        if is_ph:
            using_placeholder_totals = True
        cls = ' class="r ph"' if is_ph else ' class="r"'
        desc_html = "<br>".join(esc(line) for line in str(item.get("description") or "").splitlines())
        items_html.append(
            f"""
            <tr>
              <td class="c">{esc(str(item.get('item_no') or idx))}</td>
              <td class="c">{esc(_fmt_qty(qty))}</td>
              <td class="c">{esc(str(item.get('unit') or ''))}</td>
              <td>{desc_html}</td>
              <td{cls}>{esc(_fmt_money(disp_rate))}</td>
              <td{cls}>{esc(_fmt_money(disp_amt))}</td>
            </tr>
            """
        )

    preview_sub = round(preview_sub, 2)
    preview_gst = round(preview_sub * (gst_rate / 100.0), 2)
    preview_tot = round(preview_sub + preview_gst, 2)
    tot_cls = ' class="ph"' if using_placeholder_totals else ''

    addr_html = "<br>".join(esc(x) for x in str(order.get("customer_address") or "").splitlines())
    attn = str(order.get("customer_attn") or "").strip()

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: Arial, Helvetica, sans-serif; color: #111; margin: 0; padding: 20px; background: #fff; font-size: 12px; }}
  .sheet {{ max-width: 720px; margin: auto; }}
  .header {{ display: flex; justify-content: space-between; align-items: flex-end; margin-bottom: 12px; }}
  .brand {{ display: flex; gap: 12px; align-items: flex-start; }}
  .logo-box {{ border: 2.5px solid #111; border-radius: 5px; padding: 6px 10px; font-weight: 900; font-size: 18px; letter-spacing: 1px; }}
  .comp-name {{ font-size: 18px; font-weight: 800; margin-bottom: 2px; }}
  .comp-sub {{ font-size: 11px; line-height: 1.35; color: #222; }}
  .doc-title {{ font-size: 22px; font-weight: 800; letter-spacing: 0.5px; }}
  table {{ width: 100%; border-collapse: collapse; }}
  .meta-box {{ border: 1px solid #222; margin-bottom: 8px; display: grid; grid-template-columns: 1.35fr 1fr; }}
  .cust-cell {{ padding: 8px 10px; border-right: 1px solid #222; display: flex; flex-direction: column; justify-content: space-between; }}
  .meta-table td {{ border-bottom: 1px solid #222; border-right: 1px solid #222; padding: 3px 7px; font-size: 11px; }}
  .meta-table tr:last-child td {{ border-bottom: none; }}
  .meta-table td:last-child {{ border-right: none; }}
  .items-table {{ border: 1px solid #222; margin-bottom: 8px; }}
  .items-table th {{ border-bottom: 1px solid #222; border-right: 1px solid #222; padding: 5px 6px; font-size: 11.5px; background: #fafafa; }}
  .items-table td {{ border-right: 1px solid #222; padding: 7px 6px; vertical-align: top; font-size: 11.5px; }}
  .items-table th:last-child, .items-table td:last-child {{ border-right: none; }}
  .items-spacer td {{ height: 150px; }}
  .c {{ text-align: center; }}
  .r {{ text-align: right; }}
  .ph {{ color: #94a3b8; font-style: italic; }}
  .bottom-box {{ border: 1px solid #222; display: grid; grid-template-columns: 1.85fr 1fr; }}
  .bank-cell {{ padding: 8px 10px; border-right: 1px solid #222; display: flex; justify-content: space-between; align-items: flex-end; gap: 10px; }}
  .bank-info {{ font-size: 10.5px; line-height: 1.45; }}
  .qr-box {{ text-align: center; font-size: 8.5px; font-weight: 700; }}
  .totals-table td {{ border-bottom: 1px solid #222; border-right: 1px solid #222; padding: 8px 8px; font-size: 12px; }}
  .totals-table tr:last-child td {{ border-bottom: none; font-weight: 800; font-size: 13px; }}
  .totals-table td:last-child {{ border-right: none; text-align: right; }}
  .footer-notes {{ margin-top: 8px; font-size: 10.5px; line-height: 1.5; }}
</style>
</head>
<body>
<div class="sheet">
  <div class="header">
    <div class="brand">
      <div class="logo-box">{esc(settings.get("company_logo_text", "MET"))}</div>
      <div>
        <div class="comp-name">{esc(settings.get("company_name", "MECPRO PTE LTD"))}</div>
        <div class="comp-sub">
          {esc(settings.get("company_address_1", ""))}<br>
          {esc(settings.get("company_address_2", ""))}<br>
          Tel : {esc(settings.get("company_tel", ""))}<br>
          Company &amp; GST Reg No : {esc(settings.get("company_reg_no", ""))}
        </div>
      </div>
    </div>
    <div class="doc-title">TAX INVOICE</div>
  </div>

  <div class="meta-box">
    <div class="cust-cell">
      <div>
        <strong>{esc(str(order.get("customer_name") or ""))}</strong><br>
        {addr_html}
      </div>
      <div style="margin-top:8px;">{"Attn : " + esc(attn) if attn else ""}</div>
    </div>
    <table class="meta-table">
      <tr><td style="width:45%">Invoice Date</td><td>{esc(str(order.get("order_date") or ""))}</td></tr>
      <tr><td>Invoice No.</td><td><strong>{esc(str(order.get("invoice_no") or order.get("do_no") or ""))}</strong></td></tr>
      <tr><td>DO No.</td><td><strong>{esc(str(order.get("do_no") or ""))}</strong></td></tr>
      <tr><td>P.O. No.</td><td>{esc(str(order.get("po_no") or ""))}</td></tr>
      <tr><td>Terms</td><td>{esc(str(order.get("terms") or "C.O.D"))}</td></tr>
      <tr><td>Due Date</td><td>{esc(str(order.get("due_date") or order.get("order_date") or ""))}</td></tr>
    </table>
  </div>

  <table class="items-table">
    <thead>
      <tr>
        <th style="width:6%">Item</th>
        <th style="width:7%">Qty</th>
        <th style="width:10%">Unit</th>
        <th>Description</th>
        <th style="width:12%">Rate</th>
        <th style="width:14%">Amount</th>
      </tr>
    </thead>
    <tbody>
      {"".join(items_html)}
      <tr class="items-spacer"><td></td><td></td><td></td><td></td><td></td><td></td></tr>
    </tbody>
  </table>

  <div class="bottom-box">
    <div class="bank-cell">
      <div class="bank-info">
        <div style="margin-bottom:6px; color:#333;">This is an electronically generated document, no signature is required.</div>
        {esc(settings.get("bank_name", "OCBC Account Number"))} : <strong>{esc(settings.get("bank_account", ""))}</strong><br>
        Bank Code : <strong>{esc(settings.get("bank_code", ""))}</strong><br>
        Swift code : <strong>{esc(settings.get("swift_code", ""))}</strong><br>
        Address : <strong>{esc(settings.get("bank_address", ""))}</strong><br>
        PayNow UEN : <strong>{esc(settings.get("paynow_uen", ""))}</strong>
      </div>
      <div class="qr-box">
        <div>{esc(settings.get("company_name", "MECPRO PTE LTD"))}</div>
        {qr_svg}
        <div>SCAN TO PAY</div>
      </div>
    </div>
    <table class="totals-table">
      <tr><td>Sub Total</td><td{tot_cls}>{currency}{esc(_fmt_money(preview_sub if using_placeholder_totals else float(order.get("subtotal") or 0)))}</td></tr>
      <tr><td>{esc(gst_label)}</td><td{tot_cls}>{currency}{esc(_fmt_money(preview_gst if using_placeholder_totals else float(order.get("gst_amount") or 0)))}</td></tr>
      <tr><td>TOTAL</td><td{tot_cls}>{currency}{esc(_fmt_money(preview_tot if using_placeholder_totals else float(order.get("total_amount") or 0)))}</td></tr>
    </table>
  </div>

  <div class="footer-notes">
    <div>{esc(settings.get("footer_note_1", ""))}</div>
    <div>{esc(settings.get("footer_note_2", ""))}</div>
  </div>
</div>
</body>
</html>"""
