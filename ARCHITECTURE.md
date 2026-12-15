# DO-to-Invoice Desktop Automation — System Architecture

## 1. End-to-End Workflow
```
[Input: Delivery Order Image / PDF / Email Attachment]
          │
          ▼
[1. Ingestion & Storage] ──► Saves file to data/uploads/ (manual drag-drop OR IMAP inbox sync)
          │
          ▼
[2. AI / OCR Extraction] ──► Vision LLM (OpenAI gpt-4o-mini) primary
          │                  └─► Auto-Fallback: Local Tesseract OCR + 4-way orientation detection
          │                  └─► Enriches Customer Email & Missing Unit Rates from SQLite Rate Card
          ▼
[3. Desktop Review Dashboard] ──► Split-Screen Review:
          │                         • Left: Rotatable/Zoomable DO Image + Live Invoice Preview
          │                         • Right: Editable Customer, DO/Invoice No, Terms, Line Items, GST
          ├──► [Reject]  ──► Marks order `rejected` with reason & audit trail
          └──► [Approve] ──► (< 50 ms)
                    │
                    ├──► [4. Vector Tax Invoice PDF] ──► Pure-Python A4 PDF + PayNow QR (`data/invoices/`)
                    └──► [5. Email Delivery]         ──► SMTP TLS with PDF attached + `.eml` outbox log
```

## 2. Architecture Layers

| Layer | Technology | Responsibility |
|---|---|---|
| **Desktop Shell** | `app.py` + Edge/Chrome `--app` mode | Opens a dedicated native Windows desktop window (`1420x900`, no browser tabs/address bar) backed by local FastAPI. |
| **Frontend Dashboard** | Vanilla HTML5 / CSS3 / JS (`frontend/`) | Orders queue table, KPI stats, drag-and-drop DO uploader, split-screen review modal, customer & rate card manager, settings page. |
| **API Server** | FastAPI + Uvicorn (`backend/main.py`) | REST endpoints for upload, extraction, editing, approval, rejection, PDF streaming, IMAP sync, and directory/settings management. |
| **Extraction Engine** | `backend/extractor.py` | Handles JPG/PNG/WEBP/PDF inputs. Primary: OpenAI Vision JSON extraction (handles rotated phone photos). Fallback: Offline Tesseract OCR with contrast enhancement & 0°/90°/180°/270° scoring. |
| **Enrichment Engine** | `backend/database.py` + `extractor.py` | Matches extracted customer names against the Customer Directory (auto-filling billing email & terms) and matches line item descriptions against the Rate Card when unit rates are omitted on a DO. |
| **PDF & QR Engine** | `backend/pdf_generator.py` + `backend/qr_gen.py` | Pure-Python A4 vector PDF 1.4 writer + ISO 18004 QR code matrix generator. Produces selectable-text Tax Invoice PDFs matching the MECPRO PTE LTD template in milliseconds with zero external binary dependencies. |
| **Email Service** | `backend/email_service.py` | Outgoing SMTP (`STARTTLS` / `SSL`) with Tax Invoice PDF attachment + automatic `.eml` draft archive in `data/outbox/`. Incoming IMAP poller (`UNSEEN` attachments) for automatic inbox ingestion. |
| **Persistence** | SQLite (`data/invoice_app.db`) | Stores `orders`, `line_items`, `customers`, `rate_card`, `email_logs`, and `settings`. |

## 3. Running the Desktop Application

```powershell
# Double-click start_desktop.bat, or run:
python app.py
```

- **Server only (browser/API mode)**: `python app.py --no-window` then open `http://127.0.0.1:8765`
- **Tests**: `python tests/test_workflow.py`
