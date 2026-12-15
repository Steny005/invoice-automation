"""Email service for sending Tax Invoice PDFs via SMTP and polling IMAP for incoming DOs."""

from __future__ import annotations

import email
import email.utils
import imaplib
import smtplib
import tempfile
import uuid
from email.header import decode_header
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import database as db
from .blob_storage import put_bytes as put_blob_bytes
from .config import IS_VERCEL, OUTBOX_DIR, UPLOAD_DIR
from .extractor import extract_delivery_order
from . import zoho_mail


def _decode_hdr(val: str | None) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for raw, enc in parts:
        if isinstance(raw, bytes):
            out.append(raw.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(raw)
    return "".join(out)


def send_invoice_email(
    order: dict[str, Any],
    pdf_path: Path,
    settings: dict[str, str],
    recipient_email: str | None = None,
    subject: str | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    to_addr = (recipient_email or order.get("customer_email") or "").strip()
    inv_no = order.get("invoice_no") or order.get("do_no") or str(order["id"])
    comp_name = settings.get("company_name", "MECPRO PTE LTD")
    currency = settings.get("currency_symbol", "S$")

    if not to_addr:
        to_addr = "(no-recipient-set)"

    subj = subject or f"Tax Invoice #{inv_no} from {comp_name}"
    plain_body = body or (
        f"Dear {order.get('customer_attn') or order.get('customer_name') or 'Customer'},\n\n"
        f"Please find attached Tax Invoice #{inv_no} (DO No: {order.get('do_no') or '-'}) "
        f"for {currency}{float(order.get('total_amount') or 0):,.2f}.\n\n"
        f"Payment Terms: {order.get('terms') or 'C.O.D'}\n"
        f"Due Date: {order.get('due_date') or order.get('order_date') or '-'}\n\n"
        f"PayNow UEN: {settings.get('paynow_uen', '')}\n"
        f"{settings.get('bank_name', 'Bank Account')}: {settings.get('bank_account', '')}\n\n"
        f"Thank you for your business.\n"
        f"{comp_name}\n"
    )

    from_email = settings.get("smtp_from_email") or settings.get("smtp_user") or settings.get("company_email") or "billing@example.com"
    from_name = settings.get("smtp_from_name") or comp_name

    msg = EmailMessage()
    msg["Subject"] = subj
    msg["From"] = f"{from_name} <{from_email}>"
    msg["To"] = to_addr
    msg.set_content(plain_body)

    pdf_bytes = pdf_path.read_bytes()
    msg.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )

    eml_name = f"INV_{inv_no}_{order['id']}_{uuid.uuid4().hex[:8]}.eml"
    if IS_VERCEL:
        eml_key = f"outbox/{eml_name}"
        put_blob_bytes(eml_key, msg.as_bytes(), "message/rfc822")
        eml_path = f"/api/files/{eml_key}"
    else:
        eml_path = OUTBOX_DIR / eml_name
        eml_path.write_bytes(msg.as_bytes())

    # 1. Zoho Mail API over HTTPS (works on free plans and hosts that block SMTP)
    if zoho_mail.configured() and "@" in to_addr:
        try:
            zoho_mail.send_mail(from_email, to_addr, subj, plain_body, pdf_path)
            db.log_email(order_id=order["id"], recipient=to_addr, subject=subj, status="sent", eml_path=str(eml_path), pdf_path=str(pdf_path))
            return {"sent": True, "status": "sent", "message": f"Invoice emailed to {to_addr} (Zoho API)", "eml_path": str(eml_path), "recipient": to_addr}
        except Exception as exc:
            db.log_email(order_id=order["id"], recipient=to_addr, subject=subj, status="failed", error_message=str(exc), eml_path=str(eml_path), pdf_path=str(pdf_path))
            return {"sent": False, "status": "failed", "message": f"Zoho API send failed: {str(exc)[:300]}", "eml_path": str(eml_path), "recipient": to_addr}

    # 2. SMTP
    smtp_host = (settings.get("smtp_host") or "").strip()
    smtp_user = (settings.get("smtp_user") or "").strip()
    smtp_pass = (settings.get("smtp_password") or "").strip()
    smtp_port = int(settings.get("smtp_port") or 587)
    use_tls = (settings.get("smtp_use_tls") or "true").lower() == "true"

    if not (smtp_host and smtp_user and smtp_pass and "@" in to_addr):
        reason = (
            "Please enter a valid customer email address."
            if "@" not in to_addr
            else "Email server is not configured yet. Add SMTP details in Settings to send emails."
        )
        db.log_email(
            order_id=order["id"],
            recipient=to_addr,
            subject=subj,
            status="draft_outbox",
            error_message=reason,
            eml_path=str(eml_path),
            pdf_path=str(pdf_path),
        )
        return {
            "sent": False,
            "status": "draft_outbox",
            "message": reason,
            "eml_path": str(eml_path),
            "recipient": to_addr,
        }

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
                if use_tls:
                    server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)

        db.log_email(
            order_id=order["id"],
            recipient=to_addr,
            subject=subj,
            status="sent",
            error_message="",
            eml_path=str(eml_path),
            pdf_path=str(pdf_path),
        )
        return {
            "sent": True,
            "status": "sent",
            "message": f"Invoice emailed to {to_addr}",
            "eml_path": str(eml_path),
            "recipient": to_addr,
        }
    except Exception as exc:
        db.log_email(
            order_id=order["id"],
            recipient=to_addr,
            subject=subj,
            status="failed",
            error_message=str(exc),
            eml_path=str(eml_path),
            pdf_path=str(pdf_path),
        )
        return {
            "sent": False,
            "status": "failed",
            "message": f"SMTP send failed: {exc}",
            "eml_path": str(eml_path),
            "recipient": to_addr,
        }


def poll_imap_inbox(settings: dict[str, str], limit: int = 10) -> dict[str, Any]:
    host = (settings.get("imap_host") or "").strip()
    user = (settings.get("imap_user") or "").strip()
    password = (settings.get("imap_password") or "").strip()
    port = int(settings.get("imap_port") or 993)
    folder = settings.get("imap_folder") or "INBOX"

    if not (host and user and password):
        return {
            "ok": False,
            "ingested": 0,
            "message": "IMAP credentials not configured. Add IMAP Host, Email, and App Password in Settings.",
        }

    allowed_ext = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf"}
    created_orders: list[dict[str, Any]] = []

    try:
        mail = imaplib.IMAP4_SSL(host, port, timeout=20)
        mail.login(user, password)
    except Exception as exc:
        return {"ok": False, "ingested": 0, "message": f"Could not sign in to {host}: {exc}"}
    try:
        status, _ = mail.select(folder)
        if status != "OK":
            return {"ok": False, "ingested": 0, "message": f"Mail folder '{folder}' not found"}
        status, data = mail.search(None, "UNSEEN")
        if status != "OK":
            return {"ok": False, "ingested": 0, "message": "Failed to search IMAP inbox"}

        msg_ids = (data[0] or b"").split()[-limit:]
        for mid in msg_ids:
            typ, msg_data = mail.fetch(mid, "(RFC822)")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            raw_bytes = msg_data[0][1]
            parsed_msg = email.message_from_bytes(raw_bytes)
            subj = _decode_hdr(parsed_msg.get("Subject"))
            sender = _decode_hdr(parsed_msg.get("From"))

            for part in parsed_msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                filename = _decode_hdr(part.get_filename())
                if not filename:
                    continue
                ext = Path(filename).suffix.lower()
                if ext not in allowed_ext:
                    continue
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                dest_name = f"email_{uuid.uuid4().hex[:8]}_{Path(filename).name}"
                if IS_VERCEL:
                    blob_key = f"uploads/{dest_name}"
                    put_blob_bytes(blob_key, payload, part.get_content_type() or "application/octet-stream")
                    with tempfile.NamedTemporaryFile(suffix=ext) as temp_file:
                        temp_file.write(payload)
                        temp_file.flush()
                        extracted = extract_delivery_order(Path(temp_file.name))
                    image_url = f"/api/files/{blob_key}"
                else:
                    dest = UPLOAD_DIR / dest_name
                    dest.write_bytes(payload)
                    extracted = extract_delivery_order(dest)
                    image_url = f"/uploads/{dest.name}"
                extracted.update(
                    {
                        "source": "email",
                        "source_filename": filename,
                        "image_path": image_url,
                        "email_subject": subj,
                        "email_from": sender,
                        "status": "pending",
                    }
                )
                if not extracted.get("customer_email"):
                    addr = email.utils.parseaddr(sender)[1]
                    if "@" in addr:
                        extracted["customer_email"] = addr
                created_orders.append(db.create_order(extracted))
        return {
            "ok": True,
            "ingested": len(created_orders),
            "orders": created_orders,
            "message": f"Ingested {len(created_orders)} delivery order(s) from inbox.",
        }
    finally:
        try:
            mail.logout()
        except Exception:
            pass
