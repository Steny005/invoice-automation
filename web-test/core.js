/* Invoice core: totals, PayNow SGQR payload, invoice HTML, invoice PDF.
   Works in the browser (globals jspdf + qrcode) and in Node for tests. */
const CORE = (() => {
  const DEFAULT_CO = {
    name: "MECPRO PTE LTD", logo: "MET",
    addr1: "9C LOK YANG WAY, #01-32", addr2: "SINGAPORE, 628630",
    tel: "68622960", reg: "201218185K", email: "mecpro@singnet.com.sg",
    bankName: "OCBC Account Number", bankAcct: "641-773569-001", bankCode: "7339",
    swift: "OCBCSGSG", bankAddr: "460 North Bridge Road #01-00 Singapore 188734",
    uen: "201218185K", currency: "S$", gst: 9,
    note1: "Any discrepancy please notify us within 7 days.",
    note2: "Any cheque should be crossed and make payable to MECPRO PTE LTD",
    sender: "contact@cristus.sg",
  };

  const num = v => { const n = parseFloat(String(v ?? "").replace(/[^0-9.\-]/g, "")); return isFinite(n) ? n : 0; };
  const r2 = n => Math.round((n + Number.EPSILON) * 100) / 100;
  const money = n => r2(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const qtyFmt = n => (Math.abs(n - Math.round(n)) < 1e-9 ? String(Math.round(n)) : String(r2(n)));
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /* A price typed by the user wins; otherwise the suggested (placeholder) price is used. */
  function effRate(it) {
    const typed = String(it.rate ?? "").trim();
    return typed !== "" ? num(typed) : num(it.suggested);
  }
  function totals(o) {
    const items = (o.items || []).map((it, i) => {
      const q = num(it.qty), rate = effRate(it);
      return { no: String(i + 1), qty: q, unit: it.unit || "", desc: it.desc || "", rate, amount: r2(q * rate),
               suggestedUsed: String(it.rate ?? "").trim() === "" && num(it.suggested) > 0 };
    });
    const sub = r2(items.reduce((s, x) => s + x.amount, 0));
    const gstRate = o.gst === "" || o.gst == null ? 9 : num(o.gst);
    const gst = r2(sub * gstRate / 100);
    return { items, sub, gstRate, gst, total: r2(sub + gst) };
  }

  /* ---- PayNow (SGQR / EMVCo merchant-presented) ---- */
  function crc16(s) {
    let crc = 0xffff;
    for (let i = 0; i < s.length; i++) {
      crc ^= s.charCodeAt(i) << 8;
      for (let b = 0; b < 8; b++) crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
    }
    return crc.toString(16).toUpperCase().padStart(4, "0");
  }
  const tlv = (id, v) => id + String(v.length).padStart(2, "0") + v;
  function paynow(uen, amount, name, ref) {
    const acct = tlv("00", "SG.PAYNOW") + tlv("01", "2") + tlv("02", String(uen).trim()) + tlv("03", "0");
    const clean = s => String(s || "").replace(/[^A-Za-z0-9 .\-]/g, "").slice(0, 25);
    let p = tlv("00", "01") + tlv("01", "12") + tlv("26", acct) + tlv("52", "0000") + tlv("53", "702") +
      tlv("54", r2(amount).toFixed(2)) + tlv("58", "SG") + tlv("59", clean(name) || "MERCHANT") + tlv("60", "Singapore");
    const r = clean(ref).replace(/ /g, "");
    if (r) p += tlv("62", tlv("01", r));
    p += "6304";
    return p + crc16(p);
  }
  function qrMatrix(text, qrcodeLib) {
    const q = qrcodeLib(0, "M"); q.addData(text); q.make();
    const n = q.getModuleCount(), m = [];
    for (let r = 0; r < n; r++) { const row = []; for (let c = 0; c < n; c++) row.push(q.isDark(r, c)); m.push(row); }
    return m;
  }

  function meta(o) {
    return [
      ["Invoice Date", o.date], ["Invoice No.", o.invNo || o.doNo], ["DO No.", o.doNo],
      ["P.O. No.", o.poNo], ["Terms", o.terms || "C.O.D"], ["Due Date", o.due || o.date],
    ];
  }
  function bankLines(co) {
    return [`${co.bankName} : ${co.bankAcct}`, `Bank Code : ${co.bankCode}`, `Swift code : ${co.swift}`,
      `Address : ${co.bankAddr}`, `PayNow UEN : ${co.uen}`];
  }

  /* ---- Invoice as HTML (screen preview + email body; inline styles only) ---- */
  function invoiceHTML(o, co, qrSvg) {
    const t = totals(o), cur = esc(co.currency);
    const B = "border:1px solid #222;", td = "padding:5px 7px;font-size:12px;vertical-align:top;";
    const rows = t.items.map(x => `<tr>
      <td style="${td}text-align:center">${x.no}</td><td style="${td}text-align:center">${qtyFmt(x.qty)}</td>
      <td style="${td}text-align:center">${esc(x.unit)}</td>
      <td style="${td}white-space:pre-line">${esc(x.desc)}</td>
      <td style="${td}text-align:right">${money(x.rate)}</td><td style="${td}text-align:right">${money(x.amount)}</td></tr>`).join("");
    const mrows = meta(o).map(([k, v], i) => `<tr><td style="${td}${B}width:38%">${k}</td><td style="${td}${B}${i === 1 || i === 2 ? "font-weight:700" : ""}">${esc(v)}</td></tr>`).join("");
    return `<div style="font-family:Helvetica,Arial,sans-serif;color:#111;background:#fff;max-width:760px;margin:0 auto;padding:24px;">
<table style="width:100%;border-collapse:collapse"><tr>
<td style="vertical-align:top;width:64px"><div style="border:2px solid #111;font-weight:800;font-size:18px;padding:6px 8px;text-align:center">${esc(co.logo)}</div></td>
<td style="vertical-align:top;padding-left:10px;font-size:11px;line-height:1.45"><div style="font-size:19px;font-weight:800">${esc(co.name)}</div>${esc(co.addr1)}<br>${esc(co.addr2)}<br>Tel : ${esc(co.tel)}<br>Company &amp; GST Reg No : ${esc(co.reg)}</td>
<td style="vertical-align:bottom;text-align:right;font-size:22px;font-weight:800;white-space:nowrap">TAX INVOICE</td></tr></table>
<table style="width:100%;border-collapse:collapse;margin-top:14px;${B}"><tr>
<td style="${td}${B}width:58%;line-height:1.5"><b>${esc(o.custName)}</b><br><span style="white-space:pre-line">${esc(o.custAddr)}</span>${o.attn ? `<br><br>Attn : ${esc(o.attn)}` : ""}</td>
<td style="padding:0;vertical-align:top"><table style="width:100%;border-collapse:collapse">${mrows}</table></td></tr></table>
<table style="width:100%;border-collapse:collapse;margin-top:8px;${B}">
<tr style="background:#f2f2f2">${["Item", "Qty", "Unit", "Description", "Rate", "Amount"].map(h => `<th style="${td}${B}font-weight:700">${h}</th>`).join("")}</tr>
${rows}<tr><td colspan="6" style="height:40px;border-top:1px solid #ddd"></td></tr></table>
<table style="width:100%;border-collapse:collapse;margin-top:8px;${B}"><tr>
<td style="${td}font-size:11px;line-height:1.55">This is an electronically generated document, no signature is required.<br><br>${bankLines(co).map(esc).join("<br>")}</td>
<td style="${td}text-align:center;width:110px">${qrSvg ? `<div style="font-size:8px;font-weight:700">${esc(co.name)}</div>${qrSvg}<div style="font-size:8px;font-weight:700">SCAN TO PAY</div>` : ""}</td>
<td style="padding:0;width:34%;vertical-align:top;border-left:1px solid #222"><table style="width:100%;border-collapse:collapse">
<tr><td style="${td}${B}">Sub Total</td><td style="${td}${B}text-align:right">${cur}${money(t.sub)}</td></tr>
<tr><td style="${td}${B}">GST ${t.gstRate}%</td><td style="${td}${B}text-align:right">${cur}${money(t.gst)}</td></tr>
<tr><td style="${td}${B}font-weight:800;font-size:14px">TOTAL</td><td style="${td}${B}text-align:right;font-weight:800;font-size:14px">${cur}${money(t.total)}</td></tr></table></td></tr></table>
<p style="font-size:11px;margin:10px 0 2px">${esc(co.note1)}</p><p style="font-size:11px;margin:0">${esc(co.note2)}</p></div>`;
  }

  function qrSvg(matrix, px) {
    const n = matrix.length, q = 1, cell = px / (n + 2 * q);
    let r = "";
    matrix.forEach((row, y) => row.forEach((d, x) => { if (d) r += `<rect x="${((x + q) * cell).toFixed(2)}" y="${((y + q) * cell).toFixed(2)}" width="${(cell + 0.05).toFixed(2)}" height="${(cell + 0.05).toFixed(2)}"/>`; }));
    return `<svg xmlns="http://www.w3.org/2000/svg" width="${px}" height="${px}" viewBox="0 0 ${px} ${px}" style="background:#fff;display:block;margin:3px auto"><g fill="#000">${r}</g></svg>`;
  }

  /* ---- Invoice PDF (A4, vector) — geometry matches the reference tax invoice ---- */
  function invoicePDF(o, co, jsPDF, qrcodeLib) {
    const H = 841.89, W = 595.28, Y = y => H - y;
    const d = new jsPDF({ unit: "pt", format: "a4", compress: true });
    const t = totals(o);
    const L = 42, R = W - 42, WD = R - L;
    const txt = (x, y, s, size = 9, bold = false, align = "left") => {
      d.setFont("helvetica", bold ? "bold" : "normal"); d.setFontSize(size);
      d.text(String(s ?? ""), x, Y(y), { align });
    };
    const line = (x1, y1, x2, y2) => d.line(x1, Y(y1), x2, Y(y2));
    const rect = (x, y, w, h) => d.rect(x, Y(y + h), w, h);
    const wrap = (s, w, size) => { d.setFontSize(size); return String(s || "").split("\n").flatMap(l => l.trim() ? d.splitTextToSize(l, w) : [""]); };

    d.setDrawColor(20); d.setLineWidth(1.6); rect(L, 760, 48, 30);
    txt(L + 24, 770, co.logo, 14, true, "center");
    const cx = L + 56;
    txt(cx, 780, co.name, 14.5, true); txt(cx, 768, co.addr1, 8.2); txt(cx, 757, co.addr2, 8.2);
    txt(cx, 746, `Tel : ${co.tel}`, 8.2); txt(cx, 735, `Company & GST Reg No : ${co.reg}`, 8.2);
    txt(R, 738, "TAX INVOICE", 17, true, "right");

    const mT = 722, mB = 614, sx = 342, lx = 428;
    d.setLineWidth(0.8); rect(L, mB, WD, mT - mB); line(sx, mB, sx, mT); line(lx, mB, lx, mT);
    let cy = mT - 15;
    wrap(o.custName, sx - L - 14, 9.2).forEach(l => { txt(L + 6, cy, l, 9.2, true); cy -= 12; });
    cy -= 1;
    for (const l of wrap(o.custAddr, sx - L - 14, 8.8)) { if (cy < mB + 22) break; txt(L + 6, cy, l, 8.8); cy -= 12; }
    if ((o.attn || "").trim()) txt(L + 6, mB + 8, `Attn : ${o.attn.trim()}`, 8.8);
    const mr = meta(o), rh = (mT - mB) / mr.length;
    mr.forEach(([k, v], i) => {
      const top = mT - i * rh; if (i) line(sx, top, R, top);
      txt(sx + 6, top - 12.5, k, 8.5); txt(lx + 6, top - 12.5, v || "", 8.5, i === 1 || i === 2);
    });

    const tT = 606, hh = 20, tB = 244;
    rect(L, tB, WD, tT - tB); line(L, tT - hh, R, tT - hh);
    const col = [L, L + 34, L + 74, L + 124, L + 394, L + 452, R];
    col.slice(1, -1).forEach(x => line(x, tB, x, tT));
    ["Item", "Qty", "Unit", "Description", "Rate", "Amount"].forEach((h, i) => txt((col[i] + col[i + 1]) / 2, tT - 13.5, h, 8.8, true, "center"));
    let iy = tT - hh - 15;
    for (const x of t.items) {
      if (iy < tB + 16) break;
      txt((col[0] + col[1]) / 2, iy, x.no, 8.8, false, "center");
      txt((col[1] + col[2]) / 2, iy, qtyFmt(x.qty), 8.8, false, "center");
      txt((col[2] + col[3]) / 2, iy, x.unit, 8.8, false, "center");
      txt(col[5] - 6, iy, money(x.rate), 8.8, false, "right");
      txt(col[6] - 6, iy, money(x.amount), 8.8, false, "right");
      for (const l of wrap(x.desc, col[4] - col[3] - 12, 8.8)) { if (iy < tB + 12) break; txt(col[3] + 6, iy, l, 8.8); iy -= 12.5; }
      iy -= 8;
    }

    const bT = 238, bM = 124, tsx = col[4], tvx = col[5];
    rect(L, bM, WD, bT - bM); line(tsx, bM, tsx, bT); line(tvx, bM, tvx, bT);
    const trh = (bT - bM) / 3;
    [["Sub Total", t.sub, false], [`GST ${t.gstRate}%`, t.gst, false], ["TOTAL", t.total, true]].forEach(([lb, v, b], i) => {
      const top = bT - i * trh; if (i) line(tsx, top, R, top);
      const ty = top - trh / 2 - 3.5;
      txt(tsx + 6, ty, lb, b ? 9.5 : 9, b); txt(R - 6, ty, co.currency + money(v), b ? 9.5 : 9, b, "right");
    });
    txt(L + 6, bT - 14, "This is an electronically generated document, no signature is required.", 7.6);
    let by = bT - 32;
    bankLines(co).forEach(bl => wrap(bl, tsx - L - 94, 7.6).forEach(l => { txt(L + 6, by, l, 7.6); by -= 11.5; }));

    if (co.uen && qrcodeLib) {
      const qs = 66, qx = tsx - qs - 10, qy = bM + 18;
      const m = qrMatrix(paynow(co.uen, t.total, co.name, o.invNo || o.doNo), qrcodeLib);
      const n = m.length, cell = qs / (n + 2);
      d.setFillColor(0);
      m.forEach((row, r) => row.forEach((dk, c) => { if (dk) d.rect(qx + (c + 1) * cell, Y(qy + qs - (r + 1) * cell), cell + 0.05, cell + 0.05, "F"); }));
      txt(qx + qs / 2, qy + qs + 5, co.name, 6, true, "center");
      txt(qx + qs / 2, qy - 9, "SCAN TO PAY", 6.2, true, "center");
    }
    txt(L + 2, bM - 16, co.note1, 7.8); txt(L + 2, bM - 29, co.note2, 7.8);
    return d;
  }

  return { DEFAULT_CO, num, r2, money, qtyFmt, esc, effRate, totals, crc16, paynow, qrMatrix, qrSvg, invoiceHTML, invoicePDF };
})();
if (typeof module !== "undefined") module.exports = CORE;
