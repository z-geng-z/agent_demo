from __future__ import annotations

import re
import sqlite3
from typing import Any

from guard.privacy import mask


CATEGORY_LABELS = {
    "presale": "售前商品咨询",
    "aftersale": "售后订单/物流/退换",
    "ticket": "工单处理",
    "complaint": "投诉与人工升级",
    "chitchat": "一般咨询",
}


def _rows(db: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
    try:
        return list(db.execute(sql, params).fetchall())
    except sqlite3.OperationalError:
        return []


def build_summary(db: sqlite3.Connection, session: sqlite3.Row) -> dict[str, Any]:
    """生成结构化会话摘要，供转人工时 10 秒内接上上下文。"""
    session_id = session["session_id"]
    user_id = session["user_id"]
    messages = _rows(
        db,
        "SELECT role,content,intent,created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 20",
        (session_id,),
    )
    messages.reverse()
    user_messages = [row["content"] for row in messages if row["role"] == "user"]
    intents = [row["intent"] for row in messages if row["intent"]]
    latest_intent = intents[-1] if intents else "aftersale"
    category = CATEGORY_LABELS.get(latest_intent, "售后订单/物流/退换")

    order_id = None
    for content in reversed(user_messages):
        match = re.search(r"SG\d{11}", content or "", re.I)
        if match:
            order_id = match.group(0).upper()
            break
    orders = _rows(
        db,
        "SELECT o.*,p.title FROM orders o JOIN products p ON p.sku_id=o.sku_id WHERE o.user_id=? ORDER BY o.created_at DESC LIMIT 3",
        (user_id,),
    )
    if not order_id and orders:
        order_id = orders[0]["order_id"]
    order = next((dict(row) for row in orders if row["order_id"] == order_id), None)
    if not order and orders:
        order = dict(orders[0])
        order_id = order["order_id"]

    tickets = _rows(
        db,
        "SELECT ticket_id,category,priority,status,summary FROM tickets WHERE session_id=? ORDER BY ticket_id DESC LIMIT 3",
        (session_id,),
    )
    existing = next((row for row in tickets if row["status"] != "已解决"), tickets[0] if tickets else None)

    tried = []
    if order:
        tried.append("query_order 订单查询")
    if order and order.get("status") in {"shipped", "completed"}:
        tried.append("query_logistics 物流查询")
    if any(re.search(r"退|换|运费|发票|政策", content or "") for content in user_messages):
        tried.append("search_policy_kb 政策检索")
    if any("商品" in (content or "") for content in user_messages):
        tried.append("search_product_kb 商品知识检索")
    if existing:
        tried.append(f"create_ticket 工单 TK-{existing['ticket_id']:04d}")
    if not tried:
        tried.append("意图识别与知识库检索")

    demand = mask(user_messages[-1]) if user_messages else "用户暂未说明诉求"
    negative = any(re.search(r"投诉|太差|垃圾|骗|气死|愤怒|差评|退款|退货", content or "") for content in user_messages)
    sentiment = "愤怒/投诉" if any(re.search(r"投诉|太差|垃圾|骗|气死|愤怒|差评", content or "") for content in user_messages) else "负面" if negative else "正常"
    suggestion = "优先响应情绪，核实订单/物流，必要时升级处理" if negative else "优先安抚并核实订单与政策，给出明确下一步"

    lines = [
        f"问题类别：{category}",
        f"涉及订单：{order_id or '未提供'}（{order['title'] if order else '暂无匹配订单'}）",
        f"用户诉求：{demand}",
        f"用户情绪：{sentiment}",
        f"已尝试步骤：{'、'.join(tried)}",
        f"建议处理：{suggestion}",
    ]
    if existing:
        lines.append(f"关联工单：TK-{existing['ticket_id']:04d}（{existing['status']}，P{existing['priority']}）")
    return {
        "category": category,
        "order_id": order_id,
        "order_title": order["title"] if order else None,
        "demand": demand,
        "sentiment": sentiment,
        "tried": tried,
        "suggestion": suggestion,
        "ticket_id": existing["ticket_id"] if existing else None,
        "text": "\n".join(lines),
    }
