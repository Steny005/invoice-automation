from __future__ import annotations

import json
import shutil
import os
import mimetypes
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from . import database as db
from .blob_storage import get_bytes as get_blob_bytes, put_bytes as put_blob_bytes
from .config import DATABASE_URL, DEMO_MODE, FRONTEND_DIR, INVOICE_DIR, IS_VERCEL, SAMPLES_DIR, UPLOAD_DIR
from .email_service import poll_imap_inbox, send_invoice_email
from .extractor import ITEM_CHECK_PREFIX, _enrich_with_directory_and_rates, check_line_items, extract_delivery_order, tesseract_available
from .models import (
    ApproveRequest,
    CustomerIn,
    OrderUpdate,
    RateItemIn,
    RejectRequest,
    SettingsUpdate,
)
from .pdf_generator import generate_invoice_pdf, render_invoice_html

if not IS_VERCEL or DATABASE_URL:
    db.init_db()

app = FastAPI(title="DO-to-Invoice Desktop Automation", version="1.0.0")

cors_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ALLOW_ORIGINS",
        "http://localhost:8765,http://127.0.0.1:8765",
    ).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def no_stale_frontend(request, call_next):
    """Make browsers re-check the page, JS and CSS on every load, so a deploy shows up at once."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


if not IS_VERCEL:
    app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
    app.mount("/invoices", StaticFiles(directory=str(INVOICE_DIR)), name="invoices")
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def create_invoice_file(order: dict[str, Any], settings: dict[str, str]) -> tuple[Path, str]:
    if IS_VERCEL:
        require_serverless_blob()
        safe_no = "".join(c for c in str(order.get("invoice_no") or order["id"]) if c.isalnum() or c in "-_")
        filename = f"TAX_INVOICE_{safe_no or order['id']}_{uuid.uuid4().hex[:8]}.pdf"
        temp_path = Path(tempfile.gettempdir()) / filename
        pdf_path = generate_invoice_pdf(order, settings, temp_path)
        blob_key = f"invoices/{filename}"
        put_blob_bytes(blob_key, pdf_path.read_bytes(), "application/pdf")
        return pdf_path, f"/api/files/{blob_key}"
    pdf_path = generate_invoice_pdf(order, settings)
    return pdf_path, f"/invoices/{pdf_path.name}"


def require_serverless_ocr() -> None:
    has_key = (
        os.getenv("OPENAI_API_KEY", "").strip()
        or os.getenv("ANTHROPIC_API_KEY", "").strip()
        or os.getenv("OCRSPACE_API_KEY", "").strip()
    )
    if (IS_VERCEL or DEMO_MODE) and not has_key and not tesseract_available():
        raise HTTPException(
            status_code=503,
            detail="No OCR available: install Tesseract or set ANTHROPIC_API_KEY / OPENAI_API_KEY in the hosting provider's Environment Variables.",
        )


def require_serverless_blob() -> None:
    if IS_VERCEL and not (
        os.getenv("BLOB_READ_WRITE_TOKEN")
        or (os.getenv("VERCEL_OIDC_TOKEN") and os.getenv("BLOB_STORE_ID"))
    ):
        raise HTTPException(
            status_code=503,
            detail="Connect a Vercel Blob store and enable its read-write token for this project.",
        )


def block_demo_email() -> None:
    if DEMO_MODE and not os.getenv("ALLOW_DEMO_EMAIL", "").lower() == "true":
        raise HTTPException(status_code=403, detail="Email sending is disabled in the public demo.")


def extract_document(file_path: Path) -> dict[str, Any]:
    try:
        return extract_delivery_order(file_path)
    except RuntimeError as exc:
        if IS_VERCEL or DEMO_MODE:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        raise


@app.get("/", response_class=HTMLResponse)
def serve_dashboard() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    if IS_VERCEL and not DATABASE_URL:
        return {"status": "configuration_required", "detail": "Connect a Postgres database by setting DATABASE_URL."}
    return {"status": "ok", "demo_mode": DEMO_MODE}


@app.get("/api/stats")
def stats() -> dict[str, Any]:
    return db.get_stats()


@app.get("/api/orders")
def list_orders(status: str = "all", search: str = "") -> list[dict[str, Any]]:
    return db.list_orders(status=status, search=search)


@app.get("/api/orders/{order_id}")
def get_order(order_id: int) -> dict[str, Any]:
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.post("/api/orders/upload")
async def upload_do(file: UploadFile = File(...)) -> dict[str, Any]:
    require_serverless_ocr()
    require_serverless_blob()
    orig_name = Path(file.filename or "delivery_order.jpg").name
    ext = Path(orig_name).suffix.lower() or ".jpg"
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf"}:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")

    dest_name = f"do_{uuid.uuid4().hex[:8]}_{orig_name}"
    if IS_VERCEL:
        payload = await file.read()
        blob_key = f"uploads/{dest_name}"
        put_blob_bytes(blob_key, payload, file.content_type or mimetypes.guess_type(dest_name)[0] or "application/octet-stream")
        with tempfile.NamedTemporaryFile(suffix=ext) as temp_file:
            temp_file.write(payload)
            temp_file.flush()
            extracted = extract_document(Path(temp_file.name))
        image_url = f"/api/files/{blob_key}"
    else:
        dest_path = UPLOAD_DIR / dest_name
        with dest_path.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        extracted = extract_document(dest_path)
        image_url = f"/uploads/{dest_name}"
    extracted.update(
        {
            "source": "upload",
            "source_filename": orig_name,
            "image_path": image_url,
            "status": "pending",
        }
    )
    return db.create_order(extracted)


@app.post("/api/orders/load-sample")
def load_sample_do() -> dict[str, Any]:
    require_serverless_ocr()
    require_serverless_blob()
    sample_path = SAMPLES_DIR / "sample_do_mecpro.jpg"
    if not sample_path.exists():
        raise HTTPException(status_code=404, detail="Sample DO image not found")

    dest_name = f"sample_{uuid.uuid4().hex[:6]}_mecpro_do.jpg"
    if IS_VERCEL:
        payload = sample_path.read_bytes()
        blob_key = f"uploads/{dest_name}"
        put_blob_bytes(blob_key, payload, "image/jpeg")
        with tempfile.NamedTemporaryFile(suffix=".jpg") as temp_file:
            temp_file.write(payload)
            temp_file.flush()
            extracted = extract_document(Path(temp_file.name))
        image_url = f"/api/files/{blob_key}"
    else:
        dest_path = UPLOAD_DIR / dest_name
        shutil.copy2(sample_path, dest_path)
        extracted = extract_document(dest_path)
        image_url = f"/uploads/{dest_name}"
    extracted.update(
        {
            "source": "sample",
            "source_filename": "sample_do_mecpro.jpg",
            "image_path": image_url,
            "status": "pending",
        }
    )
    return db.create_order(extracted)


INGEST_EXTS = {".jpg", ".jpeg", ".png", ".pdf"}


def _num(value: Any) -> float:
    try:
        return float(str(value if value is not None else "").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _portal_extract(payload: bytes, ext: str) -> dict[str, Any] | None:
    """Run the portal's normal DO extractor on raw bytes; None if it cannot read the file."""
    try:
        with tempfile.NamedTemporaryFile(suffix=ext) as temp_file:
            temp_file.write(payload)
            temp_file.flush()
            result = extract_document(Path(temp_file.name))
    except Exception:
        return None
    if result.get("extraction_engine") == "manual":
        return None
    real_items = [i for i in result.get("line_items") or []
                  if str(i.get("description") or "").strip() and "verify extracted" not in str(i.get("description")).lower()]
    if not (str(result.get("customer_name") or "").strip() or str(result.get("do_no") or "").strip() or real_items):
        return None
    return result


@app.post("/api/orders/ingest")
async def ingest_do(
    file: UploadFile = File(...),
    zoho_message_id: str = Form(""),
    sender_email: str = Form(""),
    subject: str = Form(""),
    raw_ocr_text: str = Form(""),
    extracted_json: str = Form(""),
    status: str = Form("needs_review"),
    error_message: str = Form(""),
    received_time: str = Form(""),
    attachment_name: str = Form(""),
) -> dict[str, Any]:
    """Create an order from a DO attachment that n8n fetched from Zoho Mail.

    The portal's own extractor (vision model first) reads the attachment. The fields n8n extracted
    (OCR.space + Groq) are only used if the portal extractor cannot read the file. The order always
    lands as "pending" (Needs review); any extraction problem goes in the notes so the user can fill
    the order in by hand. Re-sending the same mail attachment returns the existing order.
    """
    require_serverless_blob()
    orig_name = Path(attachment_name or file.filename or "delivery_order.pdf").name
    ext = Path(orig_name).suffix.lower()
    if ext not in INGEST_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext or 'none'} (allowed: pdf, jpg, jpeg, png)")

    external_ref = f"zoho:{zoho_message_id.strip()}:{orig_name}" if zoho_message_id.strip() else ""
    existing = db.find_order_by_external_ref(external_ref)
    if existing:
        return {**existing, "duplicate": True}

    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    dest_name = f"do_{uuid.uuid4().hex[:8]}_{orig_name}"
    if IS_VERCEL:
        blob_key = f"uploads/{dest_name}"
        put_blob_bytes(blob_key, payload, file.content_type or mimetypes.guess_type(dest_name)[0] or "application/octet-stream")
        image_url = f"/api/files/{blob_key}"
    else:
        (UPLOAD_DIR / dest_name).write_bytes(payload)
        image_url = f"/uploads/{dest_name}"

    problems: list[str] = []
    if status.strip().lower() == "failed":
        problems.append(error_message.strip() or "n8n reported a failed extraction")

    parsed: dict[str, Any] = {}
    if extracted_json.strip():
        try:
            loaded = json.loads(extracted_json)
            if isinstance(loaded, dict):
                parsed = loaded
            else:
                problems.append("extracted_json is not a JSON object")
        except json.JSONDecodeError as exc:
            problems.append(f"extracted_json is not valid JSON: {exc.msg}")
    elif not problems:
        problems.append("No extracted data received")

    # The portal's own extractor is tried first: it reads the page with a vision model, which keeps
    # every table row separate. n8n's OCR-text extraction is only used if the portal cannot read it.
    portal = _portal_extract(payload, ext)
    if portal is not None:
        notes = f"Ingested from Zoho Mail via n8n (from {sender_email or 'unknown'}); read by the portal extractor."
        if portal.get("notes"):
            notes += " " + str(portal["notes"])
        portal.update({
            "source": "email", "source_filename": orig_name, "image_path": image_url,
            "email_subject": subject, "email_from": sender_email, "status": "pending", "notes": notes,
        })
        order = db.create_order(portal)
        if external_ref:
            db.set_order_external_ref(order["id"], external_ref)
            order["external_ref"] = external_ref
        return {**order, "duplicate": False}

    # Portal extractor could not read it: use what n8n extracted (OCR.space + Groq).
    line_items = []
    for item in parsed.get("items") or []:
        if not isinstance(item, dict):
            continue
        desc = str(item.get("description") or "").strip()
        if not desc:
            continue
        line_items.append({"description": desc, "qty": _num(item.get("quantity")) or 1.0, "rate": _num(item.get("unit_price"))})
    if not line_items:
        line_items = [{"description": "(Verify extracted items from attachment)", "qty": 1.0, "rate": 0.0}]

    data: dict[str, Any] = {
        "do_no": str(parsed.get("do_number") or "").strip(),
        "customer_name": str(parsed.get("customer_name") or "").strip(),
        "customer_email": str(parsed.get("customer_email") or "").strip(),
        "line_items": line_items,
    }
    data = _enrich_with_directory_and_rates(data, db.get_settings())

    notes = [f"Ingested from Zoho Mail via n8n (from {sender_email or 'unknown'}"
             + (f", received {received_time}" if received_time else "") + ")."]
    currency = str(parsed.get("currency") or "").strip().upper()
    if currency:
        notes.append(f"Currency on DO: {currency}.")
    if problems:
        notes.append("Auto-extraction problem: " + "; ".join(problems) + " Please check the attachment and fill in the order.")
    item_warnings = check_line_items({**data, "extraction_engine": "n8n:ocr.space+groq"})
    if item_warnings:
        notes.append(ITEM_CHECK_PREFIX + " " + " ".join(item_warnings))

    data.update(
        {
            "source": "email",
            "source_filename": orig_name,
            "image_path": image_url,
            "email_subject": subject,
            "email_from": sender_email,
            "status": "pending",
            "raw_ocr_text": raw_ocr_text,
            "extraction_engine": "n8n:ocr.space+groq",
            "confidence": 0.0 if problems else 0.8,
            "notes": " ".join(notes),
        }
    )
    order = db.create_order(data)
    if external_ref:
        db.set_order_external_ref(order["id"], external_ref)
        order["external_ref"] = external_ref
    return {**order, "duplicate": False}


@app.put("/api/orders/{order_id}")
def update_order(order_id: int, payload: OrderUpdate) -> dict[str, Any]:
    updated = db.update_order(order_id, payload.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail="Order not found")
    return updated


@app.post("/api/orders/{order_id}/approve")
def approve_order(order_id: int, req: ApproveRequest) -> dict[str, Any]:
    if req.send_email:
        block_demo_email()
    t0 = time.perf_counter()
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if req.order is not None:
        order = db.update_order(order_id, req.order.model_dump()) or order

    settings = db.get_settings()
    pdf_path, pdf_rel_url = create_invoice_file(order, settings)
    db.remember_rates(order.get("line_items", []))

    email_result: dict[str, Any] = {"sent": False, "status": "skipped", "message": "Email skipped by user"}
    if req.send_email:
        email_result = send_invoice_email(
            order=order,
            pdf_path=pdf_path,
            settings=settings,
            recipient_email=req.recipient_email,
            subject=req.email_subject,
            body=req.email_body,
        )
    if IS_VERCEL:
        pdf_path.unlink(missing_ok=True)

    final_order = db.mark_order_approved(
        order_id=order_id,
        pdf_path=pdf_rel_url,
        emailed=bool(email_result.get("sent")),
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "order": final_order,
        "pdf_url": pdf_rel_url,
        "email": email_result,
        "elapsed_ms": elapsed_ms,
    }


@app.post("/api/orders/{order_id}/reject")
def reject_order(order_id: int, req: RejectRequest) -> dict[str, Any]:
    updated = db.mark_order_rejected(order_id, req.reason)
    if not updated:
        raise HTTPException(status_code=404, detail="Order not found")
    return updated


@app.post("/api/orders/{order_id}/resend-email")
def resend_email(order_id: int, req: ApproveRequest) -> dict[str, Any]:
    block_demo_email()
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    settings = db.get_settings()
    pdf_path, pdf_rel_url = create_invoice_file(order, settings)
    email_result = send_invoice_email(
        order=order,
        pdf_path=pdf_path,
        settings=settings,
        recipient_email=req.recipient_email,
        subject=req.email_subject,
        body=req.email_body,
    )
    if IS_VERCEL:
        pdf_path.unlink(missing_ok=True)
    if email_result.get("sent"):
        order = db.mark_order_approved(order_id, pdf_rel_url, emailed=True) or order
    return {"order": order, "email": email_result}


@app.get("/api/orders/{order_id}/invoice-preview", response_class=HTMLResponse)
def preview_invoice(order_id: int) -> HTMLResponse:
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    settings = db.get_settings()
    return HTMLResponse(content=render_invoice_html(order, settings))


@app.get("/api/orders/{order_id}/invoice-pdf")
def get_invoice_pdf(order_id: int, download: int = 0) -> Response:
    require_serverless_blob()
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    settings = db.get_settings()
    disp = "attachment" if download else "inline"
    if IS_VERCEL and order.get("invoice_pdf_path", "").startswith("/api/files/"):
        blob_key = order["invoice_pdf_path"].removeprefix("/api/files/")
        try:
            pdf_data = get_blob_bytes(blob_key)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Invoice PDF not found")
        filename = Path(blob_key).name
        return Response(
            content=pdf_data,
            media_type="application/pdf",
            headers={"Content-Disposition": f'{disp}; filename="{filename}"'},
        )
    pdf_path, _ = create_invoice_file(order, settings)
    if IS_VERCEL:
        pdf_data = pdf_path.read_bytes()
        pdf_path.unlink(missing_ok=True)
        return Response(content=pdf_data, media_type="application/pdf")
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=pdf_path.name,
        headers={"Content-Disposition": f'{disp}; filename="{pdf_path.name}"'},
    )


@app.get("/api/files/{blob_key:path}")
def get_blob_file(blob_key: str) -> Response:
    if not IS_VERCEL:
        raise HTTPException(status_code=404, detail="File not found")
    require_serverless_blob()
    try:
        payload = get_blob_bytes(blob_key)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="File not found")
    media_type = mimetypes.guess_type(blob_key)[0] or "application/octet-stream"
    return Response(content=payload, media_type=media_type)


@app.delete("/api/orders/{order_id}")
def remove_order(order_id: int) -> dict[str, bool]:
    if not db.delete_order(order_id):
        raise HTTPException(status_code=404, detail="Order not found")
    return {"deleted": True}


@app.post("/api/inbox/sync")
def sync_inbox() -> dict[str, Any]:
    block_demo_email()
    require_serverless_ocr()
    require_serverless_blob()
    settings = db.get_settings()
    try:
        return poll_imap_inbox(settings)
    except RuntimeError as exc:
        if IS_VERCEL:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        raise


@app.get("/api/customers")
def get_customers() -> list[dict[str, Any]]:
    return db.list_customers()


@app.post("/api/customers")
def save_customer(payload: CustomerIn) -> dict[str, Any]:
    return db.upsert_customer(payload.model_dump())


@app.delete("/api/customers/{customer_id}")
def remove_customer(customer_id: int) -> dict[str, bool]:
    return {"deleted": db.delete_customer(customer_id)}


@app.get("/api/rate-card")
def get_rates() -> list[dict[str, Any]]:
    return db.list_rate_card()


@app.post("/api/rate-card")
def save_rate(payload: RateItemIn) -> dict[str, Any]:
    return db.upsert_rate_item(payload.model_dump())


@app.delete("/api/rate-card/{item_id}")
def remove_rate(item_id: int) -> dict[str, bool]:
    return {"deleted": db.delete_rate_item(item_id)}


@app.get("/api/settings")
def get_settings() -> dict[str, str]:
    return public_settings()


def public_settings() -> dict[str, str]:
    settings = db.get_settings()
    settings["smtp_password"] = ""
    settings["imap_password"] = ""
    return settings


@app.put("/api/settings")
def save_settings(payload: SettingsUpdate) -> dict[str, str]:
    if DEMO_MODE:
        raise HTTPException(status_code=403, detail="Settings are read-only in the public demo.")
    db.update_settings(payload.settings)
    return public_settings()
