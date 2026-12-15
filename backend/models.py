from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class LineItemIn(BaseModel):
    item_no: str = "1"
    qty: float = 1.0
    unit: str = "pcs"
    description: str = ""
    rate: float = 0.0
    amount: float = 0.0
    suggested_rate: float = 0.0


class OrderUpdate(BaseModel):
    do_no: str = ""
    invoice_no: str = ""
    po_no: str = ""
    order_date: str = ""
    due_date: str = ""
    terms: str = "C.O.D"
    customer_name: str = ""
    customer_address: str = ""
    customer_attn: str = ""
    customer_email: str = ""
    gst_rate: float = 9.0
    notes: str = ""
    rotation_deg: int = 0
    line_items: list[LineItemIn] = Field(default_factory=list)


class ApproveRequest(BaseModel):
    order: Optional[OrderUpdate] = None
    send_email: bool = True
    recipient_email: Optional[str] = None
    email_subject: Optional[str] = None
    email_body: Optional[str] = None


class RejectRequest(BaseModel):
    reason: str = "Details incorrect / rejected by reviewer"


class CustomerIn(BaseModel):
    name: str
    address: str = ""
    attn: str = ""
    email: str = ""
    default_terms: str = "C.O.D"


class RateItemIn(BaseModel):
    keyword: str
    unit: str = "pcs"
    default_rate: float = 0.0
    description_sample: str = ""


class SettingsUpdate(BaseModel):
    settings: dict[str, str]
