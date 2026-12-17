"""Send invoice emails through the Zoho Mail REST API (HTTPS).

Works on Zoho's free mail plan and on hosts that block SMTP ports (e.g. Render free).
Needs a Zoho "Self Client" (api-console.zoho.com) with scope ZohoMail.messages.CREATE:
    ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_REFRESH_TOKEN
Optional: ZOHO_ACCOUNTS_URL (default https://accounts.zoho.com) and
          ZOHO_MAIL_URL (default https://mail.zoho.com) for other data centres (.in, .eu ...).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_token: dict[str, Any] = {"value": "", "expires": 0.0}
_account_id: dict[str, str] = {"value": ""}


def configured() -> bool:
    return all(os.getenv(k, "").strip() for k in ("ZOHO_CLIENT_ID", "ZOHO_CLIENT_SECRET", "ZOHO_REFRESH_TOKEN"))


def _accounts_url() -> str:
    return os.getenv("ZOHO_ACCOUNTS_URL", "https://accounts.zoho.com").rstrip("/")


def _mail_url() -> str:
    return os.getenv("ZOHO_MAIL_URL", "https://mail.zoho.com").rstrip("/")


def _request(method: str, url: str, headers: dict[str, str], body: bytes | None = None, timeout: float = 30.0) -> dict[str, Any]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"Zoho API {exc.code}: {detail}") from exc
    return json.loads(raw.decode("utf-8")) if raw else {}


def access_token() -> str:
    """Exchange the long-lived refresh token for a short-lived access token (cached ~55 min)."""
    if _token["value"] and time.time() < _token["expires"]:
        return _token["value"]
    data = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": os.getenv("ZOHO_CLIENT_ID", "").strip(),
            "client_secret": os.getenv("ZOHO_CLIENT_SECRET", "").strip(),
            "refresh_token": os.getenv("ZOHO_REFRESH_TOKEN", "").strip(),
        }
    ).encode()
    res = _request("POST", f"{_accounts_url()}/oauth/v2/token", {"Content-Type": "application/x-www-form-urlencoded"}, data)
    if "access_token" not in res:
        raise RuntimeError(f"Zoho token refresh failed: {res.get('error', res)}")
    _token["value"] = res["access_token"]
    _token["expires"] = time.time() + float(res.get("expires_in", 3600)) - 300
    return _token["value"]


def _headers(content_type: str = "application/json") -> dict[str, str]:
    return {"Accept": "application/json", "Content-Type": content_type, "Authorization": f"Zoho-oauthtoken {access_token()}"}


def account_id() -> str:
    if _account_id["value"]:
        return _account_id["value"]
    override = os.getenv("ZOHO_ACCOUNT_ID", "").strip()
    if override:
        _account_id["value"] = override
        return override
    res = _request("GET", f"{_mail_url()}/api/accounts", _headers())
    accounts = res.get("data") or []
    if not accounts:
        raise RuntimeError("Zoho API returned no mail accounts for this token")
    _account_id["value"] = str(accounts[0]["accountId"])
    return _account_id["value"]


def upload_attachment(pdf_path: Path) -> dict[str, str]:
    url = f"{_mail_url()}/api/accounts/{account_id()}/messages/attachments?" + urllib.parse.urlencode({"fileName": pdf_path.name})
    res = _request("POST", url, _headers("application/octet-stream"), pdf_path.read_bytes(), timeout=60.0)
    data = res.get("data") or {}
    if isinstance(data, list):
        data = data[0] if data else {}
    if not data.get("attachmentPath"):
        raise RuntimeError(f"Zoho attachment upload failed: {res}")
    return {"storeName": data["storeName"], "attachmentPath": data["attachmentPath"], "attachmentName": data.get("attachmentName", pdf_path.name)}


def _token_rejected(exc: Exception) -> bool:
    msg = str(exc)
    return "Zoho API 401" in msg or "INVALID_OAUTHTOKEN" in msg


def send_mail(from_addr: str, to_addr: str, subject: str, body_text: str, pdf_path: Path | None = None) -> dict[str, Any]:
    """Send a mail; if Zoho rejects the cached access token, get a fresh one and try once more.

    Zoho can invalidate an access token before it expires, for example when the same refresh token
    is also used elsewhere (n8n, another copy of the portal) and older access tokens get dropped.
    """
    try:
        return _send_mail_once(from_addr, to_addr, subject, body_text, pdf_path)
    except RuntimeError as exc:
        if not _token_rejected(exc):
            raise
        _token["value"], _token["expires"] = "", 0.0
        return _send_mail_once(from_addr, to_addr, subject, body_text, pdf_path)


def _send_mail_once(from_addr: str, to_addr: str, subject: str, body_text: str, pdf_path: Path | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "fromAddress": from_addr,
        "toAddress": to_addr,
        "subject": subject,
        "content": body_text,
        "mailFormat": "plaintext",
        "encoding": "UTF-8",
    }
    if pdf_path is not None:
        payload["attachments"] = [upload_attachment(pdf_path)]
    res = _request("POST", f"{_mail_url()}/api/accounts/{account_id()}/messages", _headers(), json.dumps(payload).encode(), timeout=60.0)
    code = int((res.get("status") or {}).get("code", 200))
    if code >= 300:
        raise RuntimeError(f"Zoho send failed: {res.get('status')}")
    return res
