from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pypdfium2 as pdfium
from fastapi.testclient import TestClient

from backend.main import app


def run_tests() -> None:
    client = TestClient(app)

    # 1. Health & Stats
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/stats").status_code == 200

    # 2. Load Sample DO (runs real extractor on sample_do_mecpro.jpg)
    r1 = client.post("/api/orders/load-sample")
    assert r1.status_code == 200, r1.text
    o1 = r1.json()
    oid1 = o1["id"]
    print(
        f"[1] Loaded sample order id={oid1}, engine={o1['extraction_engine']}, "
        f"do_no={o1['do_no']!r}, invoice_no={o1['invoice_no']!r}, "
        f"order_date={o1['order_date']!r}, attn={o1['customer_attn']!r}, "
        f"customer={o1['customer_name']!r}, total={o1['total_amount']}"
    )
    assert o1["do_no"] == "25298", f"Expected do_no='25298', got {o1['do_no']!r}"
    assert o1["invoice_no"] == "25298", f"Expected invoice_no='25298', got {o1['invoice_no']!r}"
    assert o1["order_date"] == "10.12.2026", f"Expected order_date='10.12.2026', got {o1['order_date']!r}"
    assert o1["due_date"] == "10.12.2026", f"Expected due_date='10.12.2026', got {o1['due_date']!r}"
    assert o1["terms"] == "C.O.D", f"Expected terms='C.O.D', got {o1['terms']!r}"
    assert o1["customer_name"] == "STANDARD NON-DESTRUCTIVE TESTING PTE LTD"
    assert o1["customer_attn"] == "Mr Arun", f"Expected customer_attn='Mr Arun', got {o1['customer_attn']!r}"
    # Cost was NOT on the DO: rate/total remain 0 until user confirms/edits, while suggested_rate holds placeholder
    assert o1["total_amount"] == 0.0, f"Expected total_amount=0.0 before rate entry, got {o1['total_amount']}"
    assert o1["line_items"][0]["rate"] == 0.0
    assert o1["line_items"][0]["suggested_rate"] == 75.0

    # 3. Edit Order (User review & edit on dashboard)
    edit_payload = {
        "do_no": "25298",
        "invoice_no": "25298",
        "po_no": "",
        "order_date": "10.12.2026",
        "due_date": "10.12.2026",
        "terms": "C.O.D",
        "customer_name": "STANDARD NON-DESTRUCTIVE TESTING PTE LTD",
        "customer_address": "5 Soon Lee Street\n#04-30&31, Pioneer Point,\nSingapore 627607",
        "customer_attn": "Mr Arun",
        "customer_email": "accounts@standardndt.example.com",
        "gst_rate": 9.0,
        "rotation_deg": 90,
        "notes": "",
        "line_items": [
            {
                "item_no": "1",
                "qty": 2,
                "unit": "notches",
                "description": "Machining notch - 2 places\nSize : 1.5 x 1mm x 7mm Notch",
                "rate": 75.00,
                "amount": 150.00,
            }
        ],
    }
    r2 = client.put(f"/api/orders/{oid1}", json=edit_payload)
    assert r2.status_code == 200, r2.text
    o2 = r2.json()
    assert o2["subtotal"] == 150.0
    assert o2["gst_amount"] == 13.5
    assert o2["total_amount"] == 163.5
    print(f"[2] Edited order id={oid1}: subtotal={o2['subtotal']}, gst={o2['gst_amount']}, total={o2['total_amount']}")

    # 4. Approve -> Generate Tax Invoice PDF + Draft/Send Email
    demo = bool(client.get("/api/health").json().get("demo_mode"))
    r3 = client.post(f"/api/orders/{oid1}/approve", json={"send_email": not demo})
    assert r3.status_code == 200, r3.text
    res3 = r3.json()
    print(
        f"[3] Approved in {res3['elapsed_ms']} ms -> pdf={res3['pdf_url']}, "
        f"email_status={res3['email']['status']} ({res3['email']['message']})"
    )

    # Price used on the invoice is remembered for the next DO of the same item
    rates = {r["keyword"]: r["default_rate"] for r in client.get("/api/rate-card").json()}
    assert rates.get("Machining notch - 2 places") == 75.0, rates

    # 5. Download PDF + Preview HTML
    r_prev = client.get(f"/api/orders/{oid1}/invoice-preview")
    assert r_prev.status_code == 200 and "TAX INVOICE" in r_prev.text

    r_pdf = client.get(f"/api/orders/{oid1}/invoice-pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
    assert r_pdf.content.startswith(b"%PDF-1.4")

    # Render generated PDF page 1 to PNG for visual verification
    pdf_doc = pdfium.PdfDocument(r_pdf.content)
    pil_img = pdf_doc[0].render(scale=2.0).to_pil()
    out_png = ROOT / "data" / "rendered_invoice.png"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    pil_img.save(out_png)
    print(f"[4] Rendered PDF to {out_png} ({pil_img.size})")
    try:
        import cv2, numpy as np
        arr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
        crop = cv2.resize(arr[1250:1420, 700:880], None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
        crop = cv2.copyMakeBorder(crop, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        decoded = cv2.QRCodeDetector().detectAndDecode(crop)[0]
        assert decoded.startswith("000201") and "SG.PAYNOW" in decoded and "5406163.50" in decoded, decoded
        print(f"[4b] PayNow QR decodes: {decoded}")
    except ImportError:
        print("[4b] opencv not installed; skipped QR decode check")

    # 6. Test Reject workflow
    r4 = client.post("/api/orders/load-sample")
    assert r4.status_code == 200
    oid2 = r4.json()["id"]
    r5 = client.post(f"/api/orders/{oid2}/reject", json={"reason": "Wrong quantity"})
    assert r5.status_code == 200 and r5.json()["status"] == "rejected"
    print(f"[5] Rejected order id={oid2}: reason={r5.json()['rejection_reason']!r}")

    # Clean up test orders from DB (keep generated PDF / outbox clean or remove test rows)
    client.delete(f"/api/orders/{oid1}")
    client.delete(f"/api/orders/{oid2}")
    print("ALL END-TO-END WORKFLOW TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
