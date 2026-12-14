from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher
from typing import Any

from guard.compliance import HARD_FORBIDDEN, SOFT_FORBIDDEN
from rag.retriever import get_kb


MAX_ITEMS = 3
MAX_LEN = 12

FIRST_SCREEN = [
    {"text": "我的快递到哪了？", "type": "aftersale", "grounded": "tool", "query": "查询订单物流"},
    {"text": "怎么申请退货？", "type": "aftersale", "grounded": "policy_kb", "query": "七天无理由退货"},
    {"text": "现在有什么优惠？", "type": "presale", "grounded": "faq_kb", "query": "优惠券使用规则"},
]


def normalize(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?；;：:\"'“”‘’（）()【】\[\]]", "", (text or "").lower()).rstrip("吗呢呀吧")


def is_blocked(reply: Any, pre: Any) -> bool:
    if reply.need_human or reply.intent in {"complaint", "chitchat"}:
        return True
    if reply.confidence == "low" or getattr(pre, "sentiment", "normal") == "urgent":
        return True
    if getattr(pre, "slots", {}).get("ask_human"):
        return True
    text = reply.reply or ""
    if re.match(r"^(麻烦|请|可以).{0,14}(提供|补充|告诉我).{0,8}(订单号|工单号)", text):
        return True
    if text.lstrip().startswith("订单号（以 SG 开头）"):
        return True
    if "请提供工单号" in text and "TK-" not in text:
        return True
    return False


def _candidate(text: str, kind: str, grounded: str, query: str) -> dict[str, str]:
    return {"text": text, "type": kind, "grounded": grounded, "query": query}


def context_candidates(pre: Any, reply: Any) -> list[dict[str, str]]:
    intent = reply.intent
    issue = (reply.slots or {}).get("issue_type") or ""
    if intent == "aftersale":
        if not issue and re.search(r"物流|快递|到哪|送达|派送", getattr(pre, "message", "")):
            issue = "logistics"
        if issue == "logistics":
            return [
                _candidate("物流超时怎么办？", "aftersale", "policy_kb", "物流延迟处理"),
                _candidate("订单能改地址吗？", "aftersale", "policy_kb", "修改收货地址"),
                _candidate("怎么申请退货？", "aftersale", "policy_kb", "七天无理由退货"),
                _candidate("退款多久到账？", "aftersale", "policy_kb", "退款到账时效"),
                _candidate("运费谁承担？", "aftersale", "policy_kb", "运费承担规则"),
                _candidate("可以开发票吗？", "aftersale", "policy_kb", "发票申请"),
            ]
        if issue in {"refund", "exchange"}:
            return [
                _candidate("退款多久到账？", "aftersale", "policy_kb", "退款到账时效"),
                _candidate("运费谁承担？", "aftersale", "policy_kb", "运费承担规则"),
                _candidate("退货怎么寄回？", "aftersale", "policy_kb", "退货寄回包装要求"),
                _candidate("订单能改地址吗？", "aftersale", "policy_kb", "修改收货地址"),
                _candidate("怎么换货？", "aftersale", "policy_kb", "换货办理流程"),
                _candidate("可以开发票吗？", "aftersale", "policy_kb", "发票申请"),
            ]
        if issue == "invoice":
            return [
                _candidate("发票多久开好？", "aftersale", "policy_kb", "发票申请"),
                _candidate("发票能开专票吗？", "aftersale", "policy_kb", "企业增值税专票"),
                _candidate("怎么下载发票？", "aftersale", "policy_kb", "电子发票下载"),
                _candidate("退款多久到账？", "aftersale", "policy_kb", "退款到账时效"),
                _candidate("怎么查物流？", "aftersale", "policy_kb", "物流延迟处理"),
            ]
        return [
            _candidate("怎么查物流？", "aftersale", "policy_kb", "物流延迟处理"),
            _candidate("怎么申请退货？", "aftersale", "policy_kb", "七天无理由退货"),
            _candidate("退款多久到账？", "aftersale", "policy_kb", "退款到账时效"),
            _candidate("运费谁承担？", "aftersale", "policy_kb", "运费承担规则"),
            _candidate("可以开发票吗？", "aftersale", "policy_kb", "发票申请"),
        ]
    if intent == "presale":
        has_product = any(citation.kind == "product" for citation in (reply.citations or []))
        if has_product:
            return [
                _candidate("这款有优惠吗？", "presale", "product_kb", "商品价格 优惠"),
                _candidate("尺码怎么选？", "presale", "faq_kb", "身高体重怎么选尺码"),
                _candidate("可以退换吗？", "presale", "policy_kb", "七天无理由退货"),
                _candidate("多久能发货？", "presale", "policy_kb", "日常发货时效"),
                _candidate("可以开发票吗？", "presale", "policy_kb", "发票申请"),
                _candidate("质量问题怎么办？", "presale", "policy_kb", "质量问题退换"),
            ]
        return [
            _candidate("怎么选尺码？", "presale", "faq_kb", "身高体重怎么选尺码"),
            _candidate("有什么优惠？", "presale", "faq_kb", "优惠券使用规则"),
            _candidate("怎么申请退货？", "presale", "policy_kb", "七天无理由退货"),
            _candidate("多久能发货？", "presale", "policy_kb", "日常发货时效"),
            _candidate("可以开发票吗？", "presale", "policy_kb", "发票申请"),
        ]
    if intent == "ticket":
        return [
            _candidate("工单多久处理完？", "ticket", "tool", "工单进度"),
            _candidate("工单怎么补充？", "ticket", "tool", "工单补充"),
            _candidate("工单多久有回复？", "ticket", "policy_kb", "人工客服服务时间"),
            _candidate("工单怎么催办？", "ticket", "tool", "工单催办"),
            _candidate("工单结果在哪看？", "ticket", "tool", "工单结果"),
        ]
    return []


def first_screen_items() -> list[dict[str, str]]:
    return [dict(item) for item in FIRST_SCREEN]


def _grounded(item: dict[str, str], reply: Any) -> bool:
    grounded = item["grounded"]
    query = item.get("query") or item["text"]
    kb = get_kb()
    if grounded == "policy_kb":
        return bool(kb.search_policy(query, limit=1, threshold=0.15))
    if grounded == "faq_kb":
        return bool(kb.search_faq(query, limit=1, threshold=0.28))
    if grounded == "product_kb":
        if any(citation.kind == "product" for citation in (reply.citations or [])):
            return True
        return bool(kb.search_product(query, limit=1, threshold=0.2))
    if grounded == "tool":
        tools = set(reply.tools or [])
        slots = reply.slots or {}
        return bool(tools & {"query_order", "query_logistics", "query_ticket", "search_product_kb"}) or bool(
            slots.get("order_id") or slots.get("ticket_id")
        )
    return False


def _seen_texts(db: sqlite3.Connection, session_id: str) -> list[str]:
    seen: list[str] = []
    try:
        rows = db.execute(
            "SELECT role,content,meta FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 30",
            (session_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        return seen
    previous_suggestions_added = False
    for row in rows:
        if row["role"] == "user":
            seen.append(row["content"] or "")
        elif row["role"] == "assistant" and row["meta"] and not previous_suggestions_added:
            try:
                meta = json.loads(row["meta"])
                for item in meta.get("suggestions") or []:
                    seen.append(item.get("text") or "")
                previous_suggestions_added = True
            except (TypeError, json.JSONDecodeError):
                continue
    return seen


def _duplicate(text: str, seen: list[str]) -> bool:
    normalized = normalize(text)
    for previous in seen:
        candidate = normalize(previous)
        if not candidate:
            continue
        if normalized == candidate:
            return True
        if len(candidate) >= 4 and (normalized in candidate or candidate in normalized):
            return True
        if SequenceMatcher(None, normalized, candidate).ratio() >= 0.86:
            return True
    return False


def _safe(text: str) -> bool:
    return not HARD_FORBIDDEN.search(text) and not SOFT_FORBIDDEN.search(text)


def build_suggestions(db: sqlite3.Connection, session: Any, pre: Any, reply: Any) -> list[dict[str, str]]:
    if is_blocked(reply, pre):
        return []
    candidates = context_candidates(pre, reply)
    if not candidates:
        return []
    seen = _seen_texts(db, session["session_id"]) + [getattr(pre, "message", "")]
    result: list[dict[str, str]] = []
    for item in candidates:
        text = item["text"]
        if len(text) > MAX_LEN or not _safe(text) or _duplicate(text, seen + [entry["text"] for entry in result]):
            continue
        if not _grounded(item, reply):
            continue
        result.append({"text": text, "type": item["type"], "grounded": item["grounded"]})
        if len(result) >= MAX_ITEMS:
            break
    return result


def stats(db: sqlite3.Connection) -> dict[str, Any]:
    try:
        rows = db.execute("SELECT id,session_id,role,source,meta,created_at FROM messages ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    assistant = [dict(row) for row in rows if row["role"] == "assistant"]
    user = [dict(row) for row in rows if row["role"] == "user"]
    rounds_with = 0
    impressions = 0
    eligible = 0
    for row in assistant:
        try:
            meta = json.loads(row.get("meta") or "{}")
        except (TypeError, json.JSONDecodeError):
            meta = {}
        if "suggestions" not in meta:
            continue
        eligible += 1
        suggestions = meta.get("suggestions") or []
        if suggestions:
            rounds_with += 1
            impressions += len(suggestions)
    clicks = [row for row in user if row.get("source") == "suggestion_click"]
    first_screen = [row for row in user if row.get("source") == "first_screen"]
    by_session: dict[str, int] = {}
    for row in user:
        by_session[row["session_id"]] = by_session.get(row["session_id"], 0) + 1
    avg_turns = round(sum(by_session.values()) / len(by_session), 2) if by_session else 0
    # 点选之后的下一条助手回复未转人工，视为该轮未升级。
    resolved_after_click = 0
    for row in clicks:
        following = next((item for item in assistant if item["id"] > row["id"] and item["session_id"] == row["session_id"]), None)
        if following:
            try:
                meta = json.loads(following.get("meta") or "{}")
            except (TypeError, json.JSONDecodeError):
                meta = {}
            if not meta.get("need_human"):
                resolved_after_click += 1
    return {
        "replies": len(assistant),
        "eligible_replies": eligible,
        "rounds_with_suggestions": rounds_with,
        "display_rate": round(rounds_with / eligible, 3) if eligible else 0,
        "impressions": impressions,
        "clicks": len(clicks),
        "ctr": round(len(clicks) / impressions, 3) if impressions else 0,
        "click_turn_rate": round(len(clicks) / rounds_with, 3) if rounds_with else 0,
        "first_screen_clicks": len(first_screen),
        "avg_turns": avg_turns,
        "click_resolution_rate": round(resolved_after_click / len(clicks), 3) if clicks else 0,
    }
