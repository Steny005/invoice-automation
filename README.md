# DO → Tax Invoice (MECPRO / Cristus)

Upload a photo of a Delivery Order → the system reads customer, DO No., items,
quantities and prices → a person checks, edits or rejects → on approval a Tax
Invoice PDF is generated and emailed from **contact@cristus.sg**.

## Flow

```
DO photo/PDF ─► Extract (Vision LLM, Tesseract fallback) ─► Review desk (edit / reject)
                                                              │ approve
                                                              ▼
                       Price memory ◄── Invoice PDF (A4, PayNow QR) ──► Email (SMTP, Zoho)
```

* **Prices**: if the DO has no price, the price field stays empty and shows the last
  price used for that item as a grey placeholder. Leave it to use that price, or type
  a new one. Every approval updates the remembered price.

## Architecture

| Layer | File | What it does |
|---|---|---|
| Desktop launcher | `app.py`, `start_desktop.bat` | Starts the API and opens Edge/Chrome in app mode |
| API | `backend/main.py` (FastAPI) | Upload, list, edit, approve, reject, PDF, email, settings |
| Extraction | `backend/extractor.py` | Vision model (Gemini/OpenAI/Claude, with retry + fallback model) → JSON; or OCR.space text + Groq; Tesseract + rules as last resort; fills customer/price from memory |
| Data | `backend/database.py` | SQLite locally, Postgres when `DATABASE_URL` is set (Vercel/Neon) |
| Files | `backend/blob_storage.py` | Local disk; Vercel Blob in production |
| Invoice | `backend/pdf_generator.py`, `backend/qr_gen.py` | Pure-Python vector PDF + PayNow SGQR |
| Email | `backend/email_service.py` | SMTP send with PDF attached; optional IMAP polling for incoming DOs |
| UI | `frontend/` | Single-page review desk |
| Browser-only test version | `web-test/` | The same flow as one static page (see below) |

## Run locally (Windows desktop)

```bat
pip install -r requirements.txt
copy .env.example .env    &  rem fill in OPENAI_API_KEY and SMTP_PASSWORD
start_desktop.bat
```

Email from contact@cristus.sg: see **ZOHO_EMAIL_SETUP.md** (Zoho Mail API, free, no
password). SMTP (`SMTP_PASSWORD`, host `smtp.zoho.com`, port `465`) is the fallback.

## Deploy

* **Render (free demo)**: `render.yaml` deploys the `Dockerfile`, which installs Tesseract, so DOs are read with no API key (`OCR_PROVIDER=tesseract`). Works best on straight, sharp photos. For better reading of phone photos set `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` and change `OCR_PROVIDER` to `auto`. Email needs `SMTP_PASSWORD`, `DEMO_MODE=false` and a paid Render instance (the free plan blocks SMTP).
* **Vercel**: connect a Postgres (Neon) database and a Blob store; set `OPENAI_API_KEY`.

## Tests

```
python tests/test_workflow.py                       # SQLite
DATABASE_URL=postgresql://... python tests/test_workflow.py   # Postgres
```

## Before going live

* There is **no login**: anyone with the URL can see invoices, change settings and send
  email. Add authentication before putting it on the public internet.
