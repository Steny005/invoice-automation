"""Tests for POST /api/orders/ingest (the n8n Zoho Mail webhook). Run: python tests/test_ingest.py"""
from __future__ import annotations

import json
import pathlib
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend.main import app

PNG = (ROOT / "samples").glob("*.jpg")


def run_tests() -> None:
    client = TestClient(app)
    import backend.main as main_mod
    real_portal = main_mod._portal_extract
    # Default for these tests: the portal extractor cannot read the file, so n8n's data is used.
    main_mod._portal_extract = lambda payload, ext: None
    sample = next(PNG).read_bytes()
    msg_id = f"17{uuid.uuid4().int % 10**16:016d}"  # Zoho-style long id, kept as string

    extracted = {
        "customer_name": "STANDARD NON-DESTRUCTIVE TESTING PTE LTD",
        "customer_email": None,
        "do_number": "DO 25298",
        "currency": "SGD",
        "items": [
            {"description": "Machining notch - 2 places", "quantity": 4, "unit_price": 0},
            {"description": "Cutting service", "quantity": "2", "unit_price": "12.50"},
        ],
    }
    form = {
        "zoho_message_id": msg_id,
        "sender_email": "buyer@example.com",
        "subject": "Delivery Order DO-25298",
        "raw_ocr_text": "DELIVERY ORDER 25298 ...",
        "extracted_json": json.dumps(extracted),
        "status": "needs_review",
        "error_message": "",
        "received_time": "1765872000000",
        "attachment_name": "do_25298.jpg",
    }
    files = {"file": ("do_25298.jpg", sample, "image/jpeg")}

    # 1. Happy path
    r = client.post("/api/orders/ingest", data=form, files=files)
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["duplicate"] is False
    assert o["status"] == "pending"
    assert o["source"] == "email" and o["email_from"] == "buyer@example.com"
    assert o["do_no"] == "25298", o["do_no"]
    assert o["customer_attn"] == "Mr Arun"  # filled from customer directory
    items = o["line_items"]
    assert len(items) == 2
    assert items[0]["suggested_rate"] == 75.0  # from rate card
    assert items[1]["qty"] == 2 and items[1]["rate"] == 12.5
    assert o["subtotal"] == 25.0
    assert "SGD" in o["notes"]
    assert o["image_path"].endswith("do_25298.jpg")
    assert client.get(o["image_path"]).status_code == 200
    print(f"[1] ingest ok: order {o['id']} total={o['total_amount']}")

    # 2. Same mail + attachment again -> no second order
    r2 = client.post("/api/orders/ingest", data=form, files=files)
    assert r2.status_code == 200 and r2.json()["duplicate"] is True and r2.json()["id"] == o["id"]
    print("[2] duplicate ignored")

    # 3. Failed extraction still creates a reviewable order
    bad = {**form, "zoho_message_id": msg_id + "9", "status": "failed",
           "error_message": "OCR failed: File too large", "extracted_json": ""}
    r3 = client.post("/api/orders/ingest", data=bad, files=files)
    assert r3.status_code == 200, r3.text
    o3 = r3.json()
    assert o3["status"] == "pending" and "File too large" in o3["notes"]
    assert len(o3["line_items"]) == 1
    print("[3] failed extraction stored for manual review")

    # 3b. Portal extractor can read the file -> its data wins, even over good n8n data
    main_mod._portal_extract = lambda payload, ext: {
        "do_no": "777", "customer_name": "Fallback Customer Pte Ltd", "extraction_engine": "ocrspace+groq",
        "raw_ocr_text": "DO 777", "line_items": [{"description": "Widget", "qty": 3, "rate": 10.0}],
    }
    try:
        r3b = client.post("/api/orders/ingest", data={**form, "zoho_message_id": msg_id + "7"}, files=files)
    finally:
        main_mod._portal_extract = lambda payload, ext: None
    assert r3b.status_code == 200, r3b.text
    o3b = r3b.json()
    assert o3b["do_no"] == "777" and o3b["customer_name"] == "Fallback Customer Pte Ltd", o3b
    assert o3b["subtotal"] == 30.0 and "read by the portal extractor" in o3b["notes"]
    assert o3b["source"] == "email" and o3b["email_from"] == "buyer@example.com"
    print("[3b] portal extractor result preferred over n8n data")

    # 4. Broken JSON from the LLM
    r4 = client.post("/api/orders/ingest", data={**form, "zoho_message_id": msg_id + "8", "extracted_json": "{oops"}, files=files)
    assert r4.status_code == 200 and "not valid JSON" in r4.json()["notes"]
    print("[4] invalid extracted_json handled")

    # 5. Unsupported file type
    r5 = client.post("/api/orders/ingest", data={**form, "attachment_name": "x.docx"}, files={"file": ("x.docx", b"abc")})
    assert r5.status_code == 400
    print("[5] unsupported type rejected")

    # 6. Existing routes still registered
    paths = {(m, rt.path) for rt in app.routes for m in getattr(rt, "methods", set())}
    for need in [("POST", "/api/orders/upload"), ("POST", "/api/orders/{order_id}/approve"),
                 ("POST", "/api/orders/{order_id}/resend-email"), ("GET", "/api/orders/{order_id}/invoice-pdf")]:
        assert need in paths, need
    print("[6] upload / invoice / email routes intact")

    for oid in (o["id"], o3["id"], o3b["id"], r4.json()["id"]):
        client.delete(f"/api/orders/{oid}")
    main_mod._portal_extract = real_portal
    print("ALL INGEST TESTS PASSED")


if __name__ == "__main__":
    run_tests()
