from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime
from typing import Any, Callable

from agents.preprocess import PreprocessResult
from agents.result import AgentReply, Citation
from agents.ticket import create_ticket_record
from rag.retriever import get_kb
from tools.orders import query_logistics, query_order


STATUS = {
    "pending": "待付款",
    "paid": "已付款，待发货",
    "shipped": "已发货",
    "completed": "已完成",
    "refunding": "退款处理中",
    "closed": "已关闭",
}
POLICY_HINT = re.compile(r"退|换|退款|运费|发票|政策|规则|质保|签收|拒收|价保")


def _citation(chunk: dict[str, Any]) -> Citation:
    return Citation(
        kind="policy",
        doc_id=str(chunk["policy_id"]),
        title=chunk.get("title", ""),
        source=chunk.get("source", ""),
        score=float(chunk.get("score", 0)),
        snippet=chunk.get("text", "")[:180],
    )


def _twice(call: Callable[[], Any]) -> Any:
    """工具调用失败重试 1 次（总计 ≤2 次），对应设计文档的失败重试策略。"""
    result = None
    for _ in range(2):
        result = call()
        if result:
            return result
    return result


def _days_since(created_at: str) -> int | None:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return (datetime.now() - datetime.strptime(created_at, fmt)).days
        except (TypeError, ValueError):
            continue
    return None


def _status_advice(order: dict[str, Any], message: str) -> str:
    status = order.get("status")
    days = _days_since(order.get("created_at", ""))
    if status == "pending":
        return "订单还未付款，可直接在订单详情取消；需要保留可先完成支付。"
    if status == "paid":
        return "订单已付款待发货，可在订单详情催发货或申请取消，是否拦截成功以仓库实际状态为准。"
    if status == "shipped":
        return "包裹已发出，可在订单详情查看物流；如需退货，建议签收后按售后流程申请，拒收前请先与快递员确认。"
    if status == "completed":
        if re.search(r"退|换", message) and days is not None:
            if days <= 7:
                return f"订单完成约 {days} 天，仍在签收次日起七天的无理由退货期限内，可在订单详情提交售后申请。"
            return f"订单完成约 {days} 天，已超过七天无理由期限；质量问题仍可按售后规则提交凭证申请。"
        return "订单已完成，可在订单详情申请售后或发票；具体结果以平台审核为准。"
    if status == "refunding":
        return "退款正在处理中，请留意原支付渠道到账；如超过 7 个工作日未到账可转人工核实。"
    if status == "closed":
        return "订单已关闭，如有支付或售后疑问建议转人工核实。"
    return "可在订单详情查看订单状态并提交对应售后申请。"


def _policy_answer(pre: PreprocessResult, limit: int = 2) -> AgentReply | None:
    kb = get_kb()
    query = re.sub(r"SG\d{11}", "", pre.rag_query, flags=re.I).strip() or pre.message
    results = kb.search_policy(query, limit=limit, threshold=0.18)
    if not results:
        return None
    lines = []
    for item in results:
        text = item["text"]
        text = re.sub(rf"^{item['policy_id']}\s*{re.escape(item.get('title', ''))}[：:]\s*", "", text)
        lines.append(f"· {item.get('title', '')}：{text}")
    return AgentReply(
        reply="根据售后政策：\n" + "\n".join(lines) + "\n来源：" + "、".join(item["policy_id"] for item in results),
        intent="aftersale",
        tools=["search_policy_kb"],
        citations=[_citation(item) for item in results],
        confidence="high" if results[0].get("score", 0) >= 0.4 else "medium",
        slots=pre.slots,
    )


def answer_aftersale(db: sqlite3.Connection, session: sqlite3.Row, pre: PreprocessResult) -> AgentReply:
    order_id = pre.slots.get("order_id")
    if not order_id and POLICY_HINT.search(pre.message) and not re.search(r"物流|快递|发货|到货|签收", pre.message):
        policy_reply = _policy_answer(pre)
        if policy_reply:
            policy_reply.reply += "\n如需查询具体订单，请提供订单号（以 SG 开头）。"
            return policy_reply

    recent = None
    if not order_id:
        recent = db.execute(
            "SELECT order_id FROM orders WHERE user_id=? ORDER BY created_at DESC LIMIT 1",
            (session["user_id"],),
        ).fetchone()
        if not recent:
            return AgentReply(
                reply="麻烦提供一下订单号（以 SG 开头），我来查询订单和物流信息；如果还没下单，我也可以帮您介绍商品。",
                intent="aftersale",
                tools=["query_order"],
                confidence="medium",
                slots=pre.slots,
            )
        order_id = recent["order_id"]

    order = _twice(lambda: query_order(db, order_id, session["user_id"]))
    if not order:
        return AgentReply(
            reply="没有查到与当前账号匹配的订单。请核对订单号；出于隐私保护，我只能查询当前会话账号下的订单。",
            intent="aftersale",
            tools=["query_order"],
            confidence="medium",
            slots={**pre.slots, "order_id": order_id},
        )

    tools = ["query_order"]
    prefix = ""
    if recent and not pre.slots.get("order_id"):
        prefix = f"我先按您最近的订单 {order_id} 查询，如不是这笔请提供正确订单号。\n"
    lines = [
        f"{prefix}订单 {order_id}（{order['title']}）当前状态：{STATUS.get(order['status'], order['status'])}，"
        f"金额 ¥{order['amount']:.2f}，下单时间 {order['created_at']}。"
    ]

    logistics = None
    needs_logistics = order.get("status") in {"shipped", "refunding"} or bool(
        re.search(r"物流|快递|到货|签收|发货|派送", pre.message)
    )
    if needs_logistics:
        logistics = _twice(lambda: query_logistics(db, order_id))
        tools.append("query_logistics")
        if logistics:
            lines.append(
                f"物流：{logistics['carrier']} {logistics['status']}，{logistics['latest_event']}；"
                f"预计 {logistics['eta']} 送达。"
            )
        else:
            lines.append("物流信息暂未更新，可能是承运商尚未回传，可稍后再查。")

    citations: list[Citation] = []
    if POLICY_HINT.search(pre.message) or pre.slots.get("issue_type") in {"refund", "exchange", "invoice"}:
        policy_reply = _policy_answer(pre)
        if policy_reply:
            lines.append("办理指引：\n" + policy_reply.reply.split("根据售后政策：\n", 1)[-1])
            citations = policy_reply.citations
            tools.append("search_policy_kb")
        else:
            lines.append("办理指引：可在订单详情提交售后申请，审核结果和金额以平台页面为准。")
    lines.append("进度建议：" + _status_advice(order, pre.message))

    dispute_threshold = float(os.getenv("REFUND_DISPUTE_THRESHOLD", "1000"))
    amount_dispute = (
        float(order.get("amount") or 0) >= dispute_threshold
        and pre.slots.get("issue_type") in {"refund", "exchange"}
    )
    need_human = bool(amount_dispute)
    ticket_id = None
    if amount_dispute:
        ticket_id = create_ticket_record(
            db,
            session,
            "退款退货",
            2,
            f"订单 {order_id} 售后金额 ¥{order['amount']:.2f} 超过自动处理阈值，需人工核实。用户诉求：{pre.message}",
        )
        lines.append(f"该订单涉及金额较大，已为您登记工单 TK-{ticket_id:04d} 并转人工进一步核实，请留意后续联系。")
        tools.extend(["create_ticket", "escalate_human"])

    confidence = "high" if order else "medium"
    return AgentReply(
        reply="\n".join(lines),
        intent="aftersale",
        need_human=need_human,
        tools=tools,
        citations=citations,
        confidence=confidence,
        slots={**pre.slots, "order_id": order_id},
        ticket_id=ticket_id,
    )
