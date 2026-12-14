from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")

from agents import answer_message  # noqa: E402
from agents.result import AgentReply  # noqa: E402
from agents.summary import build_summary  # noqa: E402
from guard.privacy import mask  # noqa: E402
from rag.indexer import load_json  # noqa: E402
from rag.retriever import get_kb, reload_kb  # noqa: E402
from services import copilot as copilot_service  # noqa: E402
from services import suggestions as suggestion_service  # noqa: E402
from services import ticket_service  # noqa: E402


configured_db_path = Path(os.getenv("DB_PATH", "demo.sqlite3"))
DB_PATH = configured_db_path if configured_db_path.is_absolute() else ROOT / configured_db_path
QUICK_REPLIES = [
    {"label": "欢迎语", "text": "您好，我是拾光商城客服，很高兴为您服务。请问有什么可以帮您？"},
    {"label": "查询订单", "text": "麻烦提供一下订单号（以 SG 开头），我帮您查询订单和物流进度。"},
    {"label": "退货指引", "text": "您可以在订单详情提交退货退款申请，选择退货原因后按提示寄回；审核通过后按原支付渠道退款。"},
    {"label": "物流延迟", "text": "物流中转可能需要 24 至 48 小时更新，我帮您向承运商核实，请稍等。"},
    {"label": "转人工安抚", "text": "非常抱歉给您带来不便，我已经为您优先转接人工客服，请稍等。"},
    {"label": "结束语", "text": "感谢您的理解与支持，如还有其他问题随时联系我们，祝您生活愉快。"},
]
app = FastAPI(title="拾光商城客服 Agent", version="0.2.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def disable_static_cache(request, call_next):
    """开发期避免浏览器缓存旧版 app.js / styles.css。"""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def sync_catalog(db: sqlite3.Connection) -> None:
    """把知识库中的商品资料同步到商品表，保证演示库与知识库同源。"""
    products = load_json("products.json")
    db.executemany(
        """
        INSERT INTO products(sku_id,title,category,price,stock,detail)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(sku_id) DO UPDATE SET
          title=excluded.title, category=excluded.category, price=excluded.price,
          stock=excluded.stock, detail=excluded.detail
        """,
        [
            (
                item["sku_id"],
                item["title"],
                item.get("category", ""),
                item.get("price", 0),
                item.get("stock", 0),
                item.get("detail", ""),
            )
            for item in products
        ],
    )


def migrate(db: sqlite3.Connection) -> None:
    message_columns = {row["name"] for row in db.execute("PRAGMA table_info(messages)")}
    if "meta" not in message_columns:
        db.execute("ALTER TABLE messages ADD COLUMN meta TEXT")
    if "source" not in message_columns:
        db.execute("ALTER TABLE messages ADD COLUMN source TEXT DEFAULT 'manual'")
    log_columns = {row["name"] for row in db.execute("PRAGMA table_info(chat_logs)")}
    if "source" not in log_columns:
        db.execute("ALTER TABLE chat_logs ADD COLUMN source TEXT DEFAULT 'manual'")
    if "suggestions" not in log_columns:
        db.execute("ALTER TABLE chat_logs ADD COLUMN suggestions TEXT")


def initialize() -> None:
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS customers(user_id INTEGER PRIMARY KEY, name TEXT, level TEXT, phone TEXT);
        CREATE TABLE IF NOT EXISTS products(sku_id INTEGER PRIMARY KEY, title TEXT, category TEXT, price REAL, stock INTEGER, detail TEXT);
        CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, sku_id INTEGER NOT NULL, amount REAL, qty INTEGER, status TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS logistics(order_id TEXT PRIMARY KEY, carrier TEXT, track_no TEXT, status TEXT, latest_event TEXT, eta TEXT);
        CREATE TABLE IF NOT EXISTS tickets(ticket_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, session_id TEXT, category TEXT, priority INTEGER, summary TEXT, status TEXT DEFAULT '待处理', created_at TEXT);
        CREATE TABLE IF NOT EXISTS sessions(session_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT, channel TEXT, status TEXT DEFAULT '在线', preview TEXT DEFAULT '', updated_at TEXT);
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, intent TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS chat_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, intent TEXT, tools_used TEXT, latency_ms INTEGER, created_at TEXT);
        """)
        migrate(db)
        fresh = not db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if fresh:
            seed(db)
        ticket_service.ensure_schema(db)
        if fresh:
            seed_ticket_pool(db)
        sync_catalog(db)


def seed_ticket_pool(db: sqlite3.Connection) -> None:
    """为新演示库补充覆盖各状态、优先级与 SLA 的工单样本。"""
    samples = [
        (1002, "S-1002", "物流", 2, "订单 SG20261119028 派送超时，客户要求今天送达", "周敏", "物流组", "SG20261119028", ["物流", "超时"]),
        (1003, "S-1003", "退款退货", 2, "客户申请退货退款，已上传商品照片，待审核", "陈嘉", "售后组", "SG20261117009", ["退货", "退款"]),
        (1001, "S-1001", "质量", 3, "羽绒服袖口走线问题，客户等待补发方案", "林晓", "品控组", "SG20261120001", ["质量", "补发"]),
        (1004, "S-1004", "发票", 4, "企业客户申请增值税专用发票", "王磊", "财务组", None, ["发票", "企业"]),
        (1003, "S-1003", "其他", 3, "客户咨询会员积分兑换规则", "未分配", "综合客服组", None, ["咨询"]),
    ]
    for user_id, session_id, category, priority, summary, assignee, team, order_id, tags in samples:
        ticket = ticket_service.create_ticket(
            db,
            user_id=user_id,
            session_id=session_id,
            category=category,
            priority=priority,
            summary=summary,
            title=summary[:32],
            assignee=assignee,
            team=team,
            source="agent_create" if session_id else "manual",
            tags=tags,
            order_id=order_id,
        )
        ticket_id = int(ticket["ticket_id"])
        if category == "物流":
            ticket_service.update_ticket(db, ticket_id, {"status": "处理中"}, "周敏")
        elif category == "退款退货":
            ticket_service.update_ticket(db, ticket_id, {"status": "处理中"}, "陈嘉")
        elif category == "质量":
            ticket_service.update_ticket(db, ticket_id, {"status": "处理中"}, "林晓")
            ticket_service.update_ticket(db, ticket_id, {"status": "待客户回复"}, "林晓")
            db.execute("UPDATE tickets SET sla_due_at=? WHERE ticket_id=?", ("2026-11-23 09:00", ticket_id))
        elif category == "发票":
            ticket_service.update_ticket(db, ticket_id, {"status": "处理中"}, "王磊")
            ticket_service.update_ticket(db, ticket_id, {"status": "已解决"}, "王磊")
            ticket_service.update_ticket(db, ticket_id, {"resolution": "专票已开具并寄出"}, "王磊")
        else:
            ticket_service.update_ticket(db, ticket_id, {"status": "处理中"}, "林晓")
            ticket_service.update_ticket(db, ticket_id, {"status": "已解决"}, "林晓")
            ticket_service.update_ticket(db, ticket_id, {"status": "已关闭"}, "林晓")


def seed(db: sqlite3.Connection) -> None:
    now = datetime.now().strftime("%m-%d %H:%M")
    customers = [(1001, "林女士", "银卡", "138****2048"), (1002, "周先生", "金卡", "186****7319"), (1003, "陈女士", "普通", "159****4482"), (1004, "王先生", "银卡", "137****1906")]
    db.executemany("INSERT INTO customers VALUES(?,?,?,?)", customers)
    orders = [
        ("SG20261120001", 1001, 21001, 699, 1, "shipped", "2026-11-19 10:25"),
        ("SG20261118016", 1001, 21002, 129, 1, "paid", "2026-11-18 16:42"),
        ("SG20261119028", 1002, 21003, 459, 1, "shipped", "2026-11-19 13:10"),
        ("SG20261117009", 1003, 21005, 329, 1, "completed", "2026-11-17 09:30"),
        ("SG20261120032", 1004, 21004, 89, 2, "pending", "2026-11-20 08:52"),
    ]
    db.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?,?)", orders)
    db.executemany("INSERT INTO logistics VALUES(?,?,?,?,?,?)", [
        ("SG20261120001", "顺丰速运", "SF1428093301", "运输中", "已到达杭州转运中心", "11月21日"),
        ("SG20261119028", "中通快递", "ZT8257110042", "派送中", "快件正在派送，请留意电话", "今天 18:00 前"),
    ])
    sessions = [
        ("S-1001", 1001, "林女士", "天猫旗舰店", "在线", "这件衣服有点薄吗？", now),
        ("S-1002", 1002, "周先生", "微信小程序", "待接入", "快递今天能到吗", now),
        ("S-1003", 1003, "陈女士", "天猫旗舰店", "待接入", "我想问下退货怎么操作", now),
        ("S-1004", 1004, "王先生", "京东旗舰店", "处理中", "我要投诉，等了两天还没发货", now),
    ]
    db.executemany("INSERT INTO sessions VALUES(?,?,?,?,?,?,?)", sessions)
    db.executemany("INSERT INTO messages(session_id,role,content,intent,created_at) VALUES(?,?,?,?,?)", [
        ("S-1001", "assistant", "您好，欢迎来到拾光商城。有什么可以帮您？", "chitchat", now),
        ("S-1001", "user", "这件衣服有点薄吗？", "presale", now),
        ("S-1002", "user", "快递今天能到吗", "aftersale", now),
        ("S-1003", "user", "我想问下退货怎么操作", "aftersale", now),
        ("S-1004", "user", "我要投诉，等了两天还没发货", "complaint", now),
    ])
    db.execute(
        "INSERT INTO tickets(user_id,session_id,category,priority,summary,status,created_at) VALUES(?,?,?,?,?,?,?)",
        (1004, "S-1004", "投诉", 1, "用户反馈订单延迟发货并提出投诉，需人工核实订单与物流进度。", "处理中", now),
    )



def _message_row(reply: AgentReply, tools: list[str], meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "reply": reply.reply,
        "intent": reply.intent,
        "need_human": reply.need_human,
        "tools": tools,
        "citations": reply.citations_dict(),
        "confidence": reply.confidence,
        "slots": reply.slots,
        "queue_position": reply.queue_position,
        "summary": reply.summary,
        "ticket_id": reply.ticket_id,
        "compliance_blocked": reply.compliance_blocked,
        "suggestions": reply.suggestions,
        "meta": meta,
    }


class ChatInput(BaseModel):
    session_id: str = Field(min_length=3, max_length=64)
    message: str = Field(min_length=1, max_length=1000)
    mode: str = Field(default="agent", pattern="^(agent|human)$")
    source: str = Field(default="manual", pattern="^(manual|suggestion_click|first_screen)$")


class TicketCreate(BaseModel):
    user_id: int
    session_id: str | None = Field(default=None, max_length=64)
    category: str = Field(default="其他", max_length=32)
    priority: int = Field(default=3, ge=1, le=4)
    summary: str = Field(min_length=2, max_length=1000)
    title: str | None = Field(default=None, max_length=100)
    assignee: str = Field(default="未分配", max_length=32)
    team: str | None = Field(default=None, max_length=32)
    tags: list[str] = Field(default_factory=list, max_length=10)
    order_id: str | None = Field(default=None, max_length=32)


class TicketPatch(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    summary: str | None = Field(default=None, max_length=1000)
    category: str | None = Field(default=None, max_length=32)
    priority: int | None = Field(default=None, ge=1, le=4)
    status: str | None = Field(default=None, max_length=16)
    assignee: str | None = Field(default=None, max_length=32)
    team: str | None = Field(default=None, max_length=32)
    tags: list[str] | None = Field(default=None, max_length=10)
    order_id: str | None = Field(default=None, max_length=32)
    resolution: str | None = Field(default=None, max_length=2000)


class TicketComment(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    internal: bool = False


class TicketAssign(BaseModel):
    assignee: str = Field(min_length=1, max_length=32)
    team: str | None = Field(default=None, max_length=32)


class TicketAction(BaseModel):
    reason: str = Field(default="", max_length=500)


class CustomerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    level: str | None = Field(default=None, max_length=16)
    phone: str | None = Field(default=None, max_length=32)


class NoteInput(BaseModel):
    content: str = Field(min_length=1, max_length=1000)


class CopilotAction(BaseModel):
    key: str = Field(pattern="^(order|logistics|policy|ticket|escalate|resolve)$")


@app.on_event("startup")
def startup() -> None:
    initialize()


@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/overview")
def overview() -> dict[str, Any]:
    with connect() as db:
        sessions = [dict(r) for r in db.execute("SELECT s.*,c.level,c.phone FROM sessions s JOIN customers c ON c.user_id=s.user_id ORDER BY CASE s.status WHEN '处理中' THEN 0 WHEN '待接入' THEN 1 ELSE 2 END, s.updated_at DESC")]
        tickets = [dict(r) for r in db.execute("SELECT t.*,s.name FROM tickets t LEFT JOIN sessions s ON s.session_id=t.session_id ORDER BY CASE t.priority WHEN 1 THEN 0 ELSE 1 END,t.ticket_id DESC")]
        stats = {
            "waiting": sum(s["status"] == "待接入" for s in sessions),
            "active": sum(s["status"] == "在线" for s in sessions),
            "tickets": sum(t["status"] != "已解决" for t in tickets),
            "resolved": db.execute("SELECT COUNT(*) FROM tickets WHERE status='已解决'").fetchone()[0],
        }
        return {"sessions": sessions, "tickets": tickets, "stats": stats, "knowledge": get_kb().stats}


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str) -> dict[str, Any]:
    with connect() as db:
        session = db.execute("SELECT s.*,c.level,c.phone,c.user_id FROM sessions s JOIN customers c ON c.user_id=s.user_id WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        orders = [dict(r) for r in db.execute("SELECT o.*,p.title FROM orders o JOIN products p ON p.sku_id=o.sku_id WHERE o.user_id=? ORDER BY o.created_at DESC", (session["user_id"],))]
        messages = []
        for row in db.execute("SELECT role,content,intent,created_at,meta,source FROM messages WHERE session_id=? ORDER BY id", (session_id,)):
            item = dict(row)
            try:
                item["meta"] = json.loads(item["meta"]) if item.get("meta") else None
            except (TypeError, json.JSONDecodeError):
                item["meta"] = None
            messages.append(item)
        tickets = [dict(r) for r in db.execute("SELECT * FROM tickets WHERE session_id=? ORDER BY ticket_id DESC", (session_id,))]
        return {
            "session": {k: session[k] for k in ("session_id", "user_id", "name", "channel", "status", "level", "phone")},
            "orders": orders,
            "messages": messages,
            "tickets": tickets,
        }


@app.get("/api/sessions/{session_id}/copilot")
def session_copilot(session_id: str) -> dict[str, Any]:
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        return copilot_service.build_copilot(db, session)


@app.post("/api/sessions/{session_id}/copilot/action")
def session_copilot_action(session_id: str, payload: CopilotAction) -> dict[str, Any]:
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        return copilot_service.run_action(db, session, payload.key)


@app.get("/api/sessions/{session_id}/summary")
def session_summary(session_id: str) -> dict[str, Any]:
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        return build_summary(db, session)


def _persist_agent_turn(db: sqlite3.Connection, payload: ChatInput, session: sqlite3.Row, reply: AgentReply) -> dict[str, Any]:
    now = datetime.now().strftime("%m-%d %H:%M")
    meta = {
        "citations": reply.citations_dict(),
        "confidence": reply.confidence,
        "tools": reply.tools,
        "queue_position": reply.queue_position,
        "summary": reply.summary,
        "compliance_blocked": reply.compliance_blocked,
        "suggestions": reply.suggestions,
        "need_human": reply.need_human,
    }
    db.execute(
        "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
        (payload.session_id, "user", mask(payload.message), reply.intent, now, payload.source),
    )
    db.execute(
        "INSERT INTO messages(session_id,role,content,intent,created_at,meta,source) VALUES(?,?,?,?,?,?,?)",
        (payload.session_id, "assistant", reply.reply, reply.intent, now, json.dumps(meta, ensure_ascii=False), payload.source),
    )
    db.execute(
        "INSERT INTO chat_logs(session_id,role,content,intent,tools_used,latency_ms,created_at,source,suggestions) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            payload.session_id,
            "assistant",
            mask(reply.reply),
            reply.intent,
            json.dumps(reply.tools, ensure_ascii=False),
            meta.get("latency_ms"),
            now,
            payload.source,
            json.dumps(reply.suggestions, ensure_ascii=False),
        ),
    )
    status = "待接入" if reply.need_human else session["status"]
    db.execute(
        "UPDATE sessions SET status=?,preview=?,updated_at=? WHERE session_id=?",
        (status, mask(payload.message)[:120], now, payload.session_id),
    )
    return _message_row(reply, reply.tools, meta)


@app.post("/api/chat")
def chat(payload: ChatInput) -> dict[str, Any]:
    started = time.perf_counter()
    message = payload.message.strip()
    if not message:
        raise HTTPException(422, "消息不能为空")
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (payload.session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        if payload.mode == "agent" and session["status"] == "处理中":
            raise HTTPException(409, "该会话已由人工客服接管")
        if payload.mode == "human" and session["status"] != "处理中":
            raise HTTPException(409, "请先接管会话再发送人工回复")
        if payload.mode == "agent":
            reply = answer_message(db, session, message)
            latency = int((time.perf_counter() - started) * 1000)
            result = _persist_agent_turn(db, payload, session, reply)
            # 记录延迟（chat_logs 已写入，补一次延迟统计字段）
            db.execute("UPDATE chat_logs SET latency_ms=? WHERE id=last_insert_rowid()", (latency,))
            result["latency_ms"] = latency
            return result

        now = datetime.now().strftime("%m-%d %H:%M")
        db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
            (payload.session_id, "human", mask(message), "human", now, payload.source),
        )
        db.execute("UPDATE sessions SET preview=?,updated_at=? WHERE session_id=?", (mask(message)[:120], now, payload.session_id))
        return {
            "reply": message,
            "intent": "human",
            "need_human": False,
            "tools": [],
            "citations": [],
            "confidence": "high",
            "slots": {},
            "queue_position": None,
            "summary": None,
            "ticket_id": None,
            "compliance_blocked": False,
            "suggestions": [],
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }


@app.post("/api/chat/stream")
def chat_stream(payload: ChatInput) -> StreamingResponse:
    result = chat(payload)

    async def events():
        meta = {key: result[key] for key in ("intent", "need_human", "tools", "ticket_id", "citations", "confidence", "queue_position", "suggestions")}
        yield f"event: meta\ndata: {json.dumps(meta, ensure_ascii=False)}\n\n"
        for chunk in result["reply"].splitlines(keepends=True):
            yield f"event: token\ndata: {json.dumps({'text': chunk}, ensure_ascii=False)}\n\n"
            await asyncio.sleep(0)
        yield f"event: suggestions\ndata: {json.dumps({'items': result.get('suggestions', [])}, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/sessions/{session_id}/takeover")
def takeover(session_id: str) -> dict[str, str]:
    with connect() as db:
        updated = db.execute("UPDATE sessions SET status='处理中' WHERE session_id=?", (session_id,)).rowcount
        if not updated:
            raise HTTPException(404, "会话不存在")
    return {"status": "处理中"}


@app.post("/api/sessions/{session_id}/resolve")
def resolve_session(session_id: str) -> dict[str, Any]:
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        db.execute("UPDATE sessions SET status='在线' WHERE session_id=?", (session_id,))
        ticket_ids = [
            row["ticket_id"]
            for row in db.execute(
                "SELECT ticket_id FROM tickets WHERE session_id=? AND status IN ('待处理','处理中','待客户回复')",
                (session_id,),
            )
        ]
        for ticket_id in ticket_ids:
            try:
                ticket_service.update_ticket(db, ticket_id, {"status": "已解决", "resolution": "会话结束接待时同步解决"}, "林晓")
            except ValueError:
                pass
    return {"status": "在线", "resolved_tickets": ticket_ids}


@app.post("/api/sessions/{session_id}/escalate")
def escalate_session(session_id: str) -> dict[str, Any]:
    """坐席主动将会话转回人工队列，并同步结构化摘要与工单。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        summary = build_summary(db, session)
        category = "投诉" if summary["category"].startswith("投诉") else "其他"
        priority = 1 if category == "投诉" else 3
        existing = db.execute(
            "SELECT ticket_id FROM tickets WHERE session_id=? AND status IN ('待处理','处理中','待客户回复') ORDER BY ticket_id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if existing:
            ticket_id = int(existing["ticket_id"])
            ticket = ticket_service.update_ticket(
                db,
                ticket_id,
                {
                    "category": category,
                    "priority": priority,
                    "summary": summary["text"][:500],
                    "assignee": "未分配",
                    "team": ticket_service.team_for(category),
                },
                "林晓",
            )
            ticket_service.add_event(db, ticket_id, "escalated", "林晓", "会话转回人工队列")
        else:
            ticket = ticket_service.create_ticket(
                db,
                user_id=int(session["user_id"]),
                session_id=session_id,
                category=category,
                priority=priority,
                summary=summary["text"][:500],
                title=f"{category} · 会话转人工",
                source="escalate",
                tags=["转人工"],
            )
            ticket_id = int(ticket["ticket_id"])
        db.execute("UPDATE sessions SET status='待接入', updated_at=? WHERE session_id=?", (now, session_id))
        queue = db.execute("SELECT COUNT(*) FROM sessions WHERE status='待接入'").fetchone()[0]
        return {"status": "待接入", "ticket_id": ticket_id, "queue_position": int(queue), "summary": summary, "ticket": ticket}


@app.post("/api/sessions/{session_id}/notes")
def add_note(session_id: str, payload: NoteInput) -> dict[str, Any]:
    """添加仅坐席可见的内部备注，不发送给客户，也不触发 Agent。"""
    now = datetime.now().strftime("%m-%d %H:%M")
    with connect() as db:
        session = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "会话不存在")
        content = mask(payload.content.strip())
        db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at) VALUES(?,?,?,?,?)",
            (session_id, "note", content, "note", now),
        )
        db.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now, session_id))
        return {"role": "note", "content": content, "created_at": now}


@app.patch("/api/customers/{user_id}")
def update_customer(user_id: int, payload: CustomerUpdate) -> dict[str, Any]:
    with connect() as db:
        customer = db.execute("SELECT * FROM customers WHERE user_id=?", (user_id,)).fetchone()
        if not customer:
            raise HTTPException(404, "客户不存在")
        values = {
            "name": payload.name if payload.name is not None else customer["name"],
            "level": payload.level if payload.level is not None else customer["level"],
            "phone": payload.phone if payload.phone is not None else customer["phone"],
        }
        db.execute(
            "UPDATE customers SET name=?, level=?, phone=? WHERE user_id=?",
            (values["name"], values["level"], values["phone"], user_id),
        )
        db.execute("UPDATE sessions SET name=? WHERE user_id=?", (values["name"], user_id))
        return {"user_id": user_id, **values}


@app.get("/api/tickets/meta")
def ticket_meta() -> dict[str, Any]:
    return ticket_service.meta()


@app.get("/api/tickets/stats")
def ticket_stats() -> dict[str, Any]:
    with connect() as db:
        return ticket_service.stats(db)


@app.get("/api/tickets")
def list_tickets(
    status: str | None = Query(default=None, max_length=16),
    category: str | None = Query(default=None, max_length=32),
    priority: int | None = Query(default=None, ge=1, le=4),
    assignee: str | None = Query(default=None, max_length=32),
    q: str | None = Query(default=None, max_length=100),
    overdue: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=5, le=100),
) -> dict[str, Any]:
    with connect() as db:
        result = ticket_service.list_tickets(
            db,
            status=status,
            category=category,
            priority=priority,
            assignee=assignee,
            q=q,
            overdue=overdue,
            page=page,
            page_size=page_size,
        )
        return {**result, "tickets": result["items"], "count": result["total"]}


@app.post("/api/tickets")
def create_ticket(payload: TicketCreate) -> dict[str, Any]:
    with connect() as db:
        customer = db.execute("SELECT * FROM customers WHERE user_id=?", (payload.user_id,)).fetchone()
        if not customer:
            raise HTTPException(404, "客户不存在")
        if payload.session_id:
            session = db.execute("SELECT * FROM sessions WHERE session_id=?", (payload.session_id,)).fetchone()
            if not session:
                raise HTTPException(404, "会话不存在")
            if int(session["user_id"]) != payload.user_id:
                raise HTTPException(409, "工单客户与会话账号不一致")
        try:
            ticket = ticket_service.create_ticket(
                db,
                user_id=payload.user_id,
                session_id=payload.session_id,
                category=payload.category,
                priority=payload.priority,
                summary=mask(payload.summary),
                title=mask(payload.title) if payload.title else None,
                assignee=payload.assignee,
                team=payload.team,
                source="manual",
                tags=payload.tags,
                order_id=payload.order_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return ticket


@app.get("/api/tickets/{ticket_id}")
def ticket_detail(ticket_id: int) -> dict[str, Any]:
    with connect() as db:
        ticket = ticket_service.get_ticket(db, ticket_id)
        if not ticket:
            raise HTTPException(404, "工单不存在")
        orders = [
            dict(row)
            for row in db.execute(
                "SELECT o.*,p.title FROM orders o JOIN products p ON p.sku_id=o.sku_id WHERE o.user_id=? ORDER BY o.created_at DESC LIMIT 10",
                (ticket["user_id"],),
            )
        ]
        messages = [
            dict(row)
            for row in db.execute(
                "SELECT role,content,intent,created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 30",
                (ticket.get("session_id") or "",),
            )
        ]
        messages.reverse()
        return {
            "ticket": ticket,
            "events": ticket_service.get_events(db, ticket_id),
            "orders": orders,
            "messages": messages,
        }


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: int, payload: TicketPatch) -> dict[str, Any]:
    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(400, "没有需要更新的字段")
    with connect() as db:
        try:
            return ticket_service.update_ticket(db, ticket_id, fields, "林晓")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.post("/api/tickets/{ticket_id}/comments")
def add_ticket_comment(ticket_id: int, payload: TicketComment) -> dict[str, Any]:
    with connect() as db:
        try:
            ticket = ticket_service.add_comment(db, ticket_id, payload.content, payload.internal, "林晓")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ticket": ticket, "events": ticket_service.get_events(db, ticket_id)}


@app.post("/api/tickets/{ticket_id}/assign")
def assign_ticket(ticket_id: int, payload: TicketAssign) -> dict[str, Any]:
    with connect() as db:
        try:
            return ticket_service.assign_ticket(db, ticket_id, payload.assignee, payload.team, "林晓")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.post("/api/tickets/{ticket_id}/reopen")
def reopen_ticket(ticket_id: int, payload: TicketAction) -> dict[str, Any]:
    with connect() as db:
        try:
            return ticket_service.reopen_ticket(db, ticket_id, payload.reason or "用户问题未解决", "林晓")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.post("/api/tickets/{ticket_id}/close")
def close_ticket(ticket_id: int, payload: TicketAction) -> dict[str, Any]:
    with connect() as db:
        try:
            return ticket_service.close_ticket(db, ticket_id, payload.reason or "工单关闭", "林晓")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.get("/api/suggestions/first-screen")
def suggestions_first_screen() -> dict[str, Any]:
    return {"items": suggestion_service.first_screen_items()}


@app.get("/api/suggestions/stats")
def suggestions_stats() -> dict[str, Any]:
    with connect() as db:
        return suggestion_service.stats(db)


@app.get("/api/settings")
def settings() -> dict[str, Any]:
    with connect() as db:
        suggestion_stats = suggestion_service.stats(db)
    return {
        "suggestions": suggestion_stats,
        "llm": {
            "configured": bool(os.getenv("LLM_API_KEY", "").strip()),
            "model": os.getenv("LLM_MODEL", "deepseek-chat"),
            "base_url": os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1"),
        },
        "db_path": str(DB_PATH),
        "knowledge": get_kb().stats,
        "quick_replies": QUICK_REPLIES,
    }


@app.get("/api/knowledge/overview")
def knowledge_overview() -> dict[str, Any]:
    kb = get_kb()
    products = kb.documents("product")
    policies = kb.documents("policy")
    faqs = kb.documents("faq")
    categories: dict[str, int] = {}
    for item in products:
        categories[item.get("category", "其他")] = categories.get(item.get("category", "其他"), 0) + 1
    return {
        "stats": kb.stats,
        "categories": categories,
        "samples": {
            "product": [{"id": p["sku_id"], "title": p["title"], "category": p.get("category")} for p in products[:6]],
            "policy": [{"id": p["policy_id"], "title": p["title"], "category": p.get("category")} for p in policies[:6]],
            "faq": [{"id": f["faq_id"], "title": f["question"], "category": f.get("category")} for f in faqs[:6]],
        },
    }


@app.get("/api/knowledge/search")
def knowledge_search(
    q: str = Query(min_length=1, max_length=200),
    kb: str = Query(default="all", pattern="^(all|product|policy|faq)$"),
    limit: int = Query(default=8, ge=1, le=20),
) -> dict[str, Any]:
    results = get_kb().search(q, kb=None if kb == "all" else kb, limit=limit, threshold=0.12)
    return {
        "query": q,
        "kb": kb,
        "count": len(results),
        "results": [
            {
                "chunk_id": item["chunk_id"],
                "kb": item["kb"],
                "doc_id": str(item["doc_id"]),
                "title": item.get("title"),
                "source": item.get("source"),
                "score": item.get("score"),
                "chunk_type": item.get("chunk_type"),
                "text": item.get("text"),
            }
            for item in results
        ],
    }


@app.get("/api/knowledge/documents")
def knowledge_documents(kb: str = Query(default="product", pattern="^(product|policy|faq)$"), limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    items = get_kb().documents(kb, limit)
    if kb == "product":
        docs = [{"id": item["sku_id"], "title": item["title"], "category": item.get("category"), "subtitle": f"¥{item['price']} · 库存 {item['stock']}"} for item in items]
    elif kb == "policy":
        docs = [{"id": item["policy_id"], "title": item["title"], "category": item.get("category"), "subtitle": f"生效 {item.get('effective_at')}"} for item in items]
    else:
        docs = [{"id": item["faq_id"], "title": item["question"], "category": item.get("category"), "subtitle": item.get("keywords", [""])[0] if item.get("keywords") else ""} for item in items]
    return {"kb": kb, "count": len(docs), "documents": docs}


@app.get("/api/knowledge/documents/{doc_id}")
def knowledge_document(doc_id: str) -> dict[str, Any]:
    document = get_kb().document(doc_id)
    if not document:
        raise HTTPException(404, "知识条目不存在")
    return document


@app.post("/api/knowledge/reload")
def knowledge_reload() -> dict[str, Any]:
    kb = reload_kb()
    return {"status": "reloaded", "stats": kb.stats}
