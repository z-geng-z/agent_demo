from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any


STATUSES = ["待处理", "处理中", "待客户回复", "已解决", "已关闭"]
OPEN_STATUSES = {"待处理", "处理中", "待客户回复"}
PRIORITIES = {1: "P1 紧急", 2: "P2 高", 3: "P3 普通", 4: "P4 低"}
CATEGORIES = ["投诉", "退款退货", "物流", "质量", "发票", "其他"]
ASSIGNEES = ["未分配", "林晓", "周敏", "陈嘉", "王磊"]
TEAMS = ["投诉处理组", "售后组", "物流组", "品控组", "财务组", "综合客服组"]
SLA_HOURS = {1: 2, 2: 8, 3: 24, 4: 48}
CATEGORY_TEAM = {
    "投诉": "投诉处理组",
    "退款退货": "售后组",
    "物流": "物流组",
    "质量": "品控组",
    "发票": "财务组",
    "其他": "综合客服组",
}
TRANSITIONS = {
    "待处理": ["处理中", "已解决", "已关闭"],
    "处理中": ["待客户回复", "已解决", "已关闭"],
    "待客户回复": ["处理中", "已解决", "已关闭"],
    "已解决": ["处理中", "已关闭"],
    "已关闭": ["处理中"],
}
TIME_FORMAT = "%Y-%m-%d %H:%M"


def now_str() -> str:
    return datetime.now().strftime(TIME_FORMAT)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in (TIME_FORMAT, "%Y-%m-%d", "%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(value, fmt)
            if fmt == "%m-%d %H:%M":
                parsed = parsed.replace(year=datetime.now().year)
            return parsed
        except (TypeError, ValueError):
            continue
    return None


def display_time(value: str | None) -> str:
    parsed = parse_time(value)
    return parsed.strftime("%m-%d %H:%M") if parsed else (value or "-")


def team_for(category: str) -> str:
    return CATEGORY_TEAM.get(category, "综合客服组")


def sla_due(priority: int, start: str | None = None) -> str:
    base = parse_time(start) or datetime.now()
    return (base + timedelta(hours=SLA_HOURS.get(priority, 24))).strftime(TIME_FORMAT)


def _columns(db: sqlite3.Connection, table: str = "tickets") -> set[str]:
    return {row["name"] if isinstance(row, sqlite3.Row) else row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def ensure_schema(db: sqlite3.Connection) -> None:
    columns = _columns(db)
    additions = {
        "title": "TEXT",
        "assignee": "TEXT DEFAULT '未分配'",
        "team": "TEXT DEFAULT '综合客服组'",
        "source": "TEXT DEFAULT 'manual'",
        "tags": "TEXT DEFAULT '[]'",
        "order_id": "TEXT",
        "sla_due_at": "TEXT",
        "first_response_at": "TEXT",
        "resolved_at": "TEXT",
        "closed_at": "TEXT",
        "updated_at": "TEXT",
        "reopen_count": "INTEGER DEFAULT 0",
        "resolution": "TEXT",
    }
    for column, ddl in additions.items():
        if column not in columns:
            db.execute(f"ALTER TABLE tickets ADD COLUMN {column} {ddl}")
    db.execute("""
        CREATE TABLE IF NOT EXISTS ticket_events(
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          ticket_id INTEGER NOT NULL,
          event_type TEXT NOT NULL,
          actor TEXT DEFAULT '系统',
          content TEXT,
          old_value TEXT,
          new_value TEXT,
          created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ticket_events_ticket ON ticket_events(ticket_id, event_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)")
    _backfill(db)


def _backfill(db: sqlite3.Connection) -> None:
    rows = list(db.execute("SELECT * FROM tickets"))
    for row in rows:
        item = dict(row)
        ticket_id = item["ticket_id"]
        updates: dict[str, Any] = {}
        if not item.get("title"):
            update_title = (item.get("summary") or f"{item.get('category', '其他')}工单").strip()[:40]
            updates["title"] = update_title
        if not item.get("assignee"):
            updates["assignee"] = "未分配"
        if not item.get("team") or (item.get("team") == "综合客服组" and item.get("category") != "其他"):
            updates["team"] = team_for(item.get("category", "其他"))
        if not item.get("source"):
            updates["source"] = "agent_create" if item.get("session_id") else "manual"
        if not item.get("tags"):
            updates["tags"] = "[]"
        if not item.get("updated_at"):
            updates["updated_at"] = item.get("created_at") or now_str()
        if not item.get("sla_due_at"):
            updates["sla_due_at"] = sla_due(int(item.get("priority") or 3), item.get("created_at"))
        if item.get("status") == "已解决" and not item.get("resolved_at"):
            updates["resolved_at"] = item.get("created_at") or now_str()
        if item.get("status") == "已关闭" and not item.get("closed_at"):
            updates["closed_at"] = item.get("created_at") or now_str()
        if updates:
            assignments = ",".join(f"{key}=?" for key in updates)
            db.execute(f"UPDATE tickets SET {assignments} WHERE ticket_id=?", (*updates.values(), ticket_id))
        exists = db.execute("SELECT 1 FROM ticket_events WHERE ticket_id=? LIMIT 1", (ticket_id,)).fetchone()
        if not exists:
            add_event(
                db,
                ticket_id,
                "created",
                "系统",
                "工单创建",
                created_at=item.get("created_at") or now_str(),
            )


def add_event(
    db: sqlite3.Connection,
    ticket_id: int,
    event_type: str,
    actor: str = "系统",
    content: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    created_at: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO ticket_events(ticket_id,event_type,actor,content,old_value,new_value,created_at) VALUES(?,?,?,?,?,?,?)",
        (ticket_id, event_type, actor, content, old_value, new_value, created_at or now_str()),
    )


def _enrich(item: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now()
    due = parse_time(item.get("sla_due_at"))
    status = item.get("status")
    remaining = int((due - now).total_seconds() // 60) if due else None
    closed = status in {"已解决", "已关闭"}
    if closed:
        sla_state = "done"
    elif remaining is not None and remaining < 0:
        sla_state = "overdue"
    elif remaining is not None and remaining <= 120:
        sla_state = "soon"
    else:
        sla_state = "normal"
    try:
        tags = json.loads(item.get("tags") or "[]")
    except (TypeError, json.JSONDecodeError):
        tags = []
    return {
        **item,
        "tags": tags,
        "priority_label": PRIORITIES.get(int(item.get("priority") or 3), "P3 普通"),
        "is_overdue": sla_state == "overdue",
        "sla_state": sla_state,
        "sla_remaining_minutes": remaining,
        "sla_remaining_label": _remaining_label(remaining) if not closed else "已完成",
        "created_display": display_time(item.get("created_at")),
        "updated_display": display_time(item.get("updated_at")),
        "sla_due_display": display_time(item.get("sla_due_at")),
        "resolved_display": display_time(item.get("resolved_at")),
    }


def _remaining_label(minutes: int | None) -> str:
    if minutes is None:
        return "-"
    if minutes < 0:
        hours = abs(minutes) // 60
        return f"超时 {hours} 小时" if hours else f"超时 {abs(minutes)} 分钟"
    if minutes >= 60:
        return f"剩余 {minutes // 60} 小时"
    return f"剩余 {minutes} 分钟"


def create_ticket(
    db: sqlite3.Connection,
    *,
    user_id: int,
    session_id: str | None,
    category: str,
    priority: int,
    summary: str,
    title: str | None = None,
    assignee: str = "未分配",
    team: str | None = None,
    source: str = "manual",
    tags: list[str] | None = None,
    order_id: str | None = None,
) -> dict[str, Any]:
    if category not in CATEGORIES:
        raise ValueError("工单分类不合法")
    if priority not in PRIORITIES:
        raise ValueError("工单优先级只能是 1-4")
    created = now_str()
    resolved_title = (title or summary).strip()[:60] or f"{category}工单"
    cursor = db.execute(
        """
        INSERT INTO tickets(user_id,session_id,category,priority,summary,status,created_at,
          title,assignee,team,source,tags,order_id,sla_due_at,updated_at,reopen_count)
        VALUES(?,?,?,?,?,'待处理',?,?,?,?,?,?,?,?,?,0)
        """,
        (
            user_id,
            session_id,
            category,
            priority,
            summary[:1000],
            created,
            resolved_title,
            assignee or "未分配",
            team or team_for(category),
            source,
            json.dumps(tags or [], ensure_ascii=False),
            order_id,
            sla_due(priority, created),
            created,
        ),
    )
    ticket_id = int(cursor.lastrowid)
    add_event(db, ticket_id, "created", "系统", f"工单创建 · {SLA_HOURS.get(priority, 24)} 小时 SLA", created_at=created)
    return get_ticket(db, ticket_id)  # type: ignore[return-value]


def get_ticket(db: sqlite3.Connection, ticket_id: int) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT t.*, c.name AS customer_name, c.level AS customer_level, c.phone AS customer_phone,
               s.status AS session_status, s.channel AS session_channel, s.name AS session_name
        FROM tickets t
        LEFT JOIN customers c ON c.user_id=t.user_id
        LEFT JOIN sessions s ON s.session_id=t.session_id
        WHERE t.ticket_id=?
        """,
        (ticket_id,),
    ).fetchone()
    if not row:
        return None
    return _enrich(dict(row))


def get_events(db: sqlite3.Connection, ticket_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT * FROM ticket_events WHERE ticket_id=? ORDER BY event_id DESC LIMIT 100",
        (ticket_id,),
    ).fetchall()
    return [{**dict(row), "created_display": display_time(row["created_at"])} for row in rows]


def list_tickets(
    db: sqlite3.Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    priority: int | None = None,
    assignee: str | None = None,
    q: str | None = None,
    overdue: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    clauses = ["1=1"]
    params: list[Any] = []
    if status == "open":
        clauses.append(f"t.status IN ({','.join('?' for _ in OPEN_STATUSES)})")
        params.extend(sorted(OPEN_STATUSES))
    elif status:
        clauses.append("t.status=?")
        params.append(status)
    if category:
        clauses.append("t.category=?")
        params.append(category)
    if priority:
        clauses.append("t.priority=?")
        params.append(priority)
    if assignee:
        clauses.append("t.assignee=?")
        params.append(assignee)
    if overdue:
        clauses.append("t.status IN ('待处理','处理中','待客户回复') AND t.sla_due_at IS NOT NULL AND t.sla_due_at < ?")
        params.append(now_str())
    if q:
        clauses.append("(t.title LIKE ? OR t.summary LIKE ? OR CAST(t.ticket_id AS TEXT) LIKE ? OR c.name LIKE ? OR t.tags LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like, like, like])
    where = " AND ".join(clauses)
    page = max(1, page)
    page_size = max(5, min(100, page_size))
    total = db.execute(
        f"SELECT COUNT(*) FROM tickets t LEFT JOIN customers c ON c.user_id=t.user_id WHERE {where}",
        params,
    ).fetchone()[0]
    rows = db.execute(
        f"""
        SELECT t.*, c.name AS customer_name, c.level AS customer_level, c.phone AS customer_phone,
               s.status AS session_status, s.channel AS session_channel
        FROM tickets t
        LEFT JOIN customers c ON c.user_id=t.user_id
        LEFT JOIN sessions s ON s.session_id=t.session_id
        WHERE {where}
        ORDER BY CASE t.status WHEN '待处理' THEN 0 WHEN '处理中' THEN 1 WHEN '待客户回复' THEN 2
                 WHEN '已解决' THEN 3 ELSE 4 END,
                 CASE t.priority WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 2 ELSE 3 END,
                 COALESCE(t.sla_due_at, t.created_at) ASC
        LIMIT ? OFFSET ?
        """,
        (*params, page_size, (page - 1) * page_size),
    ).fetchall()
    return {
        "items": [_enrich(dict(row)) for row in rows],
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "pages": max(1, (int(total) + page_size - 1) // page_size),
    }


def _change_status(
    db: sqlite3.Connection,
    ticket_id: int,
    new_status: str,
    actor: str = "林晓",
    note: str | None = None,
) -> None:
    row = db.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    if not row:
        raise ValueError("工单不存在")
    old_status = row["status"]
    if new_status == old_status:
        return
    if new_status not in STATUSES:
        raise ValueError("工单状态不合法")
    if new_status not in TRANSITIONS.get(old_status, []):
        raise ValueError(f"不允许从「{old_status}」流转到「{new_status}」")
    now = now_str()
    updates: dict[str, Any] = {"status": new_status, "updated_at": now}
    if new_status == "处理中" and old_status in {"已解决", "已关闭"}:
        updates["reopen_count"] = int(row["reopen_count"] or 0) + 1
        updates["resolved_at"] = None
        updates["closed_at"] = None
        updates["resolution"] = None
    if new_status == "已解决":
        updates["resolved_at"] = now
        updates["closed_at"] = None
    if new_status == "已关闭":
        updates["closed_at"] = now
        if not row["resolved_at"]:
            updates["resolved_at"] = now
    assignments = ",".join(f"{key}=?" for key in updates)
    db.execute(f"UPDATE tickets SET {assignments} WHERE ticket_id=?", (*updates.values(), ticket_id))
    add_event(
        db,
        ticket_id,
        "reopened" if new_status == "处理中" and old_status in {"已解决", "已关闭"} else "status",
        actor,
        note or f"状态变更为「{new_status}」",
        old_status,
        new_status,
    )


def update_ticket(db: sqlite3.Connection, ticket_id: int, fields: dict[str, Any], actor: str = "林晓") -> dict[str, Any]:
    row = db.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    if not row:
        raise ValueError("工单不存在")
    current = dict(row)
    changes: dict[str, Any] = {}
    if "status" in fields and fields["status"] and fields["status"] != current["status"]:
        _change_status(db, ticket_id, str(fields["status"]), actor)
    simple_fields = ["title", "summary", "assignee", "team", "order_id", "resolution"]
    for field in simple_fields:
        if field in fields and fields[field] is not None and fields[field] != current.get(field):
            changes[field] = fields[field]
    if "category" in fields and fields["category"] and fields["category"] != current.get("category"):
        if fields["category"] not in CATEGORIES:
            raise ValueError("工单分类不合法")
        changes["category"] = fields["category"]
        if "team" not in fields:
            changes["team"] = team_for(fields["category"])
    if "priority" in fields and fields["priority"] and int(fields["priority"]) != int(current.get("priority") or 3):
        if int(fields["priority"]) not in PRIORITIES:
            raise ValueError("工单优先级只能是 1-4")
        changes["priority"] = int(fields["priority"])
        changes["sla_due_at"] = sla_due(int(fields["priority"]), current.get("created_at"))
    if "tags" in fields and fields["tags"] is not None:
        tags = fields["tags"]
        if isinstance(tags, str):
            tags = [item.strip() for item in tags.split(",") if item.strip()]
        changes["tags"] = json.dumps(tags[:10], ensure_ascii=False)
    if changes:
        changes["updated_at"] = now_str()
        assignments = ",".join(f"{key}=?" for key in changes)
        db.execute(f"UPDATE tickets SET {assignments} WHERE ticket_id=?", (*changes.values(), ticket_id))
        if "assignee" in changes:
            add_event(db, ticket_id, "assign", actor, f"工单分派给 {changes['assignee']}", current.get("assignee"), changes["assignee"])
        if "priority" in changes:
            add_event(db, ticket_id, "priority", actor, f"优先级调整为 P{changes['priority']}", str(current.get("priority")), str(changes["priority"]))
        if "category" in changes:
            add_event(db, ticket_id, "category", actor, f"分类调整为 {changes['category']}", current.get("category"), changes["category"])
        if "resolution" in changes:
            add_event(db, ticket_id, "resolution", actor, "补充处理结果")
        if any(key in changes for key in ("title", "summary", "team", "order_id", "tags")):
            add_event(db, ticket_id, "updated", actor, "更新工单信息")
    return get_ticket(db, ticket_id)  # type: ignore[return-value]


def add_comment(
    db: sqlite3.Connection,
    ticket_id: int,
    content: str,
    internal: bool = False,
    actor: str = "林晓",
) -> dict[str, Any]:
    row = db.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    if not row:
        raise ValueError("工单不存在")
    content = (content or "").strip()
    if not content:
        raise ValueError("回复内容不能为空")
    now = now_str()
    event_type = "note" if internal else "reply"
    add_event(db, ticket_id, event_type, actor, content[:2000])
    updates: dict[str, Any] = {"updated_at": now}
    if not internal:
        if not row["first_response_at"]:
            updates["first_response_at"] = now
        if row["status"] == "待处理":
            updates["status"] = "处理中"
            add_event(db, ticket_id, "status", actor, "回复客户后进入处理中", "待处理", "处理中")
        elif row["status"] == "待客户回复":
            updates["status"] = "处理中"
            add_event(db, ticket_id, "status", actor, "已回复客户，工单回到处理中", "待客户回复", "处理中")
    assignments = ",".join(f"{key}=?" for key in updates)
    db.execute(f"UPDATE tickets SET {assignments} WHERE ticket_id=?", (*updates.values(), ticket_id))
    return get_ticket(db, ticket_id)  # type: ignore[return-value]


def assign_ticket(db: sqlite3.Connection, ticket_id: int, assignee: str, team: str | None = None, actor: str = "林晓") -> dict[str, Any]:
    return update_ticket(db, ticket_id, {"assignee": assignee, **({"team": team} if team else {})}, actor)


def reopen_ticket(db: sqlite3.Connection, ticket_id: int, reason: str = "用户问题未解决", actor: str = "林晓") -> dict[str, Any]:
    _change_status(db, ticket_id, "处理中", actor, reason)
    return get_ticket(db, ticket_id)  # type: ignore[return-value]


def close_ticket(db: sqlite3.Connection, ticket_id: int, reason: str = "工单关闭", actor: str = "林晓") -> dict[str, Any]:
    _change_status(db, ticket_id, "已关闭", actor, reason)
    return get_ticket(db, ticket_id)  # type: ignore[return-value]


def stats(db: sqlite3.Connection) -> dict[str, Any]:
    rows = [_enrich(dict(row)) for row in db.execute("SELECT * FROM tickets")]
    by_status = {status: 0 for status in STATUSES}
    by_category = {category: 0 for category in CATEGORIES}
    by_priority = {str(priority): 0 for priority in PRIORITIES}
    by_assignee: dict[str, int] = {}
    open_tickets = [item for item in rows if item["status"] in OPEN_STATUSES]
    for item in rows:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        by_category[item["category"]] = by_category.get(item["category"], 0) + 1
        by_priority[str(item["priority"])] = by_priority.get(str(item["priority"]), 0) + 1
        by_assignee[item["assignee"] or "未分配"] = by_assignee.get(item["assignee"] or "未分配", 0) + 1
    resolved = [item for item in rows if item["status"] in {"已解决", "已关闭"} and item.get("resolved_at")]
    durations = []
    for item in resolved:
        start, end = parse_time(item.get("created_at")), parse_time(item.get("resolved_at"))
        if start and end:
            durations.append((end - start).total_seconds() / 3600)
    sla_ok = 0
    for item in resolved:
        due, end = parse_time(item.get("sla_due_at")), parse_time(item.get("resolved_at"))
        if due and end and end <= due:
            sla_ok += 1
    today = datetime.now().strftime("%Y-%m-%d")
    resolved_today = sum(1 for item in rows if (item.get("resolved_at") or "").startswith(today))
    trend = []
    for offset in range(6, -1, -1):
        day = (datetime.now() - timedelta(days=offset)).strftime("%Y-%m-%d")
        trend.append({
            "date": day[5:],
            "created": sum(1 for item in rows if (item.get("created_at") or "").startswith(day) or (item.get("created_at") or "").startswith(day[5:])),
            "resolved": sum(1 for item in rows if (item.get("resolved_at") or "").startswith(day) or (item.get("resolved_at") or "").startswith(day[5:])),
        })
    return {
        "total": len(rows),
        "open": len(open_tickets),
        "overdue": sum(1 for item in open_tickets if item["is_overdue"]),
        "due_soon": sum(1 for item in open_tickets if item["sla_state"] == "soon"),
        "resolved_today": resolved_today,
        "avg_resolution_hours": round(sum(durations) / len(durations), 1) if durations else 0,
        "sla_compliance": round(sla_ok / len(resolved), 3) if resolved else 1.0,
        "by_status": by_status,
        "by_category": by_category,
        "by_priority": by_priority,
        "by_assignee": by_assignee,
        "trend": trend,
    }


def meta() -> dict[str, Any]:
    return {
        "statuses": STATUSES,
        "open_statuses": sorted(OPEN_STATUSES),
        "priorities": [{"value": key, "label": value, "sla_hours": SLA_HOURS[key]} for key, value in PRIORITIES.items()],
        "categories": CATEGORIES,
        "teams": TEAMS,
        "assignees": ASSIGNEES,
        "transitions": TRANSITIONS,
    }
