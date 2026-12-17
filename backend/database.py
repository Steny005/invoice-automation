from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import DATABASE_URL, DB_PATH, DEFAULT_SETTINGS, IS_VERCEL


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class PostgresConnection:
    """Small adapter for the SQLite-style query placeholders used by this app."""

    def __init__(self, connection: Any):
        self._connection = connection

    def execute(self, sql: str, params: Any = ()) -> Any:
        return self._connection.execute(sql.replace("?", "%s"), params)

    def commit(self) -> None:
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()


def is_postgres() -> bool:
    return bool(DATABASE_URL)


@contextmanager
def get_conn() -> Iterator[Any]:
    if is_postgres():
        import psycopg
        from psycopg.rows import dict_row

        raw_conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10)
        conn: Any = PostgresConnection(raw_conn)
    else:
        if IS_VERCEL:
            raise RuntimeError("DATABASE_URL is required in Vercel; local SQLite is disabled in production.")
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
    if not is_postgres():
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        schema = """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL DEFAULT 'upload',
                source_filename TEXT DEFAULT '',
                image_path TEXT DEFAULT '',
                email_subject TEXT DEFAULT '',
                email_from TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                do_no TEXT DEFAULT '',
                invoice_no TEXT DEFAULT '',
                po_no TEXT DEFAULT '',
                order_date TEXT DEFAULT '',
                due_date TEXT DEFAULT '',
                terms TEXT DEFAULT 'C.O.D',
                customer_name TEXT DEFAULT '',
                customer_address TEXT DEFAULT '',
                customer_attn TEXT DEFAULT '',
                customer_email TEXT DEFAULT '',
                subtotal REAL DEFAULT 0.0,
                gst_rate REAL DEFAULT 9.0,
                gst_amount REAL DEFAULT 0.0,
                total_amount REAL DEFAULT 0.0,
                extraction_engine TEXT DEFAULT '',
                extraction_confidence REAL DEFAULT 0.0,
                raw_ocr_text TEXT DEFAULT '',
                rotation_deg INTEGER DEFAULT 0,
                rejection_reason TEXT DEFAULT '',
                invoice_pdf_path TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_at TEXT DEFAULT '',
                emailed_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS line_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                item_no TEXT DEFAULT '1',
                qty REAL DEFAULT 1.0,
                unit TEXT DEFAULT '',
                description TEXT DEFAULT '',
                rate REAL DEFAULT 0.0,
                amount REAL DEFAULT 0.0,
                suggested_rate REAL DEFAULT 0.0,
                FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                address TEXT DEFAULT '',
                attn TEXT DEFAULT '',
                email TEXT DEFAULT '',
                default_terms TEXT DEFAULT 'C.O.D'
            );

            CREATE TABLE IF NOT EXISTS rate_card (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL UNIQUE,
                unit TEXT DEFAULT 'pcs',
                default_rate REAL DEFAULT 0.0,
                description_sample TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS email_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT DEFAULT '',
                eml_path TEXT DEFAULT '',
                pdf_path TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        if is_postgres():
            pg_schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            pg_schema = pg_schema.replace("order_id INTEGER NOT NULL", "order_id BIGINT NOT NULL")
            for statement in pg_schema.split(";"):
                if statement.strip():
                    conn.execute(statement)
        else:
            conn.executescript(schema)

        # Migrate existing DBs to include suggested_rate if missing
        if is_postgres():
            conn.execute("ALTER TABLE line_items ADD COLUMN IF NOT EXISTS suggested_rate REAL DEFAULT 0.0")
        else:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(line_items)").fetchall()]
            if "suggested_rate" not in cols:
                conn.execute("ALTER TABLE line_items ADD COLUMN suggested_rate REAL DEFAULT 0.0")

        # external_ref: unique key of an order ingested from outside (e.g. "zoho:<messageId>:<file>"),
        # used so the n8n ingest webhook never creates the same order twice.
        if is_postgres():
            conn.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS external_ref TEXT DEFAULT ''")
        else:
            order_cols = [r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
            if "external_ref" not in order_cols:
                conn.execute("ALTER TABLE orders ADD COLUMN external_ref TEXT DEFAULT ''")

        # Seed default settings without overwriting existing user changes
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                (k, v),
            )

        # Seed default customer & rate card from the MECPRO reference docs
        conn.execute(
            """
            INSERT INTO customers (name, address, attn, email, default_terms)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO NOTHING
            """,
            (
                "STANDARD NON-DESTRUCTIVE TESTING PTE LTD",
                "5 Soon Lee Street\n#04-30&31, Pioneer Point,\nSingapore 627607",
                "Mr Arun",
                "accounts@standardndt.example.com",
                "C.O.D",
            ),
        )
        conn.execute(
            """
            INSERT INTO rate_card (keyword, unit, default_rate, description_sample)
            VALUES (?, ?, ?, ?) ON CONFLICT(keyword) DO NOTHING
            """,
            (
                "Machining notch",
                "notches",
                75.00,
                "Machining notch - 2 places\nSize : 1.5 x 1mm x 7mm Notch",
            ),
        )


def get_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        for r in rows:
            merged[r["key"]] = r["value"]
        # The reader settings are copied into the database on first start, so a later .env
        # change would never reach them. A value set in the environment always wins.
        for key, env in (("openai_model", "OPENAI_MODEL"), ("ocr_provider", "OCR_PROVIDER")):
            if os.getenv(env, "").strip():
                merged[key] = os.getenv(env).strip()
        return merged


def update_settings(updates: dict[str, str]) -> dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            if k in {"smtp_password", "imap_password"} and not str(v):
                continue
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, str(v)),
            )
    return get_settings()


def _hydrate_order(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    order = dict(row)
    items = conn.execute(
        "SELECT id, item_no, qty, unit, description, rate, amount, suggested_rate "
        "FROM line_items WHERE order_id = ? ORDER BY id ASC",
        (order["id"],),
    ).fetchall()
    order["line_items"] = [dict(i) for i in items]
    logs = conn.execute(
        "SELECT id, recipient, subject, status, error_message, eml_path, created_at "
        "FROM email_logs WHERE order_id = ? ORDER BY id DESC",
        (order["id"],),
    ).fetchall()
    order["email_logs"] = [dict(l) for l in logs]
    return order


def list_orders(status: str | None = None, search: str | None = None) -> list[dict[str, Any]]:
    with get_conn() as conn:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status.lower() != "all":
            clauses.append("status = ?")
            params.append(status.lower())
        if search:
            like = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(do_no) LIKE ? OR LOWER(invoice_no) LIKE ? OR LOWER(customer_name) LIKE ? OR LOWER(po_no) LIKE ?)"
            )
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM orders {where_sql} ORDER BY id DESC", params
        ).fetchall()
        return [_hydrate_order(conn, r) for r in rows]


def get_order(order_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            return None
        return _hydrate_order(conn, row)


def find_order_by_external_ref(external_ref: str) -> dict[str, Any] | None:
    if not external_ref:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE external_ref = ? ORDER BY id LIMIT 1", (external_ref,)
        ).fetchone()
        if not row:
            return None
        return _hydrate_order(conn, row)


def set_order_external_ref(order_id: int, external_ref: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE orders SET external_ref = ? WHERE id = ?", (external_ref, order_id))


def compute_totals(line_items: list[dict[str, Any]], gst_rate: float) -> tuple[float, float, float]:
    subtotal = 0.0
    for item in line_items:
        qty = float(item.get("qty") or 0)
        rate = float(item.get("rate") or 0)
        amt = round(qty * rate, 2)
        item["amount"] = amt
        subtotal += amt
    subtotal = round(subtotal, 2)
    gst_amount = round(subtotal * (float(gst_rate) / 100.0), 2)
    total = round(subtotal + gst_amount, 2)
    return subtotal, gst_amount, total


def create_order(data: dict[str, Any]) -> dict[str, Any]:
    now = utc_now()
    line_items = [dict(x) for x in data.get("line_items", [])]
    gst_rate = float(data.get("gst_rate", 9.0))
    subtotal, gst_amount, total = compute_totals(line_items, gst_rate)

    with get_conn() as conn:
        cur = conn.execute(
            f"""
            INSERT INTO orders (
                source, source_filename, image_path, email_subject, email_from,
                status, do_no, invoice_no, po_no, order_date, due_date, terms,
                customer_name, customer_address, customer_attn, customer_email,
                subtotal, gst_rate, gst_amount, total_amount,
                extraction_engine, extraction_confidence, raw_ocr_text, rotation_deg,
                notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?){' RETURNING id' if is_postgres() else ''}
            """,
            (
                data.get("source", "upload"),
                data.get("source_filename", ""),
                data.get("image_path", ""),
                data.get("email_subject", ""),
                data.get("email_from", ""),
                data.get("status", "pending"),
                data.get("do_no", ""),
                data.get("invoice_no", data.get("do_no", "")),
                data.get("po_no", ""),
                data.get("order_date", ""),
                data.get("due_date", data.get("order_date", "")),
                data.get("terms", "C.O.D"),
                data.get("customer_name", ""),
                data.get("customer_address", ""),
                data.get("customer_attn", ""),
                data.get("customer_email", ""),
                subtotal,
                gst_rate,
                gst_amount,
                total,
                data.get("extraction_engine", ""),
                float(data.get("extraction_confidence", data.get("confidence")) or 0.0),
                data.get("raw_ocr_text", ""),
                int(data.get("rotation_deg", 0)),
                data.get("notes", ""),
                now,
                now,
            ),
        )
        order_id = cur.fetchone()["id"] if is_postgres() else cur.lastrowid
        for idx, item in enumerate(line_items, start=1):
            conn.execute(
                """
                INSERT INTO line_items (order_id, item_no, qty, unit, description, rate, amount, suggested_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    str(item.get("item_no") or idx),
                    float(item.get("qty") or 0),
                    str(item.get("unit") or ""),
                    str(item.get("description") or ""),
                    float(item.get("rate") or 0),
                    float(item.get("amount") or 0),
                    float(item.get("suggested_rate") or 0),
                ),
            )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _hydrate_order(conn, row)


def update_order(order_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    line_items = [dict(x) for x in data.get("line_items", [])]
    gst_rate = float(data.get("gst_rate", 9.0))
    subtotal, gst_amount, total = compute_totals(line_items, gst_rate)
    now = utc_now()

    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not existing:
            return None

        conn.execute(
            """
            UPDATE orders SET
                do_no = ?, invoice_no = ?, po_no = ?, order_date = ?, due_date = ?, terms = ?,
                customer_name = ?, customer_address = ?, customer_attn = ?, customer_email = ?,
                subtotal = ?, gst_rate = ?, gst_amount = ?, total_amount = ?,
                notes = ?, rotation_deg = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                data.get("do_no", ""),
                data.get("invoice_no", ""),
                data.get("po_no", ""),
                data.get("order_date", ""),
                data.get("due_date", ""),
                data.get("terms", "C.O.D"),
                data.get("customer_name", ""),
                data.get("customer_address", ""),
                data.get("customer_attn", ""),
                data.get("customer_email", ""),
                subtotal,
                gst_rate,
                gst_amount,
                total,
                data.get("notes", ""),
                int(data.get("rotation_deg", 0)),
                now,
                order_id,
            ),
        )
        conn.execute("DELETE FROM line_items WHERE order_id = ?", (order_id,))
        for idx, item in enumerate(line_items, start=1):
            conn.execute(
                """
                INSERT INTO line_items (order_id, item_no, qty, unit, description, rate, amount, suggested_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    str(item.get("item_no") or idx),
                    float(item.get("qty") or 0),
                    str(item.get("unit") or ""),
                    str(item.get("description") or ""),
                    float(item.get("rate") or 0),
                    float(item.get("amount") or 0),
                    float(item.get("suggested_rate") or 0),
                ),
            )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _hydrate_order(conn, row)


def mark_order_approved(order_id: int, pdf_path: str, emailed: bool) -> dict[str, Any] | None:
    now = utc_now()
    status = "emailed" if emailed else "approved"
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE orders SET
                status = ?, invoice_pdf_path = ?, approved_at = ?,
                emailed_at = CASE WHEN ? THEN ? ELSE emailed_at END,
                updated_at = ?
            WHERE id = ?
            """,
            (status, pdf_path, now, emailed, now, now, order_id),
        )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _hydrate_order(conn, row) if row else None


def mark_order_rejected(order_id: int, reason: str) -> dict[str, Any] | None:
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            "UPDATE orders SET status = 'rejected', rejection_reason = ?, updated_at = ? WHERE id = ?",
            (reason, now, order_id),
        )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _hydrate_order(conn, row) if row else None


def delete_order(order_id: int) -> bool:
    with get_conn() as conn:
        # SQLite does not enforce ON DELETE CASCADE unless foreign keys are switched on, so clear items here.
        conn.execute("DELETE FROM line_items WHERE order_id = ?", (order_id,))
        cur = conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        return cur.rowcount > 0


def log_email(
    order_id: int,
    recipient: str,
    subject: str,
    status: str,
    error_message: str = "",
    eml_path: str = "",
    pdf_path: str = "",
) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO email_logs (order_id, recipient, subject, status, error_message, eml_path, pdf_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (order_id, recipient, subject, status, error_message, eml_path, pdf_path, utc_now()),
        )


def list_customers() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM customers ORDER BY name ASC").fetchall()
        return [dict(r) for r in rows]


def upsert_customer(data: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO customers (name, address, attn, email, default_terms)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                address = excluded.address,
                attn = excluded.attn,
                email = excluded.email,
                default_terms = excluded.default_terms
            """,
            (
                data["name"].strip(),
                data.get("address", ""),
                data.get("attn", ""),
                data.get("email", ""),
                data.get("default_terms", "C.O.D"),
            ),
        )
        row = conn.execute("SELECT * FROM customers WHERE name = ?", (data["name"].strip(),)).fetchone()
        return dict(row)


def delete_customer(customer_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM customers WHERE id = ?", (customer_id,)).rowcount > 0


def list_rate_card() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM rate_card ORDER BY keyword ASC").fetchall()
        return [dict(r) for r in rows]


def upsert_rate_item(data: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO rate_card (keyword, unit, default_rate, description_sample)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(keyword) DO UPDATE SET
                unit = excluded.unit,
                default_rate = excluded.default_rate,
                description_sample = excluded.description_sample
            """,
            (
                data["keyword"].strip(),
                data.get("unit", "pcs"),
                float(data.get("default_rate", 0.0)),
                data.get("description_sample", ""),
            ),
        )
        row = conn.execute("SELECT * FROM rate_card WHERE keyword = ?", (data["keyword"].strip(),)).fetchone()
        return dict(row)


def remember_rates(line_items: list[dict[str, Any]]) -> None:
    """Store the price used for each invoiced item (keyed by the first line of its
    description) so the next DO for the same item shows it as the suggested price."""
    for item in line_items:
        keyword = str(item.get("description") or "").strip().splitlines()[0:1]
        rate = float(item.get("rate") or 0)
        if not keyword or not keyword[0].strip() or rate <= 0:
            continue
        upsert_rate_item(
            {
                "keyword": keyword[0].strip()[:120],
                "unit": str(item.get("unit") or "pcs"),
                "default_rate": rate,
                "description_sample": str(item.get("description") or ""),
            }
        )


def delete_rate_item(item_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM rate_card WHERE id = ?", (item_id,)).rowcount > 0


def get_stats() -> dict[str, Any]:
    with get_conn() as conn:
        counts = {"pending": 0, "approved": 0, "emailed": 0, "rejected": 0, "total_invoiced": 0.0}
        for row in conn.execute("SELECT status, COUNT(*) as c, COALESCE(SUM(total_amount), 0) as s FROM orders GROUP BY status"):
            st = row["status"]
            counts[st] = row["c"]
            if st in ("approved", "emailed"):
                counts["total_invoiced"] = round(counts["total_invoiced"] + float(row["s"]), 2)
        counts["total_orders"] = sum(counts[k] for k in ("pending", "approved", "emailed", "rejected"))
        return counts
