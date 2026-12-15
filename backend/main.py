from __future__ import annotations

import shutil
import os
import mimetypes
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from . import database as db
from .blob_storage import get_bytes as get_blob_bytes, put_bytes as put_blob_bytes
from .config import DATABASE_URL, DEMO_MODE, FRONTEND_DIR, INVOICE_DIR, IS_VERCEL, SAMPLES_DIR, UPLOAD_DIR
from .email_service import poll_imap_inbox, send_invoice_email
from .extractor import extract_delivery_order, tesseract_available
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
