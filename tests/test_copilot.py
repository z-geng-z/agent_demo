from __future__ import annotations

import sqlite3
import unittest

from services import copilot, ticket_service


class CopilotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE customers(user_id INTEGER PRIMARY KEY,name TEXT,level TEXT,phone TEXT);
        CREATE TABLE products(sku_id INTEGER PRIMARY KEY,title TEXT,category TEXT,price REAL,stock INTEGER,detail TEXT);
        CREATE TABLE orders(order_id TEXT PRIMARY KEY,user_id INTEGER,sku_id INTEGER,amount REAL,qty INTEGER,status TEXT,created_at TEXT);
        CREATE TABLE logistics(order_id TEXT PRIMARY KEY,carrier TEXT,track_no TEXT,status TEXT,latest_event TEXT,eta TEXT);
        CREATE TABLE sessions(session_id TEXT PRIMARY KEY,user_id INTEGER,name TEXT,channel TEXT,status TEXT,preview TEXT,updated_at TEXT);
        CREATE TABLE tickets(ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,session_id TEXT,category TEXT,priority INTEGER,summary TEXT,status TEXT,created_at TEXT);
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT,role TEXT,content TEXT,intent TEXT,created_at TEXT,meta TEXT,source TEXT);
        INSERT INTO customers VALUES(1001,'林女士','银卡','138****2048');
        INSERT INTO products VALUES(21001,'云感轻羽羽绒服','服饰',699,28,'充绒量 90g');
        INSERT INTO orders VALUES('SG20261120001',1001,21001,699,1,'shipped','2026-11-19 10:25');
        INSERT INTO logistics VALUES('SG20261120001','顺丰速运','SF01','运输中','已到达杭州转运中心','11月21日');
        INSERT INTO sessions VALUES('S-1001',1001,'林女士','天猫','处理中','','2026-11-24 09:00');
        INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES('S-1001','user','查一下订单 SG20261120001 物流','aftersale','2026-11-24 09:00','manual');
        """)
        ticket_service.ensure_schema(self.db)
        self.session = self.db.execute("SELECT * FROM sessions WHERE session_id='S-1001'").fetchone()

    def tearDown(self) -> None:
        self.db.close()

    def test_build_copilot(self) -> None:
        data = copilot.build_copilot(self.db, self.session)
        self.assertEqual(data["intent"], "aftersale")
        self.assertGreaterEqual(len(data["suggested_replies"]), 2)
        self.assertIn("order", [action["key"] for action in data["next_actions"]])
        self.assertIn("waiting_sessions", data["agent_stats"])
        for reply in data["suggested_replies"]:
            self.assertNotIn("保证退款", reply["text"])
            self.assertNotIn("赔偿", reply["text"])

    def test_order_action(self) -> None:
        result = copilot.run_action(self.db, self.session, "order")
        self.assertEqual(result["kind"], "result")
        self.assertIn("SG20261120001", result["text"])
        self.assertIn("顺丰速运", result["text"])

    def test_complaint_risk_high(self) -> None:
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
            ("S-1001", "user", "你们太差了，我要投诉", "complaint", "2026-11-24 09:01", "manual"),
        )
        data = copilot.build_copilot(self.db, self.session)
        self.assertEqual(data["risk"]["level"], "high")
        self.assertTrue(data["risk"]["reasons"])

    def test_ticket_context_draft(self) -> None:
        ticket = ticket_service.create_ticket(
            self.db,
            user_id=1001,
            session_id="S-1001",
            category="物流",
            priority=2,
            summary="物流延迟未更新",
        )
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
            ("S-1001", "user", "工单进度怎么样了", "ticket", "2026-11-24 09:02", "manual"),
        )
        data = copilot.build_copilot(self.db, self.session)
        self.assertEqual(data["intent"], "ticket")
        self.assertIn(f"TK-{ticket['ticket_id']:04d}", data["suggested_replies"][0]["text"])

    def test_policy_action(self) -> None:
        result = copilot.run_action(self.db, self.session, "policy")
        self.assertEqual(result["kind"], "result")
        self.assertTrue(result["citations"])


if __name__ == "__main__":
    unittest.main()
