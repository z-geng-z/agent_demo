from __future__ import annotations

import re
import sqlite3

from agents.preprocess import PreprocessResult
from agents.result import AgentReply
from guard.privacy import mask
from services import ticket_service


CATEGORY_RULES = [
    ("投诉", 1, r"投诉|态度|欺骗|辱骂|曝光"),
    ("退款退货", 2, r"退款|退货|换货|退换"),
    ("物流", 2, r"物流|快递|发货|签收|丢件|未收到|没收到"),
    ("质量", 2, r"质量|破损|瑕疵|坏|少发|错发|漏发"),
    ("发票", 3, r"发票|开票"),
    ("其他", 3, r"."),
]


def category_for(message: str) -> tuple[str, int]:
    for category, priority, pattern in CATEGORY_RULES:
        if re.search(pattern, message or ""):
            return category, priority
    return "其他", 3


def create_ticket_record(
    db: sqlite3.Connection,
    session: sqlite3.Row,
    category: str,
    priority: int,
    summary: str,
) -> int:
    ticket = ticket_service.create_ticket(
        db,
        user_id=int(session["user_id"]),
        session_id=session["session_id"],
        category=category,
        priority=priority,
        summary=mask(summary)[:500],
        source="agent_create",
    )
    return int(ticket["ticket_id"])


def answer_ticket(db: sqlite3.Connection, session: sqlite3.Row, pre: PreprocessResult) -> AgentReply:
    message = pre.message
    wants_create = re.search(r"建|创建|登记|提交|反馈|投诉", message) and re.search(
        r"工单|问题|反馈|投诉|坏了|破损|瑕疵", message
    )
    if wants_create and not pre.slots.get("ticket_id"):
        category, priority = category_for(message)
        ticket_id = create_ticket_record(db, session, category, priority, message)
        eta = "2 小时" if priority <= 2 else "24 小时"
        return AgentReply(
            reply=(
                f"已为您创建工单 TK-{ticket_id:04d}，分类：{category}，优先级 P{priority}，预计 {eta} 内响应。"
                f"处理进度可随时用工单号查询。"
            ),
            intent="ticket",
            tools=["create_ticket"],
            slots={**pre.slots, "ticket_id": ticket_id},
            ticket_id=ticket_id,
        )

    ticket_id = pre.slots.get("ticket_id")
    if ticket_id:
        row = db.execute(
            "SELECT * FROM tickets WHERE ticket_id=? AND user_id=?", (ticket_id, session["user_id"])
        ).fetchone()
        if row:
            return AgentReply(
                reply=(
                    f"工单 TK-{row['ticket_id']:04d} 当前状态：{row['status']}，分类：{row['category']}，"
                    f"优先级 P{row['priority']}。登记时间：{row['created_at']}。如需补充情况，可以直接告诉我。"
                ),
                intent="ticket",
                tools=["query_ticket"],
                slots={**pre.slots, "ticket_id": row["ticket_id"]},
                ticket_id=row["ticket_id"],
            )
        return AgentReply(
            reply="没有查到与当前账号匹配的工单，请核对工单号。出于隐私保护，我只能查询当前会话账号下的工单。",
            intent="ticket",
            tools=["query_ticket"],
            slots=pre.slots,
        )

    rows = db.execute(
        "SELECT * FROM tickets WHERE user_id=? ORDER BY CASE status WHEN '待处理' THEN 0 WHEN '处理中' THEN 1 ELSE 2 END, ticket_id DESC LIMIT 3",
        (session["user_id"],),
    ).fetchall()
    if rows:
        lines = [
            f"TK-{row['ticket_id']:04d} · {row['category']} · {row['status']} · {row['created_at']}"
            for row in rows
        ]
        return AgentReply(
            reply=(
                f"您的账号下有 {len(rows)} 张工单：\n" + "\n".join(lines) +
                "\n如需查看详情请提供工单号（如 TK-1001）；如果是新问题，也可以告诉我具体情况，我为您登记。"
            ),
            intent="ticket",
            tools=["query_ticket"],
            slots={**pre.slots, "ticket_id": rows[0]["ticket_id"]},
            ticket_id=rows[0]["ticket_id"],
        )
    return AgentReply(
        reply="可以帮您查询工单进度，请提供工单号（如 TK-1001）。您当前没有未解决的工单，如果是新问题，也可以告诉我具体情况，我为您登记。",
        intent="ticket",
        tools=["query_ticket"],
        slots=pre.slots,
    )
