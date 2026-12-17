from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from . import database as db
from .config import DEMO_MODE, IS_VERCEL


EXTRACTION_PROMPT = """You are an expert document data extraction system for Delivery Orders (DO) and Sales Orders (SO).
Carefully inspect the uploaded Delivery Order / Sales Order image (it may be rotated sideways or upside down).
Extract all fields accurately and return ONLY valid JSON matching this exact structure:
{
  "rotation_deg": 0,
  "do_no": "",
  "po_no": "",
  "order_date": "",
  "terms": "",
  "customer_name": "",
  "customer_address": "",
  "customer_attn": "",
  "customer_email": "",
  "gst_rate": 9.0,
  "confidence": 0.95,
  "line_items": [
    {
      "item_no": "1",
      "qty": 1,
      "unit": "",
      "description": "",
      "rate": 0.0,
      "amount": 0.0
    }
  ]
}
Rules:
- "rotation_deg": clockwise degrees needed to make the document upright (0, 90, 180, or 270). For example, if text reads bottom-to-top (rotated 90° counterclockwise), return 90.
- "customer_name": the billed/receiving customer company name (NOT the issuing supplier header company unless no separate customer exists).
- "customer_address": multi-line address joined with "\\n".
- "customer_attn": attention person name (e.g. "Mr Arun" without the "Attn :" prefix).
- "do_no": Delivery Order No. or Sales Order No.
- "order_date": preserve date string as printed (e.g. "10.12.2026").
- "terms": e.g. "C.O.D", "Net 30", etc.
- For "line_items": one entry per row of the items table (use the item-number and Qty columns to see where each row starts; a description wrapping over several lines is still ONE row; never merge two rows or split one). Extract every item row. Preserve multi-line item descriptions separated by "\\n", excluding standalone footer tax word "GST" if it's just a stamp/note unless part of item spec. If unit price/rate or amount is NOT printed on the DO, set rate=0.0 and amount=0.0.
- Return ONLY JSON, no markdown fences or commentary."""


def _pdf_to_pil(file_path: Path) -> tuple[Image.Image, str]:
    """Render page 1 of a PDF to PIL Image and also extract raw text if embedded."""
    extracted_text = ""
    try:
        import pdfplumber

        with pdfplumber.open(str(file_path)) as pdf:
            if pdf.pages:
                extracted_text = "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception:
        pass

    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(file_path))
    page = doc[0]
    bitmap = page.render(scale=3.0)  # ~216 DPI: keeps small table text and item numbers crisp
    pil_img = bitmap.to_pil()
    return pil_img, extracted_text


def _load_document_image(file_path: Path) -> tuple[Image.Image, str]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return _pdf_to_pil(file_path)
    img = Image.open(file_path)
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img, ""


def _pil_to_base64_jpeg(img: Image.Image, max_dim: int | None = None) -> str:
    if max_dim is None:
        max_dim = int(os.getenv("OCR_IMAGE_MAX_PX", "1280"))
    copy = img.copy()
    if copy.mode != "RGB":
        copy = copy.convert("RGB")
    w, h = copy.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        copy = copy.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copy.save(buf, format="JPEG", quality=int(os.getenv("OCR_IMAGE_QUALITY", "80")))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_with_openai(img: Image.Image, settings: dict[str, str]) -> dict[str, Any]:
    from openai import OpenAI

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not configured")

    b64 = _pil_to_base64_jpeg(img, max_dim=int(os.getenv("VISION_IMAGE_MAX_PX", "2000")))
    # Per-call limit: a hung free-tier model should hand over to the next model quickly.
    client = OpenAI(api_key=api_key, timeout=float(os.getenv("VISION_TIMEOUT", "25")), max_retries=0)
    model = settings.get("openai_model") or "gpt-4o-mini"
    # Models to try in order: the main one, then any comma-separated fallbacks
    # (e.g. OPENAI_FALLBACK_MODELS=gemini-3.1-flash-lite). A model that answers "busy" gets one
    # retry after a short pause; a model that times out (VISION_TIMEOUT, default 25 s) is skipped.
    fallbacks = [m.strip() for m in os.getenv("OPENAI_FALLBACK_MODELS", "").split(",") if m.strip()]
    retry_wait = float(os.getenv("OCR_RETRY_SECONDS", "4"))
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": EXTRACTION_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}},
            ],
        }
    ]
    last_exc: Exception | None = None
    for candidate in [model] + [m for m in fallbacks if m != model]:
        for attempt in range(2):
            try:
                resp = client.chat.completions.create(
                    model=candidate, temperature=0.0, response_format={"type": "json_object"}, messages=messages
                )
                content = resp.choices[0].message.content or "{}"
                parsed = _parse_json_text(content)
                parsed["extraction_engine"] = f"openai:{candidate}"
                return parsed
            except Exception as exc:  # 429 / 503 / timeout / 404 for a bad model name
                last_exc = exc
                status = getattr(exc, "status_code", None)
                # Only a quick "busy" answer (429 / 5xx) is worth one more try on the same model.
                # A timeout or unknown model goes straight to the next model instead of waiting again.
                if attempt == 0 and status in (429, 500, 502, 503, 504):
                    time.sleep(retry_wait)
                    continue
                break
    raise RuntimeError(str(last_exc) if last_exc else "Vision model gave no answer")


def _parse_json_text(text: str) -> dict[str, Any]:
    """Parse JSON from a model reply, tolerating text or code fences around it."""
    text = str(text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text[start : end + 1])


def _ocr_space_text(img: Image.Image) -> str:
    """OCR.space free API: photo -> plain text (table mode keeps rows in order)."""
    import urllib.request

    api_key = os.getenv("OCRSPACE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OCRSPACE_API_KEY not configured")
    # Free plan: 1 MB per file. Keep the image comfortably under that.
    b64 = _pil_to_base64_jpeg(img, max_dim=int(os.getenv("OCRSPACE_MAX_PX", "1600")))
    while len(b64) > 1_000_000:
        b64 = _pil_to_base64_jpeg(img, max_dim=int(len(b64) ** 0.5 * 0.8))
    fields = {
        "base64Image": "data:image/jpeg;base64," + b64,
        "language": "eng",
        "isTable": "true",
        "detectOrientation": "true",
        "scale": "true",
        "OCREngine": os.getenv("OCRSPACE_ENGINE", "2"),
    }
    boundary = "----orderdesk" + uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        os.getenv("OCRSPACE_URL", "https://api.ocr.space/parse/image"),
        data=body,
        method="POST",
        headers={"apikey": api_key, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=float(os.getenv("OPENAI_TIMEOUT", "90"))) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    if res.get("IsErroredOnProcessing"):
        msg = res.get("ErrorMessage") or res.get("ErrorDetails") or res
        raise RuntimeError(f"OCR.space: {msg if isinstance(msg, str) else ' '.join(map(str, msg))}")
    text = "\n".join((r.get("ParsedText") or "") for r in res.get("ParsedResults") or [])
    if not text.strip():
        raise RuntimeError("OCR.space returned no text")
    return text


TEXT_PROMPT = """You are an expert at reading Delivery Orders (DO) / Sales Orders from Singapore.
Below is the OCR text of one DO (table rows are kept in order; OCR may have small errors such as 0/O, 1/l).
Return ONLY a JSON object with exactly this structure:
{
  "do_no": "", "po_no": "", "order_date": "", "terms": "",
  "customer_name": "", "customer_address": "", "customer_attn": "", "customer_email": "",
  "gst_rate": 9.0, "confidence": 0.9,
  "line_items": [{"item_no": "1", "qty": 1, "unit": "", "description": "", "rate": 0.0, "amount": 0.0}]
}
Rules:
- customer_* is the company the goods were delivered to (NOT the supplier in the letterhead, e.g. the issuing company whose Tel/GST Reg No appear at the top).
- customer_address: address lines joined with "\\n". customer_attn: the name after "Attn :" without the prefix.
- do_no: the DO / SO number only. order_date exactly as printed (e.g. 10.12.2026). terms as printed (e.g. C.O.D); fix obvious OCR slips like "C.0.D" -> "C.O.D".
- line_items: one entry per ROW of the items table. Use the Item / S/No column (1, 2, 3 ...) and the Qty column to see where each row starts: a new item number or a new quantity means a new row. A description that wraps over several lines belongs to ONE row; join its lines with "\\n". Never merge two rows into one item and never split one row into two. Count the rows before answering and make sure line_items has the same number.
- Drop stamps, signatures and lone words like "GST".
- qty must be a number. rate and amount only if printed, else 0.0. Use "" for anything missing.
- Return ONLY JSON, no commentary."""


def _extract_with_text_llm(text: str, settings: dict[str, str]) -> dict[str, Any]:
    """Turn OCR text into the DO JSON using a (cheap, fast) text model via an OpenAI-compatible API.
    Defaults to Groq if GROQ_API_KEY is set, otherwise the OPENAI_* settings (Gemini/OpenAI)."""
    from openai import OpenAI

    if os.getenv("GROQ_API_KEY", "").strip():
        client = OpenAI(
            api_key=os.getenv("GROQ_API_KEY").strip(),
            base_url=os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            timeout=float(os.getenv("OPENAI_TIMEOUT", "90")),
        )
        model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        engine = f"ocrspace+groq:{model}"
    else:
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Set GROQ_API_KEY or OPENAI_API_KEY to structure the OCR text")
        client = OpenAI(api_key=api_key, timeout=float(os.getenv("OPENAI_TIMEOUT", "90")))
        model = os.getenv("TEXT_MODEL") or settings.get("openai_model") or "gpt-4o-mini"
        engine = f"ocrspace+openai:{model}"
    resp = client.chat.completions.create(
        model=model,
        temperature=0.0,
        messages=[{"role": "user", "content": TEXT_PROMPT + "\n\nOCR TEXT:\n" + text[:12000]}],
    )
    parsed = _parse_json_text(resp.choices[0].message.content or "{}")
    parsed["extraction_engine"] = engine
    return parsed


def _extract_with_ocr_space(img: Image.Image, settings: dict[str, str]) -> dict[str, Any]:
    text = _ocr_space_text(img)
    try:
        parsed = _extract_with_text_llm(text, settings)
    except Exception as exc:
        # No text model available or it failed: fall back to the rule-based parser.
        parsed = _parse_ocr_text_heuristic(text, settings)
        parsed["extraction_engine"] = "ocrspace+rules"
        parsed["notes"] = f"Text model unavailable ({str(exc)[:200]}); rule-based parsing used"
    parsed["raw_ocr_text"] = text
    parsed.setdefault("rotation_deg", 0)
    return parsed


def _extract_with_anthropic(img: Image.Image, settings: dict[str, str]) -> dict[str, Any]:
    """Read the DO with Claude (Anthropic API). Needs ANTHROPIC_API_KEY."""
    import anthropic

    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not configured")

    b64 = _pil_to_base64_jpeg(img)
    model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    client = anthropic.Anthropic(api_key=api_key, timeout=float(os.getenv("OPENAI_TIMEOUT", "90")))
    resp = client.messages.create(
        model=model,
        max_tokens=2048,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                    {"type": "text", "text": EXTRACTION_PROMPT},
                ],
            }
        ],
    )
    text = "".join(block.text for block in resp.content if getattr(block, "type", "") == "text")
    start, end = text.find("{"), text.rfind("}")
    parsed = json.loads(text[start : end + 1] if start >= 0 else text)
    parsed["extraction_engine"] = f"anthropic:{model}"
    return parsed


def _score_ocr_text(text: str) -> int:
    upper = text.upper()
    keywords = [
        "DELIVERY ORDER",
        "SALES ORDER",
        "DESCRIPTION",
        "QTY",
        "UNIT",
        "ITEM",
        "DATE",
        "DO NO",
        "TERMS",
        "PTE LTD",
        "ATTN",
        "SINGAPORE",
        "RECEIVED",
    ]
    score = sum(10 for kw in keywords if kw in upper)
    # Prefer outputs with readable alphanumeric density
    alnum = sum(c.isalnum() for c in text)
    return score + min(alnum // 15, 30)


def tesseract_available(settings: dict[str, str] | None = None) -> bool:
    """True if a Tesseract binary can be found (configured path, or on PATH)."""
    import shutil

    cmd = (settings or {}).get("tesseract_cmd") or os.getenv("TESSERACT_CMD", "")
    if cmd and Path(cmd).exists():
        return True
    return bool(shutil.which("tesseract"))


def _auto_rotate_tesseract(img: Image.Image, tesseract_cmd: str) -> tuple[int, str]:
    import pytesseract

    if tesseract_cmd and Path(tesseract_cmd).exists():
        pytesseract.pytesseract.tesseract_cmd = tesseract_cmd

    # Exact 2x upscale & autocontrast for crisp Tesseract OCR on phone photos
    work = ImageOps.autocontrast(img.convert("L"))
    if max(work.size) < 1800:
        work = work.resize((work.width * 2, work.height * 2), Image.Resampling.LANCZOS)
    elif max(work.size) > 2600:
        scale = 2200 / float(max(work.size))
        work = work.resize((int(work.width * scale), int(work.height * scale)), Image.Resampling.LANCZOS)

    best_deg = 0
    best_text = ""
    best_score = -1
    best_rot_img = work
    for cw_deg in (0, 90, 270, 180):
        # PIL.Image.rotate takes counter-clockwise degrees
        rotated = work.rotate(-cw_deg, expand=True) if cw_deg else work
        txt = pytesseract.image_to_string(rotated, config="--psm 6")
        sc = _score_ocr_text(txt)
        if sc > best_score:
            best_score = sc
            best_deg = cw_deg
            best_text = txt
            best_rot_img = rotated
        if sc >= 70:
            break

    # Supplement with sparse-text (--psm 11) on full upright image AND cropped metadata region
    extra_chunks: list[str] = []
    try:
        sparse_txt = pytesseract.image_to_string(best_rot_img, config="--psm 11")
        if sparse_txt.strip():
            extra_chunks.append(sparse_txt)
    except Exception:
        pass

    try:
        rw, rh = best_rot_img.size
        meta_crop = best_rot_img.crop((int(rw * 0.45), int(rh * 0.15), int(rw * 0.96), int(rh * 0.40)))
        meta_txt = pytesseract.image_to_string(meta_crop, config="--psm 11")
        if meta_txt.strip():
            extra_chunks.append(meta_txt)
    except Exception:
        pass

    if extra_chunks:
        best_text = best_text + "\n---META---\n" + "\n".join(extra_chunks)
    return best_deg, best_text


def _parse_ocr_text_heuristic(text: str, settings: dict[str, str]) -> dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() not in ("---SPARSE---", "---META---")]
    joined = "\n".join(lines)

    # Extract meta block separately if present (cleaner dates/DO numbers without supplier tel/reg noise)
    meta_section = text.split("---META---", 1)[1] if "---META---" in text else joined
    ignore_nums = {
        settings.get("company_tel", "68622960"),
        settings.get("company_reg_no", "201218185K"),
        "628630",
        "627607",
    }

    # DO / SO No. (requires explicit No/# label or SO-/DO- prefix)
    do_no = ""
    for pat in [
        r"(?:DO|D\.O\.|00|O0|SO|S\.O\.)\s*(?:No\.?|#)\s*[,:\-\n\s]*([A-Z0-9\-\/]{3,14})",
        r"\b(SO-\d{3,}|DO-\d{3,})\b",
    ]:
        for m in re.finditer(pat, meta_section, re.IGNORECASE):
            cand = m.group(1).strip()
            if cand.upper() not in ("DATE", "TERMS", "STANDARD", "MECPRO", "NO", "PO") and cand not in ignore_nums and any(ch.isdigit() for ch in cand):
                do_no = cand
                break
        if do_no:
            break

    # Fallback: 5-6 digit standalone number inside meta_section not matching phone/postal
    if not do_no:
        for m in re.finditer(r"\b(\d{5,7})\b", meta_section):
            cand = m.group(1)
            if cand not in ignore_nums:
                do_no = cand
                break

    # P.O. No.
    po_no = ""
    m_po = re.search(r"P\.?O\.?\s*No\.?\s*[:\-]?\s*([A-Z0-9\-\/]+)", meta_section, re.IGNORECASE)
    if m_po and m_po.group(1).upper() not in ("TERMS", "TERM", "DATE", "C.O.D", "C.O0.D", "COD") and any(ch.isdigit() for ch in m_po.group(1)):
        po_no = m_po.group(1).strip()

    # Date
    order_date = ""
    m_date = re.search(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\b", meta_section)
    if not m_date:
        m_date = re.search(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\b", joined)
    if m_date:
        order_date = m_date.group(1)

    # Terms
    terms = "C.O.D"
    if re.search(r"\bC\s*\W?\s*[O0]{1,2}\s*\W?\s*D\b", joined, re.IGNORECASE):
        terms = "C.O.D"
    else:
        m_terms = re.search(r"Terms?\s*[:\-]?\s*([A-Za-z0-9.\s]{2,20})", meta_section, re.IGNORECASE)
        if m_terms:
            candidate = m_terms.group(1).strip().splitlines()[0].strip()
            if candidate and "DUE" not in candidate.upper():
                terms = candidate

    # Attn
    customer_attn = ""
    m_attn = re.search(r"Attn\s*[:=\-]?\s*([^\n]+)", joined, re.IGNORECASE)
    if m_attn:
        customer_attn = re.sub(r"^[:=\-\s]+", "", m_attn.group(1)).strip()

    # Customer Name: check known directory first, then company suffixes
    company_name = settings.get("company_name", "MECPRO PTE LTD").upper()
    customer_name = ""
    customer_addr_lines: list[str] = []
    joined_up = joined.upper()
    for c in db.list_customers():
        tokens = [t for t in c["name"].upper().split() if len(t) > 3]
        if tokens and sum(1 for t in tokens if t in joined_up) >= max(2, len(tokens) - 1):
            customer_name = c["name"]
            customer_addr_lines = c.get("address", "").splitlines()
            if not customer_attn and c.get("attn"):
                customer_attn = c["attn"]
            break

    if not customer_name:
        for idx, ln in enumerate(lines):
            up = ln.upper()
            if company_name in up or "DELIVERY ORDER" in up or "LOK YANG" in up:
                continue
            if any(suf in up for suf in ("PTE LTD", "SDN BHD", "INC", "CORP", "TRADING", "ENGINEERING", "SERVICES", "TESTING")):
                # Strip trailing OCR table noise like "[ove ioame"
                customer_name = re.split(r"\s*[\[\|]", ln)[0].strip()
                for nxt in lines[idx + 1 : idx + 5]:
                    nxt_up = nxt.upper()
                    if any(stop in nxt_up for stop in ("ATTN", "ITEM", "QTY", "DESCRIPTION", "DATE", "DO NO")):
                        break
                    customer_addr_lines.append(nxt)
                break

    # Line items heuristic: look for "<item_no> <qty> <unit> <description...>"
    line_items: list[dict[str, Any]] = []
    item_pat = re.compile(r"^\s*(\d{1,2})\s+(\d+(?:\.\d+)?)\s+([A-Za-z]{1,15})\s+(.+)$")
    desc_buf: list[str] = []
    current_item: dict[str, Any] | None = None
    in_table = False

    for ln in lines:
        up = ln.upper()
        if "DESCRIPTION" in up or ("ITEM" in up and "QTY" in up):
            in_table = True
            continue
        if any(stop in up for stop in ("PLEASE ACKNOWLEDGE", "RECEIVED BY", "VEHICLE NO", "FOR MECPRO")):
            break
        m_item = item_pat.match(ln)
        if m_item:
            if current_item:
                current_item["description"] = "\n".join(desc_buf).strip()
                line_items.append(current_item)
            current_item = {
                "item_no": m_item.group(1),
                "qty": float(m_item.group(2)),
                "unit": m_item.group(3),
                "description": "",
                "rate": 0.0,
                "amount": 0.0,
            }
            desc_buf = [m_item.group(4).strip()]
            in_table = True
        elif in_table and current_item:
            if up not in ("GST",):
                desc_buf.append(ln)

    if current_item:
        current_item["description"] = "\n".join(desc_buf).strip()
        line_items.append(current_item)

    # Fallback: match against Rate Card keywords if grid lines hid item/qty prefix
    if not line_items:
        for r in db.list_rate_card():
            if r["keyword"].upper() in joined_up:
                qty_val = 1.0
                m_qty = re.search(r"(\d+)\s*places", joined, re.IGNORECASE)
                if m_qty:
                    qty_val = float(m_qty.group(1))
                line_items.append(
                    {
                        "item_no": "1",
                        "qty": qty_val,
                        "unit": r.get("unit") or "pcs",
                        "description": r.get("description_sample") or r["keyword"],
                        "rate": 0.0,
                        "amount": 0.0,
                        "suggested_rate": float(r["default_rate"]),
                    }
                )
                break

    if not line_items:
        line_items = [
            {
                "item_no": "1",
                "qty": 1.0,
                "unit": "pcs",
                "description": "(Verify extracted items from image)",
                "rate": 0.0,
                "amount": 0.0,
            }
        ]

    return {
        "do_no": do_no,
        "po_no": po_no,
        "order_date": order_date,
        "terms": terms,
        "customer_name": customer_name,
        "customer_address": "\n".join(customer_addr_lines),
        "customer_attn": customer_attn,
        "customer_email": "",
        "gst_rate": float(settings.get("default_gst_rate", 9.0)),
        "confidence": 0.65 if do_no or customer_name else 0.4,
        "line_items": line_items,
    }


def _extract_with_tesseract(img: Image.Image, embedded_text: str, settings: dict[str, str]) -> dict[str, Any]:
    tesseract_cmd = settings.get("tesseract_cmd", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    rot_deg = 0
    raw_text = embedded_text.strip()
    if not raw_text:
        rot_deg, raw_text = _auto_rotate_tesseract(img, tesseract_cmd)

    parsed = _parse_ocr_text_heuristic(raw_text, settings)
    parsed["rotation_deg"] = rot_deg
    parsed["raw_ocr_text"] = raw_text
    parsed["extraction_engine"] = "tesseract-ocr" if not embedded_text else "pdfplumber"
    return parsed


def _compute_due_date(order_date: str, terms: str) -> str:
    if not order_date:
        return ""
    up = (terms or "").upper()
    if "C.O.D" in up or "COD" in up or "CASH" in up:
        return order_date
    m_days = re.search(r"(\d+)\s*(?:DAY|D\b)", up)
    days = int(m_days.group(1)) if m_days else 0
    if days <= 0:
        return order_date
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(order_date.strip(), fmt) + timedelta(days=days)
            return dt.strftime(fmt)
        except ValueError:
            continue
    return order_date


def _strip_prefix(value: Any, *prefixes: str) -> str:
    """'PO-88412' -> '88412', 'DO No: 25298' -> '25298'. The UI adds the prefix back for display."""
    v = str(value or "").strip()
    for pre in prefixes:
        # prefix must be followed by "No", "#", a separator or a space (so "DOC-77" is left alone)
        v = re.sub(rf"^\s*{pre}\.?(?:\s*No\.?|\s*#|\s*[:\-]|\s+)\s*[:\-#\s]*", "", v, flags=re.IGNORECASE)
    return v.strip()


def _enrich_with_directory_and_rates(data: dict[str, Any], settings: dict[str, str]) -> dict[str, Any]:
    data["do_no"] = _strip_prefix(data.get("do_no"), "DO", "D\\.O", "SO", "S\\.O")
    data["po_no"] = _strip_prefix(data.get("po_no"), "PO", "P\\.O")
    customers = db.list_customers()
    rates = db.list_rate_card()

    cust_name = (data.get("customer_name") or "").strip()
    if cust_name:
        cust_upper = cust_name.upper()
        for c in customers:
            c_up = c["name"].upper()
            if c_up == cust_upper or c_up in cust_upper or cust_upper in c_up:
                if not data.get("customer_email") and c.get("email"):
                    data["customer_email"] = c["email"]
                if not data.get("customer_address") and c.get("address"):
                    data["customer_address"] = c["address"]
                if not data.get("customer_attn") and c.get("attn"):
                    data["customer_attn"] = c["attn"]
                if not data.get("terms") and c.get("default_terms"):
                    data["terms"] = c["default_terms"]
                break

    for idx, item in enumerate(data.get("line_items", []), start=1):
        item["item_no"] = str(item.get("item_no") or idx)
        qty = float(item.get("qty") or 1.0)
        rate = float(item.get("rate") or 0.0)
        suggested_rate = float(item.get("suggested_rate") or 0.0)
        desc = str(item.get("description") or "")
        if rate <= 0 and desc:
            desc_up = desc.upper()
            for r in rates:
                if r["keyword"].upper() in desc_up:
                    suggested_rate = float(r["default_rate"])
                    if not item.get("unit") and r.get("unit"):
                        item["unit"] = r["unit"]
                    break
        item["qty"] = qty
        item["rate"] = rate
        item["suggested_rate"] = suggested_rate
        item["amount"] = round(qty * rate, 2)

    if not data.get("invoice_no"):
        data["invoice_no"] = data.get("do_no", "")
    if not data.get("order_date"):
        data["order_date"] = datetime.now().strftime("%d.%m.%Y")
    if not data.get("terms"):
        data["terms"] = "C.O.D"
    if not data.get("due_date"):
        data["due_date"] = _compute_due_date(data["order_date"], data["terms"])
    if not data.get("gst_rate"):
        data["gst_rate"] = float(settings.get("default_gst_rate", 9.0))
    return data


def extract_delivery_order(file_path: Path) -> dict[str, Any]:
    """Extract DO/SO fields: vision model -> PDF text -> OCR.space + text model -> Tesseract, whichever is set up."""
    settings = db.get_settings()
    provider = (settings.get("ocr_provider") or "auto").lower()
    img, embedded_text = _load_document_image(file_path)

    result: dict[str, Any] | None = None
    last_error = ""

    # A software-made PDF already carries its text: it can be structured without OCR.
    def try_pdftext() -> None:
        nonlocal result, last_error
        if result is None and embedded_text.strip() and len(embedded_text.strip()) > 80:
            try:
                result = _extract_with_text_llm(embedded_text, settings)
                result["raw_ocr_text"] = embedded_text
                result.setdefault("rotation_deg", 0)
                result["extraction_engine"] = "pdftext+" + result["extraction_engine"].split("+", 1)[-1]
            except Exception as exc:
                last_error = (last_error + "; " if last_error else "") + str(exc)

    # Order of readers. Default ("auto"): fast OCR first (OCR.space -> text -> one small text-model call),
    # then a vision model only if OCR.space is unavailable or failed.
    def try_ocrspace() -> None:
        nonlocal result, last_error
        if result is None and os.getenv("OCRSPACE_API_KEY"):
            try:
                result = _extract_with_ocr_space(img, settings)
                if last_error:
                    result["notes"] = (f"Earlier reader failed ({last_error[:200]}); OCR.space used. " + str(result.get("notes") or "")).strip()
            except Exception as exc:
                last_error = (last_error + "; " if last_error else "") + str(exc)

    def try_vision() -> None:
        nonlocal result, last_error
        if result is None and os.getenv("ANTHROPIC_API_KEY") and provider in ("auto", "anthropic", "claude", "vision"):
            try:
                result = _extract_with_anthropic(img, settings)
            except Exception as exc:
                last_error = (last_error + "; " if last_error else "") + str(exc)
        if result is None and os.getenv("OPENAI_API_KEY") and provider in ("auto", "openai", "vision", "ocrspace"):
            try:
                result = _extract_with_openai(img, settings)
                if last_error:
                    result["notes"] = f"Earlier reader failed ({last_error[:100]}); vision model used"
            except Exception as exc:
                last_error = (last_error + "; " if last_error else "") + str(exc)

    # Default ("auto"): a vision model reads the page itself. It sees the table lines, so it keeps
    # every item row separate. OCR text loses those lines, and the text model can then merge a
    # multi-line description into the next row. OCR.space + text model stays as the fallback.
    if provider == "ocrspace":
        try_pdftext()
        try_ocrspace()
        try_vision()
    else:  # auto, vision, openai, anthropic, claude
        try_vision()
        try_pdftext()
        try_ocrspace()

    if (IS_VERCEL or DEMO_MODE) and result is None and not tesseract_available(settings):
        detail = last_error or "Vision OCR did not return an extraction."
        raise RuntimeError(f"Serverless Vision OCR failed: {detail[:200]}")

    if result is None:
        try:
            result = _extract_with_tesseract(img, embedded_text, settings)
            if last_error:
                result["notes"] = f"Vision fallback used ({last_error[:120]})"
        except Exception as exc:
            result = {
                "do_no": "",
                "po_no": "",
                "order_date": datetime.now().strftime("%d.%m.%Y"),
                "terms": "C.O.D",
                "customer_name": "",
                "customer_address": "",
                "customer_attn": "",
                "customer_email": "",
                "gst_rate": float(settings.get("default_gst_rate", 9.0)),
                "confidence": 0.0,
                "rotation_deg": 0,
                "extraction_engine": "manual",
                "raw_ocr_text": "",
                "notes": f"Auto-extraction error: {exc}",
                "line_items": [
                    {"item_no": "1", "qty": 1, "unit": "pcs", "description": "", "rate": 0.0, "amount": 0.0}
                ],
            }

    result = _enrich_with_directory_and_rates(result, settings)
    warnings = check_line_items(result)
    if warnings:
        result["notes"] = (str(result.get("notes") or "") + " " + ITEM_CHECK_PREFIX + " " + " ".join(warnings)).strip()
    return result


ITEM_CHECK_PREFIX = "Check items:"
_PRICE_TAIL = re.compile(r"\d[\d,]*\.\d{2}\s+\d[\d,]*\.\d{2}\s*$", re.M)


def check_line_items(data: dict[str, Any]) -> list[str]:
    """Rule checks after extraction, so a dropped or merged row is flagged instead of silently invoiced."""
    items = [i for i in data.get("line_items") or [] if isinstance(i, dict)]
    warnings: list[str] = []
    nums = []
    for it in items:
        m = re.match(r"\s*(\d+)\s*$", str(it.get("item_no") or ""))
        nums.append(int(m.group(1)) if m else None)
    if items and all(n is not None for n in nums):
        if nums != list(range(1, len(nums) + 1)):
            missing = sorted(set(range(1, max(nums) + 1)) - set(nums))
            warnings.append(
                f"item numbers read as {', '.join(map(str, nums))}"
                + (f" (missing {', '.join(map(str, missing))})" if missing else "")
                + "; a row may have been dropped or merged."
            )
    for idx, it in enumerate(items, start=1):
        if not str(it.get("description") or "").strip():
            warnings.append(f"row {idx} has no description.")
        elif _PRICE_TAIL.search(str(it.get("description"))):
            warnings.append(f"row {idx} description contains prices; rate/amount may be in the wrong field.")
        if float(it.get("qty") or 0) <= 0:
            warnings.append(f"row {idx} has no quantity.")
    engine = str(data.get("extraction_engine") or "")
    if engine and not engine.startswith(("openai:", "anthropic:")):
        warnings.append(f"read by the backup text reader ({engine}); compare items with the original.")
    return warnings
