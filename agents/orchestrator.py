from __future__ import annotations

import re
import sqlite3

from agents.aftersale import answer_aftersale
from agents.intent import detect_intent, extract_slots
from agents.preprocess import PreprocessResult, preprocess
from agents.presale import answer_presale
from agents.result import AgentReply, Citation
from agents.summary import build_summary
from agents.ticket import answer_ticket, category_for, create_ticket_record
from guard.compliance import check as compliance_check
from rag.retriever import get_kb
from services.llm import classify_full
from services.suggestions import build_suggestions


_LOW_CONFIDENCE: dict[str, int] = {}


def _history(db: sqlite3.Connection, session_id: str, limit: int = 6) -> list[str]:
    try:
        rows = db.execute(
            "SELECT role,content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    labels = {"user": "用户", "assistant": "客服", "human": "人工客服"}
    return [f"{labels.get(row['role'], row['role'])}：{row['content']}" for row in reversed(rows)]


def _queue_position(db: sqlite3.Connection, session: sqlite3.Row) -> int:
    try:
        waiting = db.execute("SELECT COUNT(*) FROM sessions WHERE status='待接入'").fetchone()[0]
    except sqlite3.OperationalError:
        waiting = 0
    return int(waiting) + 1


def _ensure_ticket(db: sqlite3.Connection, session: sqlite3.Row, pre: PreprocessResult, summary: str) -> int:
    existing = db.execute(
        "SELECT ticket_id FROM tickets WHERE session_id=? AND status!='已解决' ORDER BY ticket_id DESC LIMIT 1",
        (session["session_id"],),
    ).fetchone()
    category, priority = category_for(pre.message)
    if existing:
        db.execute(
            "UPDATE tickets SET summary=?, category=?, priority=? WHERE ticket_id=?",
            (summary[:500], category, priority, existing["ticket_id"]),
        )
        return int(existing["ticket_id"])
    return create_ticket_record(db, session, category, priority, summary)


def _escalate(db: sqlite3.Connection, session: sqlite3.Row, pre: PreprocessResult) -> AgentReply:
    summary = build_summary(db, session)
    ticket_id = _ensure_ticket(db, session, pre, summary["text"])
    queue = _queue_position(db, session)
    reply = (
        "我理解您现在的感受，已经为您优先转接人工客服，当前排位第 "
        f"{queue} 位。人工客服会结合会话记录尽快跟进，您也可以继续补充订单号或问题细节。"
    )
    return AgentReply(
        reply=reply,
        intent="complaint",
        need_human=True,
        tools=["escalate_human", "create_ticket"],
        confidence="high",
        slots=pre.slots,
        queue_position=queue,
        summary=summary["text"],
        ticket_id=ticket_id,
    )


def _fallback_search(db: sqlite3.Connection, pre: PreprocessResult) -> AgentReply | None:
    greeting = re.fullmatch(r"(你好|您好|hi|hello|在吗|有人吗|哈喽)[!！。?？\s]*", pre.message, re.I)
    faq_intent = re.search(r"怎么|如何|可以|能不能|多久|怎么办|怎么弄|需要|流程|清洗|保养", pre.message)
    if greeting or not faq_intent or len(pre.message) < 4:
        return None
    faq = get_kb().search_faq(pre.rag_query, limit=2, threshold=0.45)
    if not faq:
        return None
    top = faq[0]
    return AgentReply(
        reply=f"{top['text']}\n来源：{top['source']}",
        intent="chitchat",
        tools=["search_faq_kb"],
        citations=[
            Citation(
                kind="faq",
                doc_id=str(top["faq_id"]),
                title=top.get("title", ""),
                source=top.get("source", ""),
                score=float(top.get("score", 0)),
                snippet=top.get("text", "")[:180],
            )
        ],
        confidence="medium",
        slots=pre.slots,
    )


def answer_message(db: sqlite3.Connection, session: sqlite3.Row, message: str) -> AgentReply:
    pre = preprocess(db, session, message)

    if pre.sensitive_category == "illegal":
        return AgentReply(
            reply="抱歉，这类请求不符合平台服务范围，我无法协助处理。您可以咨询商品、订单或售后相关问题。",
            intent="chitchat",
            confidence="high",
            slots=pre.slots,
        )
    if pre.sensitive_category in {"abuse", "spam"}:
        summary = build_summary(db, session)
        ticket_id = _ensure_ticket(db, session, pre, summary["text"])
        return AgentReply(
            reply="请文明沟通，我会继续为您处理问题。为保障您的权益，已为您转接人工客服。",
            intent="complaint",
            need_human=True,
            tools=["escalate_human", "create_ticket"],
            confidence="high",
            slots=pre.slots,
            queue_position=_queue_position(db, session),
            summary=summary["text"],
            ticket_id=ticket_id,
        )

    fallback_intent, fallback_sentiment = detect_intent(pre.message)
    intent, sentiment = classify_full(
        pre.message,
        fallback_intent,
        fallback_sentiment,
        _history(db, session["session_id"]),
    )
    if pre.sentiment == "urgent":
        sentiment = "urgent"
    if pre.slots.get("ask_human"):
        intent, sentiment = "complaint", "urgent"
    if intent == "complaint" or sentiment == "urgent":
        return _escalate(db, session, pre)

    if intent == "presale":
        reply = answer_presale(db, session, pre)
        if reply.confidence == "low":
            hits = _LOW_CONFIDENCE.get(session["session_id"], 0) + 1
            _LOW_CONFIDENCE[session["session_id"]] = hits
            if hits >= 2:
                summary = build_summary(db, session)
                ticket_id = _ensure_ticket(db, session, pre, summary["text"])
                reply.reply += "\n您连续两次咨询都没有得到确定答案，已为您转接人工客服进一步核实。"
                reply.need_human = True
                reply.tools.append("escalate_human")
                reply.ticket_id = ticket_id
                reply.queue_position = _queue_position(db, session)
        else:
            _LOW_CONFIDENCE.pop(session["session_id"], None)
    elif intent == "aftersale":
        reply = answer_aftersale(db, session, pre)
    elif intent == "ticket":
        reply = answer_ticket(db, session, pre)
    else:
        reply = _fallback_search(db, pre) or AgentReply(
            reply="您好，我可以协助您查询商品信息、订单物流、退换货政策，或登记问题工单。您想先处理哪一项？",
            intent="chitchat",
            tools=[],
            confidence="high",
            slots=pre.slots,
        )

    final_reply, blocked, rewritten = compliance_check(reply.reply)
    if blocked or rewritten:
        reply.reply = final_reply
    reply.compliance_blocked = blocked
    if blocked and not reply.need_human:
        reply.need_human = True
        if "escalate_human" not in reply.tools:
            reply.tools.append("escalate_human")
        summary = build_summary(db, session)
        reply.ticket_id = _ensure_ticket(db, session, pre, summary["text"])
        reply.summary = summary["text"]
    if reply.need_human:
        if "escalate_human" not in reply.tools:
            reply.tools.append("escalate_human")
        if reply.queue_position is None:
            reply.queue_position = _queue_position(db, session)
        if reply.ticket_id is None:
            summary = reply.summary or build_summary(db, session)["text"]
            reply.ticket_id = _ensure_ticket(db, session, pre, summary)
            reply.summary = summary
    if not reply.need_human:
        reply.suggestions = build_suggestions(db, session, pre, reply)
    return reply
