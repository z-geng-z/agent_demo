from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from agents.intent import ANGRY, NEGATIVE, detect_intent
from agents.summary import build_summary
from guard.compliance import HARD_FORBIDDEN
from rag.retriever import get_kb
from services import ticket_service
from tools.orders import query_logistics, query_order


STATUS = {
    "pending": "待付款",
    "paid": "已付款，待发货",
    "shipped": "已发货",
    "completed": "已完成",
    "refunding": "退款处理中",
    "closed": "已关闭",
}
PRIORITY = {"high": "高风险", "medium": "需关注", "low": "正常"}


def _messages(db: sqlite3.Connection, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
    try:
        rows = db.execute(
            "SELECT role,content,intent,created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in reversed(rows)]


def _last_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message["role"] == "user":
            return message["content"] or ""
    return ""


def _context_query(messages: list[dict[str, Any]]) -> str:
    users = [message["content"] for message in messages if message["role"] == "user" and message.get("content")]
    if not users:
        return ""
    query = users[-1]
    if re.search(r"这个|这件|这款|这双|它|那个|那款|刚才", query) and len(users) >= 2:
        query = f"{query} {users[-2]}"
    return query


def _orders(db: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT o.*,p.title FROM orders o JOIN products p ON p.sku_id=o.sku_id WHERE o.user_id=? ORDER BY o.created_at DESC",
        (user_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _latest_order(db: sqlite3.Connection, user_id: int, message: str) -> dict[str, Any] | None:
    match = re.search(r"SG\d{11}", message or "", re.I)
    if match:
        order = query_order(db, match.group(0).upper(), user_id)
        if order:
            return order
    orders = _orders(db, user_id)
    return orders[0] if orders else None


def _tickets(db: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT * FROM tickets WHERE session_id=? AND status IN ('待处理','处理中','待客户回复') ORDER BY ticket_id DESC",
        (session_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _risk(messages: list[dict[str, Any]], session: sqlite3.Row, order: dict[str, Any] | None, tickets: list[dict[str, Any]]) -> dict[str, Any]:
    last_user = _last_user(messages)
    reasons: list[str] = []
    if ANGRY.search(last_user):
        reasons.append("用户出现愤怒/投诉表达")
    if detect_intent(last_user)[0] == "complaint":
        reasons.append("意图为投诉或要求人工")
    if NEGATIVE.search(last_user) and not reasons:
        reasons.append("用户情绪偏负面")
    overdue_count = 0
    if tickets:
        overdue = [ticket for ticket in tickets if ticket.get("sla_due_at") and ticket.get("sla_due_at") < datetime.now().strftime("%Y-%m-%d %H:%M")]
        overdue_count = len(overdue)
        if overdue:
            reasons.append(f"关联工单 {len(overdue)} 张已超过 SLA")
    if order and float(order.get("amount") or 0) >= 1000:
        reasons.append("订单金额较高，需谨慎承诺")
    if order and order.get("status") == "refunding":
        reasons.append("订单处于退款处理中")
    if overdue_count >= 2 or len(reasons) >= 3 or any("投诉" in reason or "愤怒" in reason for reason in reasons):
        level = "high"
    elif reasons:
        level = "medium"
    else:
        level = "low"
    return {"level": level, "label": PRIORITY[level], "reasons": reasons or ["暂无明显风险"]}


def _status_text(order: dict[str, Any], logistics: dict[str, Any] | None) -> str:
    text = f"订单 {order['order_id']}（{order['title']}）当前状态：{STATUS.get(order['status'], order['status'])}，金额 ¥{order['amount']:.2f}。"
    if logistics:
        text += f" 物流：{logistics['carrier']} {logistics['status']}，{logistics['latest_event']}，预计 {logistics['eta']} 送达。"
    return text


def _drafts(
    message: str,
    intent: str,
    order: dict[str, Any] | None,
    logistics: dict[str, Any] | None,
    policies: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    policy = policies[0] if policies else None
    policy_id = policy["policy_id"] if policy else None
    policy_text = policy["text"] if policy else ""
    voice = "您好，"
    if intent == "complaint" or ANGRY.search(message):
        drafts = [
            {
                "tone": "安抚优先",
                "text": "非常理解您现在的心情，也很抱歉给您带来不好的体验。我已经记录您反馈的问题，会优先为您核实订单和物流情况，并尽快给您明确的处理进展。",
                "grounded": "服务规范",
                "confidence": "high",
            },
            {
                "tone": "标准",
                "text": "抱歉让您久等了，我先为您核实订单和物流状态，确认后会第一时间把处理方案同步给您。",
                "grounded": "订单上下文",
                "confidence": "high",
            },
        ]
        if order:
            drafts.append({
                "tone": "带订单信息",
                "text": f"抱歉给您带来不便。我查到您的订单 {order['order_id']} 当前为{STATUS.get(order['status'], order['status'])}，我马上为您核实物流和处理方案，请稍等。",
                "grounded": f"订单 {order['order_id']}",
                "confidence": "high",
            })
        return drafts

    if intent == "ticket":
        if tickets:
            ticket = tickets[0]
            return _clean([
                {
                    "tone": "标准",
                    "text": f"{voice}您的工单 TK-{ticket['ticket_id']:04d} 当前状态为「{ticket['status']}」，分类 {ticket['category']}。我们会按 SLA 继续跟进，有进展会第一时间同步您；如需补充信息可以直接告诉我。",
                    "grounded": f"工单 TK-{ticket['ticket_id']:04d}",
                    "confidence": "high",
                },
                {
                    "tone": "简洁",
                    "text": f"{voice}工单 TK-{ticket['ticket_id']:04d} 正在{ticket['status']}，有进展我会及时同步。",
                    "grounded": f"工单 TK-{ticket['ticket_id']:04d}",
                    "confidence": "high",
                },
            ])
        return _clean([
            {
                "tone": "标准",
                "text": f"{voice}我已经记录您的问题，可以帮您登记工单跟进；请补充具体问题、订单号和期望处理方式。",
                "grounded": "工单登记规范",
                "confidence": "high",
            },
            {
                "tone": "简洁",
                "text": f"{voice}请补充订单号和具体问题，我帮您登记工单。",
                "grounded": "工单登记规范",
                "confidence": "high",
            },
        ])

    if order and intent == "aftersale" and (re.search(r"物流|快递|到哪|送达|派送|发货", message) or order.get("status") == "shipped"):
        base = _status_text(order, logistics)
        drafts = [
            {
                "tone": "标准",
                "text": f"{voice}{base} 如果超过预计时间仍没有更新，我可以帮您提交物流异常核实。",
                "grounded": f"订单 {order['order_id']}" + (f" / {policy_id}" if policy_id else ""),
                "confidence": "high",
            },
            {
                "tone": "安抚",
                "text": f"{voice}让您久等了，我帮您查了一下：{base} 我会继续关注物流，有异常第一时间同步您。",
                "grounded": f"订单 {order['order_id']}",
                "confidence": "high",
            },
            {
                "tone": "简洁",
                "text": f"{voice}{order['order_id']} 目前已发货，物流正在运输中，预计 {logistics['eta'] if logistics else '按页面显示'} 送达。",
                "grounded": f"订单 {order['order_id']}",
                "confidence": "medium",
            },
        ]
        return _clean(drafts)

    if order and intent == "aftersale" and re.search(r"退|换|退款", message):
        base = _status_text(order, logistics)
        drafts = [
            {
                "tone": "标准",
                "text": f"{voice}{base} {policy_text[:100]} 您可以在订单详情提交退货退款申请，最终结果以平台审核为准。",
                "grounded": policy_id or f"订单 {order['order_id']}",
                "confidence": "high",
            },
            {
                "tone": "简洁",
                "text": f"{voice}您可以在订单详情选择退货退款，按页面提示填写原因并寄回商品；审核通过后按原支付渠道退款。",
                "grounded": policy_id or "售后流程",
                "confidence": "high",
            },
            {
                "tone": "补充说明",
                "text": f"{voice}退货时请保持商品、配件和包装完好；质量问题请上传照片，平台核实后会按规则处理。依据 {policy_id or '售后政策'}。",
                "grounded": policy_id or "售后政策",
                "confidence": "medium",
            },
        ]
        return _clean(drafts)

    if order and intent == "aftersale" and re.search(r"发票|开票", message):
        drafts = [
            {
                "tone": "标准",
                "text": f"{voice}订单完成后可在订单详情申请电子发票，填写抬头和税号后提交，开具状态可在发票记录查看。{('依据 ' + policy_id) if policy_id else ''}",
                "grounded": policy_id or "发票规则",
                "confidence": "high",
            },
            {
                "tone": "简洁",
                "text": f"{voice}可以开电子发票，请在订单详情提交申请；企业专票需要额外资料，审核周期通常为 5-10 个工作日。",
                "grounded": policy_id or "发票规则",
                "confidence": "medium",
            },
        ]
        return _clean(drafts)

    if intent == "presale":
        kb = get_kb()
        product = kb.search_product(message, limit=1, threshold=0.6)
        if not product:
            return _clean([
                {
                    "tone": "标准",
                    "text": f"{voice}请问您咨询的是哪款商品？可以把商品名称或款号发给我，我帮您核对具体参数和库存。",
                    "grounded": "商品咨询规范",
                    "confidence": "high",
                },
                {
                    "tone": "简洁",
                    "text": f"{voice}麻烦发一下商品名称或款号，我帮您查对应参数。",
                    "grounded": "商品咨询规范",
                    "confidence": "high",
                },
            ])
        snippet = product[0]["text"]
        drafts = [
            {
                "tone": "标准",
                "text": f"{voice}{snippet} 您更关注哪一项参数？我可以继续帮您核对。",
                "grounded": f"商品知识库 / SKU {product[0]['doc_id']}",
                "confidence": "high",
            },
            {
                "tone": "简洁",
                "text": f"{voice}{snippet[:80]} 还有其他想了解的吗？",
                "grounded": "商品知识库",
                "confidence": "medium",
            },
        ]
        return _clean(drafts)

    drafts = [
        {
            "tone": "标准",
            "text": "您好，为了准确帮您处理，请提供订单号（SG 开头）或具体问题描述，我先为您核实订单和售后政策。",
            "grounded": "服务规范",
            "confidence": "high",
        },
        {
            "tone": "简洁",
            "text": "您好，请提供订单号或问题截图，我帮您核实处理。",
            "grounded": "服务规范",
            "confidence": "high",
        },
    ]
    return _clean(drafts)


def _clean(drafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for draft in drafts:
        text = re.sub(r"\s+", " ", draft["text"]).strip()
        if HARD_FORBIDDEN.search(text):
            text = "关于该处理结果我需要进一步核实，确认后会第一时间同步给您。"
        result.append({**draft, "text": text[:260]})
    return result


def _knowledge(message: str, intent: str) -> list[dict[str, Any]]:
    kb = get_kb()
    items: list[dict[str, Any]] = []
    for policy in kb.search_policy(message, limit=2, threshold=0.12):
        items.append({
            "kind": "policy",
            "doc_id": policy["policy_id"],
            "title": policy.get("title"),
            "source": policy.get("source"),
            "snippet": policy.get("text", "")[:180],
            "score": policy.get("score"),
        })
    for faq in kb.search_faq(message, limit=2, threshold=0.22):
        items.append({
            "kind": "faq",
            "doc_id": faq["faq_id"],
            "title": faq.get("title"),
            "source": faq.get("source"),
            "snippet": faq.get("text", "")[:180],
            "score": faq.get("score"),
        })
    if intent == "presale":
        for product in kb.search_product(message, limit=2, threshold=0.6):
            items.append({
                "kind": "product",
                "doc_id": str(product["doc_id"]),
                "title": product.get("title"),
                "source": product.get("source"),
                "snippet": product.get("text", "")[:180],
                "score": product.get("score"),
            })
    seen: set[str] = set()
    unique = []
    for item in sorted(items, key=lambda value: value.get("score") or 0, reverse=True):
        key = f"{item['kind']}:{item['doc_id']}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique[:4]


def _quality_tips(messages: list[dict[str, Any]], risk: dict[str, Any], tickets: list[dict[str, Any]], order: dict[str, Any] | None) -> list[str]:
    tips: list[str] = []
    last_user = _last_user(messages)
    if risk["level"] == "high":
        tips.append("先安抚情绪并确认诉求，再给出处理方案，避免机械重复话术。")
    if detect_intent(last_user)[0] == "aftersale" and not order:
        tips.append("售后问题先核对订单号与账号归属，不要跨账号查询或承诺结果。")
    if order and order.get("amount", 0) >= 1000:
        tips.append("订单金额较高，涉及退款/补偿时先确认权限，再引导审批或转人工。")
    if tickets:
        tips.append(f"当前关联 {len(tickets)} 张未完结工单，回复后记得同步处理记录与 SLA。")
    if not tips:
        tips.append("当前会话风险较低，保持标准服务话术并确认客户是否还有其他问题。")
    return tips


def _next_actions(order: dict[str, Any] | None, tickets: list[dict[str, Any]], session: sqlite3.Row) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if order:
        actions.append({"key": "order", "label": "查询订单", "kind": "tool", "description": f"查看 {order['order_id']} 的完整状态"})
        if order.get("status") in {"shipped", "completed", "refunding"}:
            actions.append({"key": "logistics", "label": "查询物流", "kind": "tool", "description": "查看承运商轨迹与预计送达"})
    actions.append({"key": "policy", "label": "查政策依据", "kind": "tool", "description": "检索当前问题的售后条款"})
    actions.append({"key": "ticket", "label": "创建工单", "kind": "ticket", "description": "需要跨部门跟进时登记"})
    if not tickets:
        actions.append({"key": "escalate", "label": "转人工", "kind": "transfer", "description": "进入人工队列并同步摘要"})
    actions.append({"key": "resolve", "label": "结束接待", "kind": "resolve", "description": "关闭会话并解决关联工单"})
    return actions


def _agent_stats(db: sqlite3.Connection, session: sqlite3.Row) -> dict[str, Any]:
    waiting = db.execute("SELECT COUNT(*) FROM sessions WHERE status='待接入'").fetchone()[0]
    open_tickets = db.execute("SELECT COUNT(*) FROM tickets WHERE status IN ('待处理','处理中','待客户回复')").fetchone()[0]
    overdue = db.execute(
        "SELECT COUNT(*) FROM tickets WHERE status IN ('待处理','处理中','待客户回复') AND sla_due_at IS NOT NULL AND sla_due_at < ?",
        (datetime.now().strftime("%Y-%m-%d %H:%M"),),
    ).fetchone()[0]
    today = datetime.now().strftime("%Y-%m-%d")
    resolved_today = db.execute(
        "SELECT COUNT(*) FROM tickets WHERE resolved_at LIKE ?",
        (f"{today}%",),
    ).fetchone()[0]
    return {
        "waiting_sessions": int(waiting),
        "open_tickets": int(open_tickets),
        "overdue_tickets": int(overdue),
        "resolved_today": int(resolved_today),
    }


def build_copilot(db: sqlite3.Connection, session: sqlite3.Row) -> dict[str, Any]:
    messages = _messages(db, session["session_id"])
    last_user = _last_user(messages)
    query = _context_query(messages) or last_user
    intent, _sentiment = detect_intent(query)
    order = _latest_order(db, int(session["user_id"]), query)
    logistics = query_logistics(db, order["order_id"]) if order else None
    policies = get_kb().search_policy(query or "售后政策", limit=2, threshold=0.12)
    tickets = _tickets(db, session["session_id"])
    risk = _risk(messages, session, order, tickets)
    summary = build_summary(db, session)
    drafts = _drafts(query, intent, order, logistics, policies, tickets)
    return {
        "session_id": session["session_id"],
        "intent": intent,
        "customer": {
            "name": session["name"],
            "user_id": session["user_id"],
            "status": session["status"],
            "channel": session["channel"],
        },
        "summary": summary["text"],
        "risk": risk,
        "order": order,
        "logistics": logistics,
        "tickets": tickets,
        "suggested_replies": drafts,
        "next_actions": _next_actions(order, tickets, session),
        "knowledge": _knowledge(query, intent),
        "quality_tips": _quality_tips(messages, risk, tickets, order),
        "agent_stats": _agent_stats(db, session),
    }


def run_action(db: sqlite3.Connection, session: sqlite3.Row, key: str) -> dict[str, Any]:
    messages = _messages(db, session["session_id"])
    last_user = _last_user(messages)
    order = _latest_order(db, int(session["user_id"]), last_user)
    if key == "order":
        if not order:
            return {"kind": "result", "title": "订单查询", "text": "当前账号下没有查到订单，请让客户提供订单号。", "citations": []}
        return {"kind": "result", "title": f"订单 {order['order_id']}", "text": _status_text(order, query_logistics(db, order["order_id"])), "citations": []}
    if key == "logistics":
        if not order:
            return {"kind": "result", "title": "物流查询", "text": "当前账号下没有查到订单，请先确认订单号。", "citations": []}
        logistics = query_logistics(db, order["order_id"])
        if not logistics:
            return {"kind": "result", "title": "物流查询", "text": f"订单 {order['order_id']} 暂无物流轨迹，可能尚未发货或承运商未回传。", "citations": []}
        return {
            "kind": "result",
            "title": f"物流 {order['order_id']}",
            "text": f"{logistics['carrier']} {logistics['status']}：{logistics['latest_event']}，预计 {logistics['eta']} 送达。",
            "citations": [],
        }
    if key == "policy":
        policies = get_kb().search_policy(last_user or "售后政策", limit=2, threshold=0.12)
        if not policies:
            return {"kind": "result", "title": "政策检索", "text": "没有检索到直接匹配的条款，建议转人工核实。", "citations": []}
        return {
            "kind": "result",
            "title": "政策依据",
            "text": "\n".join(f"· {item['policy_id']} {item['text']}" for item in policies),
            "citations": [{"doc_id": item["policy_id"], "title": item.get("title"), "source": item.get("source")} for item in policies],
        }
    if key in {"ticket", "escalate", "resolve"}:
        return {"kind": key, "title": {"ticket": "创建工单", "escalate": "转人工", "resolve": "结束接待"}[key], "text": ""}
    return {"kind": "result", "title": "未知操作", "text": "暂不支持该操作。", "citations": []}
