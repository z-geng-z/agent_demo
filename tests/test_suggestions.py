from __future__ import annotations

import json
import sqlite3
import unittest
from types import SimpleNamespace

from agents.result import Citation
from services import suggestions


class SuggestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT,role TEXT,content TEXT,intent TEXT,created_at TEXT,meta TEXT,source TEXT);
        """)
        self.session = {"session_id": "S-1"}
        self.pre = SimpleNamespace(message="订单到哪了", sentiment="normal", slots={"issue_type": "logistics"})

    def tearDown(self) -> None:
        self.db.close()

    def reply(self, **overrides):
        values = dict(
            need_human=False,
            intent="aftersale",
            confidence="high",
            reply="订单已发货，预计明天送达。",
            slots={"issue_type": "logistics", "order_id": "SG20261120001"},
            tools=["query_order", "query_logistics"],
            citations=[],
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_aftersale_suggestions_are_grounded(self) -> None:
        items = suggestions.build_suggestions(self.db, self.session, self.pre, self.reply())
        self.assertGreaterEqual(len(items), 2)
        self.assertLessEqual(len(items), 3)
        for item in items:
            self.assertLessEqual(len(item["text"]), 12)
            self.assertIn(item["type"], {"aftersale", "presale", "ticket"})
            self.assertIn(item["grounded"], {"policy_kb", "faq_kb", "product_kb", "tool"})

    def test_slot_followup_has_no_suggestions(self) -> None:
        reply = self.reply(reply="麻烦提供一下订单号（以 SG 开头），我来查询订单和物流信息。", slots={})
        self.assertEqual(suggestions.build_suggestions(self.db, self.session, self.pre, reply), [])

    def test_complaint_and_low_confidence_have_no_suggestions(self) -> None:
        self.assertEqual(suggestions.build_suggestions(self.db, self.session, self.pre, self.reply(intent="complaint", need_human=True)), [])
        self.assertEqual(suggestions.build_suggestions(self.db, self.session, self.pre, self.reply(confidence="low")), [])

    def test_duplicate_questions_are_removed(self) -> None:
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
            ("S-1", "user", "怎么申请退货？", "aftersale", "11-24 09:00", "manual"),
        )
        items = suggestions.build_suggestions(self.db, self.session, self.pre, self.reply())
        self.assertNotIn("怎么申请退货？", [item["text"] for item in items])

    def test_presale_suggestions(self) -> None:
        reply = self.reply(intent="presale", citations=[Citation(kind="product", doc_id="21001", title="羽绒服", source="商品知识库")])
        items = suggestions.build_suggestions(self.db, self.session, self.pre, reply)
        self.assertTrue(items)
        self.assertTrue(any(item["grounded"] == "product_kb" for item in items))

    def test_first_screen(self) -> None:
        items = suggestions.first_screen_items()
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["type"], "aftersale")

    def test_stats(self) -> None:
        meta = json.dumps({"suggestions": [{"text": "怎么查物流？", "type": "aftersale"}], "need_human": False}, ensure_ascii=False)
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,meta,source) VALUES(?,?,?,?,?,?,?)",
            ("S-1", "assistant", "回复", "aftersale", "11-24 09:00", meta, "manual"),
        )
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at,source) VALUES(?,?,?,?,?,?)",
            ("S-1", "user", "怎么查物流？", "aftersale", "11-24 09:01", "suggestion_click"),
        )
        data = suggestions.stats(self.db)
        self.assertEqual(data["replies"], 1)
        self.assertEqual(data["clicks"], 1)
        self.assertEqual(data["impressions"], 1)
        self.assertEqual(data["display_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
