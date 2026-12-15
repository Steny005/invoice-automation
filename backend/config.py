from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
IS_VERCEL = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() == "true"
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or ""
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
INVOICE_DIR = DATA_DIR / "invoices"
OUTBOX_DIR = DATA_DIR / "outbox"
SAMPLES_DIR = BASE_DIR / "samples"
FRONTEND_DIR = BASE_DIR / "frontend"
DB_PATH = DATA_DIR / "invoice_app.db"


def ensure_dirs() -> None:
    # Production data is stored in managed Postgres/Blob, never on the
    # serverless function's ephemeral filesystem.
    if IS_VERCEL:
        return
    for d in (DATA_DIR, UPLOAD_DIR, INVOICE_DIR, OUTBOX_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_dotenv(env_path: Path | None = None) -> None:
    path = env_path or (BASE_DIR / ".env")
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


load_dotenv()
ensure_dirs()


DEFAULT_SETTINGS: dict[str, str] = {
    # Company Profile (defaults match the MECPRO PTE LTD example)
    "company_name": "MECPRO PTE LTD",
    "company_logo_text": "MET",
    "company_address_1": "9C LOK YANG WAY, #01-32",
    "company_address_2": "SINGAPORE, 628630",
    "company_tel": "68622960",
    "company_reg_no": "201218185K",
    "company_email": "mecpro@singnet.com.sg",
    "bank_name": "OCBC Account Number",
    "bank_account": "641-773569-001",
    "bank_code": "7339",
    "swift_code": "OCBCSGSG",
    "bank_address": "460 North Bridge Road #01-00 Singapore 188734",
    "paynow_uen": "201218185K",
    "currency_symbol": "S$",
    "default_gst_rate": "9",
    "footer_note_1": "Any discrepancy please notify us within 7 days.",
    "footer_note_2": "Any cheque should be crossed and make payable to MECPRO PTE LTD",
    # AI / OCR Extraction
    "ocr_provider": os.getenv("OCR_PROVIDER", "auto"),  # auto | anthropic | openai | tesseract
    "openai_model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
    "tesseract_cmd": os.getenv("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
    # Email Sending (SMTP)
    "smtp_host": os.getenv("SMTP_HOST", "smtp.zoho.com"),
    "smtp_port": os.getenv("SMTP_PORT", "465"),
    "smtp_user": os.getenv("SMTP_USER", "contact@cristus.sg"),
    "smtp_password": os.getenv("SMTP_PASSWORD", ""),
    "smtp_from_name": os.getenv("SMTP_FROM_NAME", "MECPRO PTE LTD Billing"),
    "smtp_from_email": os.getenv("SMTP_FROM_EMAIL", "contact@cristus.sg"),
    "smtp_use_tls": os.getenv("SMTP_USE_TLS", "true"),
    # Email Receiving (IMAP Inbox Polling)
    "imap_host": os.getenv("IMAP_HOST", "imap.zoho.com"),
    "imap_port": os.getenv("IMAP_PORT", "993"),
    "imap_user": os.getenv("IMAP_USER", ""),
    "imap_password": os.getenv("IMAP_PASSWORD", ""),
    "imap_folder": os.getenv("IMAP_FOLDER", "INBOX"),
}
