from __future__ import annotations

import sqlite3
import unittest

from services import ticket_service


class TicketServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE customers(user_id INTEGER PRIMARY KEY,name TEXT,level TEXT,phone TEXT);
        CREATE TABLE sessions(session_id TEXT PRIMARY KEY,user_id INTEGER,name TEXT,channel TEXT,status TEXT,preview TEXT,updated_at TEXT);
        CREATE TABLE tickets(ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,session_id TEXT,category TEXT,priority INTEGER,summary TEXT,status TEXT DEFAULT '待处理',created_at TEXT);
        INSERT INTO customers VALUES(1001,'林女士','银卡','138****2048');
        INSERT INTO sessions VALUES('S-1001',1001,'林女士','天猫','在线','','2026-11-23 09:00');
        """)
        ticket_service.ensure_schema(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def _create(self, **overrides):
        params = dict(
            user_id=1001,
            session_id="S-1001",
            category="物流",
            priority=2,
            summary="订单物流两天没有更新，客户要求核实",
            tags=["物流", "催单"],
            order_id="SG20261120001",
        )
        params.update(overrides)
        return ticket_service.create_ticket(self.db, **params)

    def test_create_ticket_has_sla_team_and_event(self) -> None:
        ticket = self._create()
        self.assertEqual(ticket["status"], "待处理")
        self.assertEqual(ticket["team"], "物流组")
        self.assertEqual(ticket["assignee"], "未分配")
        self.assertEqual(ticket["tags"], ["物流", "催单"])
        self.assertTrue(ticket["sla_due_at"])
        events = ticket_service.get_events(self.db, ticket["ticket_id"])
        self.assertEqual(events[-1]["event_type"], "created")

    def test_status_machine_and_reopen(self) -> None:
        ticket = self._create()
        ticket_id = ticket["ticket_id"]
        with self.assertRaises(ValueError):
            ticket_service.update_ticket(self.db, ticket_id, {"status": "待客户回复"})
        ticket_service.update_ticket(self.db, ticket_id, {"status": "处理中"})
        ticket_service.update_ticket(self.db, ticket_id, {"status": "待客户回复"})
        ticket_service.update_ticket(self.db, ticket_id, {"status": "已解决"})
        resolved = ticket_service.get_ticket(self.db, ticket_id)
        self.assertTrue(resolved["resolved_at"])
        reopened = ticket_service.reopen_ticket(self.db, ticket_id, "客户反馈仍未解决")
        self.assertEqual(reopened["status"], "处理中")
        self.assertEqual(reopened["reopen_count"], 1)
        self.assertIsNone(reopened["resolved_at"])

    def test_comments_private_and_public(self) -> None:
        ticket = self._create()
        ticket_id = ticket["ticket_id"]
        ticket_service.add_comment(self.db, ticket_id, "内部核实：承运商中转停滞", internal=True)
        unchanged = ticket_service.get_ticket(self.db, ticket_id)
        self.assertEqual(unchanged["status"], "待处理")
        ticket_service.add_comment(self.db, ticket_id, "已联系承运商，预计明天送达", internal=False)
        replied = ticket_service.get_ticket(self.db, ticket_id)
        self.assertEqual(replied["status"], "处理中")
        self.assertTrue(replied["first_response_at"])
        events = ticket_service.get_events(self.db, ticket_id)
        types = [event["event_type"] for event in events]
        self.assertIn("note", types)
        self.assertIn("reply", types)

    def test_assign_and_priority_resla(self) -> None:
        ticket = self._create()
        ticket_id = ticket["ticket_id"]
        assigned = ticket_service.assign_ticket(self.db, ticket_id, "周敏")
        self.assertEqual(assigned["assignee"], "周敏")
        old_due = assigned["sla_due_at"]
        updated = ticket_service.update_ticket(self.db, ticket_id, {"priority": 1})
        self.assertEqual(updated["priority"], 1)
        self.assertNotEqual(updated["sla_due_at"], old_due)

    def test_list_filters_and_stats(self) -> None:
        self._create()
        second = self._create(category="投诉", priority=1, summary="客户投诉客服态度")
        ticket_service.update_ticket(self.db, second["ticket_id"], {"status": "处理中"})
        result = ticket_service.list_tickets(self.db, status="open", q="投诉")
        self.assertEqual(result["total"], 1)
        stats = ticket_service.stats(self.db)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["open"], 2)
        self.assertEqual(stats["by_category"]["物流"], 1)
        self.assertEqual(stats["by_priority"]["1"], 1)

    def test_overdue_filter(self) -> None:
        ticket = self._create(priority=1)
        self.db.execute("UPDATE tickets SET sla_due_at='2020-01-01 00:00' WHERE ticket_id=?", (ticket["ticket_id"],))
        result = ticket_service.list_tickets(self.db, overdue=True)
        self.assertEqual(result["total"], 1)
        self.assertTrue(result["items"][0]["is_overdue"])


if __name__ == "__main__":
    unittest.main()
