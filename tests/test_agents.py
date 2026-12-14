from __future__ import annotations

import os
import sqlite3
import unittest

os.environ["LLM_API_KEY"] = ""

from agents.intent import detect_intent  # noqa: E402
from agents.orchestrator import answer_message  # noqa: E402
from agents.preprocess import preprocess  # noqa: E402
from agents.summary import build_summary  # noqa: E402
from guard.compliance import check as compliance_check  # noqa: E402
from guard.compliance import enforce_compliance  # noqa: E402
from guard.privacy import mask  # noqa: E402
from rag.indexer import split_text  # noqa: E402
from rag.retriever import get_kb, load_policies  # noqa: E402
from services import ticket_service  # noqa: E402


class AgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE customers(user_id INTEGER PRIMARY KEY,name TEXT,level TEXT,phone TEXT);
        CREATE TABLE products(sku_id INTEGER PRIMARY KEY,title TEXT,category TEXT,price REAL,stock INTEGER,detail TEXT);
        CREATE TABLE orders(order_id TEXT PRIMARY KEY,user_id INTEGER,sku_id INTEGER,amount REAL,qty INTEGER,status TEXT,created_at TEXT);
        CREATE TABLE logistics(order_id TEXT PRIMARY KEY,carrier TEXT,track_no TEXT,status TEXT,latest_event TEXT,eta TEXT);
        CREATE TABLE tickets(ticket_id INTEGER PRIMARY KEY,user_id INTEGER,session_id TEXT,category TEXT,priority INTEGER,summary TEXT,status TEXT,created_at TEXT);
        CREATE TABLE sessions(session_id TEXT PRIMARY KEY,user_id INTEGER,name TEXT,channel TEXT,status TEXT,preview TEXT,updated_at TEXT);
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT,role TEXT,content TEXT,intent TEXT,created_at TEXT);
        INSERT INTO customers VALUES(1001,'林女士','银卡','138****2048');
        INSERT INTO products VALUES(21001,'云感轻羽羽绒服','服饰',699,28,'充绒量 90g，建议 0 至 10℃ 穿着');
        INSERT INTO products VALUES(21003,'漫步缓震跑鞋','运动',459,17,'网布鞋面，EVA 缓震中底');
        INSERT INTO orders VALUES('SG20261120001',1001,21001,699,1,'shipped','2026-11-19');
        INSERT INTO logistics VALUES('SG20261120001','顺丰','SF01','运输中','杭州转运中心','11月21日');
        INSERT INTO tickets VALUES(1,1001,'S-1001','物流',3,'催物流','待处理','11-20 09:00');
        INSERT INTO sessions VALUES('S-1001',1001,'林女士','天猫','在线','',now())
        """.replace("now()", "'11-20 09:00'"))
        ticket_service.ensure_schema(self.db)
        self.session = self.db.execute("SELECT * FROM sessions WHERE session_id='S-1001'").fetchone()

    def tearDown(self) -> None:
        self.db.close()

    def test_intents(self) -> None:
        self.assertEqual(detect_intent("羽绒服保暖吗")[0], "presale")
        self.assertEqual(detect_intent("物流到哪里了")[0], "aftersale")
        self.assertEqual(detect_intent("我要投诉")[0], "complaint")
        self.assertEqual(detect_intent("转人工")[0], "complaint")

    def test_presale_grounded(self) -> None:
        reply = answer_message(self.db, self.session, "羽绒服保暖吗")
        self.assertEqual(reply.intent, "presale")
        self.assertIn("SKU 21001", reply.reply)
        self.assertIn("search_product_kb", reply.tools)
        self.assertFalse(reply.need_human)
        self.assertTrue(reply.citations)
        self.assertEqual(reply.citations[0].doc_id, "21001")

    def test_order_authorization(self) -> None:
        reply = answer_message(self.db, {"session_id": "S-2", "user_id": 1002}, "查订单 SG20261120001")
        self.assertIn("当前账号", reply.reply)

    def test_policy_has_source(self) -> None:
        docs = load_policies().search("七天无理由退货", 1)
        self.assertEqual(docs[0]["policy_id"], "POL-RET-001")

    def test_policy_answer(self) -> None:
        reply = answer_message(self.db, self.session, "退货怎么操作")
        self.assertEqual(reply.intent, "aftersale")
        self.assertIn("POL-RET-001", reply.reply)
        self.assertIn("search_policy_kb", reply.tools)

    def test_create_ticket(self) -> None:
        reply = answer_message(self.db, self.session, "帮我创建质量问题工单，鞋底坏了")
        self.assertEqual(reply.intent, "ticket")
        self.assertIn("create_ticket", reply.tools)
        self.assertIn("质量", reply.reply)
        self.assertFalse(reply.need_human)

    def test_ticket_list_without_id(self) -> None:
        reply = answer_message(self.db, self.session, "工单进度怎么样了")
        self.assertEqual(reply.intent, "ticket")
        self.assertIn("TK-0001", reply.reply)

    def test_compliance_intercepts(self) -> None:
        reply, blocked = enforce_compliance("肯定退款")
        self.assertTrue(blocked)
        self.assertIn("人工", reply)

    def test_compliance_soft_rewrite(self) -> None:
        reply, blocked, rewritten = compliance_check("我保证尽快处理")
        self.assertFalse(blocked)
        self.assertTrue(rewritten)
        self.assertNotIn("保证", reply)

    def test_knowledge_base_stats(self) -> None:
        kb = get_kb()
        self.assertEqual(kb.stats["product"]["docs"], 50)
        self.assertEqual(kb.stats["policy"]["docs"], 36)
        self.assertEqual(kb.stats["faq"]["docs"], 72)
        self.assertGreater(kb.stats["total_chunks"], 300)

    def test_faq_retrieval(self) -> None:
        results = get_kb().search_faq("退款多久到账", limit=1)
        self.assertEqual(results[0]["faq_id"], "FAQ-052")

    def test_product_retrieval_specs(self) -> None:
        results = get_kb().search_product("跑鞋是什么材质", limit=1)
        self.assertEqual(str(results[0]["doc_id"]), "21003")
        self.assertIn("EVA", results[0]["text"])

    def test_chunking_overlap(self) -> None:
        text = "第一段内容。" * 120
        chunks = split_text(text, size=380, overlap=50)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 500 for chunk in chunks))

    def test_pronoun_resolution(self) -> None:
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at) VALUES(?,?,?,?,?)",
            ("S-1001", "user", "订单 SG20261120001 到哪了", "aftersale", "11-20 09:01"),
        )
        pre = preprocess(self.db, self.session, "这个订单到哪了")
        self.assertEqual(pre.slots.get("order_id"), "SG20261120001")
        self.assertTrue(pre.slots.get("resolved_order"))

    def test_low_confidence_escalates_second_time(self) -> None:
        first = answer_message(self.db, self.session, "量子悬浮滑板多少钱")
        second = answer_message(self.db, self.session, "量子悬浮滑板有优惠吗")
        self.assertEqual(first.intent, "presale")
        self.assertEqual(first.confidence, "low")
        self.assertTrue(second.need_human)
        self.assertIn("人工客服", second.reply)

    def test_summary_structure(self) -> None:
        self.db.execute(
            "INSERT INTO messages(session_id,role,content,intent,created_at) VALUES(?,?,?,?,?)",
            ("S-1001", "user", "订单 SG20261120001 想退货", "aftersale", "11-20 09:02"),
        )
        summary = build_summary(self.db, self.session)
        self.assertIn("问题类别", summary["text"])
        self.assertIn("涉及订单", summary["text"])
        self.assertTrue(summary["suggestion"])
        self.assertEqual(summary["order_id"], "SG20261120001")

    def test_privacy_mask(self) -> None:
        self.assertEqual(mask("联系 13812345678"), "联系 138****5678")


if __name__ == "__main__":
    unittest.main()
