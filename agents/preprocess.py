from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from agents.intent import ANGRY, NEGATIVE, extract_slots
from guard.sensitive import check as check_sensitive


PRONOUN = re.compile(r"这个|这款|这双|这件|这笔|那个|那款|它|刚才|上面|前面|该订单|此订单")
ORDER_PRONOUN = re.compile(r"这个订单|这笔订单|那笔订单|该订单|此订单|刚才.{0,4}订单|那单")
SKU_PRONOUN = re.compile(r"这个|这款|这双|这件|那个|那款|它|刚才")


@dataclass
class PreprocessResult:
    raw: str
    message: str
    rag_query: str
    sentiment: str
    slots: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    sensitive_category: str | None = None
    sensitive_word: str | None = None


def _history(db: sqlite3.Connection, session_id: str, limit: int = 8) -> list[sqlite3.Row]:
    try:
        rows = db.execute(
            "SELECT role,content,intent,created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return list(reversed(rows))


def normalize(text: str) -> str:
    text = (text or "").replace("\u3000", " ").replace("\u200b", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:1000]


def preprocess(db: sqlite3.Connection, session: sqlite3.Row, message: str) -> PreprocessResult:
    raw = message
    text = normalize(message)
    history = _history(db, session["session_id"])
    previous_user = [row["content"] for row in history if row["role"] == "user"]

    context: dict[str, Any] = {}
    for content in reversed(previous_user):
        order = re.search(r"SG\d{11}", content or "", re.I)
        if order:
            context["last_order_id"] = order.group(0).upper()
            break
    for content in reversed(previous_user):
        sku = re.search(r"(?<!\d)(210\d{2})(?!\d)", content or "")
        if sku:
            context["last_sku_id"] = int(sku.group(1))
            break
    if previous_user:
        context["last_user_message"] = previous_user[-1]

    slots = extract_slots(text)
    # 指代消解：先把“这个订单/这款”补成上下文中的具体单号/款号。
    if "order_id" not in slots and ORDER_PRONOUN.search(text) and context.get("last_order_id"):
        slots["order_id"] = context["last_order_id"]
        slots["resolved_order"] = True
    if "sku_id" not in slots and SKU_PRONOUN.search(text) and context.get("last_sku_id"):
        slots["sku_id"] = context["last_sku_id"]
        slots["resolved_sku"] = True

    # 检索 query 改写：指代词场景拼接上一轮用户问题，避免“这个/它”单独检索。
    rag_query = text
    if PRONOUN.search(text) and previous_user:
        rag_query = f"{text} {previous_user[-1]}"
    if context.get("last_order_id") and "订单" in text and "SG" not in text.upper():
        rag_query = f"{rag_query} 订单 {context['last_order_id']}"

    sensitive = check_sensitive(text)
    sentiment = "urgent" if ANGRY.search(text) else "negative" if NEGATIVE.search(text) else "normal"
    return PreprocessResult(
        raw=raw,
        message=text,
        rag_query=rag_query,
        sentiment=sentiment,
        slots=slots,
        context=context,
        sensitive_category=sensitive.category if sensitive.hit else None,
        sensitive_word=sensitive.matched if sensitive.hit else None,
    )
