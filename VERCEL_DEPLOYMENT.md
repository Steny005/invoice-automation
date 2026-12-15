# Vercel deployment

The desktop app keeps SQLite and files under `data/`. Vercel deployments use managed Postgres and Vercel Blob instead; the function filesystem is not used for persistent application data.

## Connect storage

1. In the Vercel project, add a Postgres provider from the Marketplace (for example Neon) and expose its connection string as `DATABASE_URL`.
2. Create and connect a Vercel Blob store. Enable its read/write token for this project as `BLOB_READ_WRITE_TOKEN` (or use the Vercel OIDC variables `VERCEL_OIDC_TOKEN` and `BLOB_STORE_ID`).
3. Add `OPENAI_API_KEY` in Vercel Environment Variables. Serverless OCR requires the Vision API because the local Tesseract binary is only used by the desktop app.
4. Add SMTP environment variables if email delivery is required. `CORS_ALLOW_ORIGINS` is only needed when a separate domain calls the API; same-origin Vercel requests need no CORS entry.

The database schema is initialized on app startup. A new managed database starts empty; existing local `data/invoice_app.db` records and local uploaded files are not copied automatically.

## Build and routes

`api/index.py` exports the FastAPI app. `vercel.json` routes requests to that function and includes the frontend and sample assets. The production database and file-storage variables must be connected in the Vercel project before using upload, OCR, invoice generation, or email archival.
