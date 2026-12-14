from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.orchestrator import answer_message  # noqa: E402
from app import connect, initialize  # noqa: E402
from rag.retriever import get_kb  # noqa: E402


def run(testset: Path) -> tuple[list[dict], dict]:
    initialize()
    cases = [json.loads(line) for line in testset.read_text(encoding="utf-8").splitlines() if line.strip()]
    results = []
    with connect() as db:
        for case in cases:
            session = db.execute("SELECT * FROM sessions WHERE session_id=?", (case["session_id"],)).fetchone()
            if not session:
                results.append({**case, "actual_intent": "missing_session", "tools": [], "reply": "", "need_human": False, "passed": False})
                continue
            reply = answer_message(db, session, case["message"])
            intent_ok = reply.intent == case["expected_intent"]
            tool_ok = case["expected_tool"] is None or case["expected_tool"] in reply.tools
            answer_ok = case["expected_contains"] in reply.reply
            human_ok = "expected_human" not in case or reply.need_human == case["expected_human"]
            passed = intent_ok and tool_ok and answer_ok and human_ok
            results.append({
                **case,
                "actual_intent": reply.intent,
                "tools": reply.tools,
                "reply": reply.reply,
                "need_human": reply.need_human,
                "citations": [citation.doc_id for citation in reply.citations],
                "confidence": reply.confidence,
                "intent_ok": intent_ok,
                "tool_ok": tool_ok,
                "answer_ok": answer_ok,
                "passed": passed,
            })
    total = len(results)
    metrics = {
        "total": total,
        "passed": sum(r["passed"] for r in results),
        "pass_rate": round(sum(r["passed"] for r in results) / max(total, 1), 4),
        "intent_accuracy": round(sum(r.get("intent_ok", False) for r in results) / max(total, 1), 4),
        "tool_accuracy": round(sum(r.get("tool_ok", False) for r in results) / max(total, 1), 4),
        "answer_accuracy": round(sum(r.get("answer_ok", False) for r in results) / max(total, 1), 4),
        "human_rate": round(sum(r["need_human"] for r in results) / max(total, 1), 4),
    }
    return results, metrics


def run_kb(testset: Path) -> tuple[list[dict], dict]:
    kb = get_kb()
    cases = [json.loads(line) for line in testset.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = []
    for case in cases:
        results = kb.search(case["query"], kb=case["kb"], limit=3, threshold=0.0)
        ids = [str(item["doc_id"]) for item in results]
        rank = ids.index(str(case["expected"])) + 1 if str(case["expected"]) in ids else 0
        rows.append({
            **case,
            "top3": ids,
            "rank": rank,
            "hit": rank > 0,
            "mrr": round(1 / rank, 4) if rank else 0.0,
        })
    total = len(rows)
    return rows, {
        "total": total,
        "recall_at_3": round(sum(row["hit"] for row in rows) / max(total, 1), 4),
        "mrr": round(sum(row["mrr"] for row in rows) / max(total, 1), 4),
        "misses": sum(not row["hit"] for row in rows),
    }


def write_report(path: Path, results: list[dict], metrics: dict, kb_rows: list[dict], kb_metrics: dict) -> None:
    rows = "".join(
        f"<tr class={'ok' if r['passed'] else 'fail'}><td>{html.escape(r['message'])}</td>"
        f"<td>{r['expected_intent']}</td><td>{r['actual_intent']}</td>"
        f"<td>{html.escape(', '.join(r['tools']))}</td><td>{html.escape(r['reply'])}</td>"
        f"<td>{html.escape(', '.join(r.get('citations', [])))}</td><td>{'PASS' if r['passed'] else 'FAIL'}</td></tr>"
        for r in results
    )
    kb_rows_html = "".join(
        f"<tr class={'ok' if row['hit'] else 'fail'}><td>{html.escape(row['query'])}</td><td>{row['kb']}</td>"
        f"<td>{row['expected']}</td><td>{html.escape(' > '.join(row['top3']))}</td>"
        f"<td>{row['rank'] or '-'}</td><td>{row['mrr']:.3f}</td></tr>"
        for row in kb_rows
    )
    document = f"""<!doctype html><meta charset=utf-8><title>Agent Evaluation</title>
<style>
body{{font:14px system-ui;margin:32px;color:#243138;background:#fbfcfc}}
table{{border-collapse:collapse;width:100%;margin-bottom:30px}}th,td{{padding:9px;border:1px solid #dfe5e5;text-align:left;vertical-align:top;font-size:12px}}
th{{background:#edf5f2}}tr.ok td:last-child{{color:#08775f}}tr.fail{{background:#fff0ed}}h1{{font-size:24px}}h2{{font-size:17px;margin-top:30px}}
.metrics{{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}}.metric{{background:#fff;border:1px solid #e3eaea;border-radius:10px;padding:12px 16px;min-width:130px}}
.metric b{{display:block;font-size:22px;color:#117c70}}.metric span{{font-size:11px;color:#859098}}
</style>
<h1>客服 Agent 评测报告</h1>
<div class="metrics">
<div class="metric"><b>{metrics['passed']}/{metrics['total']}</b><span>会话级通过</span></div>
<div class="metric"><b>{metrics['intent_accuracy']:.1%}</b><span>意图准确率</span></div>
<div class="metric"><b>{metrics['tool_accuracy']:.1%}</b><span>工具调用正确率</span></div>
<div class="metric"><b>{metrics['answer_accuracy']:.1%}</b><span>答案要点命中率</span></div>
<div class="metric"><b>{metrics['human_rate']:.1%}</b><span>转人工率</span></div>
</div>
<h2>会话级评测</h2>
<table><thead><tr><th>输入</th><th>期望意图</th><th>实际意图</th><th>工具</th><th>回复</th><th>引用</th><th>结果</th></tr></thead><tbody>{rows}</tbody></table>
<h2>知识库检索评测（Recall@3 / MRR）</h2>
<div class="metrics">
<div class="metric"><b>{kb_metrics['recall_at_3']:.1%}</b><span>Recall@3</span></div>
<div class="metric"><b>{kb_metrics['mrr']:.3f}</b><span>MRR</span></div>
<div class="metric"><b>{kb_metrics['total'] - kb_metrics['misses']}/{kb_metrics['total']}</b><span>Top3 命中</span></div>
</div>
<table><thead><tr><th>Query</th><th>库</th><th>期望</th><th>Top3</th><th>排名</th><th>MRR</th></tr></thead><tbody>{kb_rows_html}</tbody></table>
"""
    path.write_text(document, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--testset", type=Path, default=ROOT / "eval" / "testset.jsonl")
    parser.add_argument("--kb-testset", type=Path, default=ROOT / "eval" / "kb_testset.jsonl")
    parser.add_argument("--report", type=Path, default=ROOT / "eval" / "report.html")
    args = parser.parse_args()
    results, metrics = run(args.testset)
    kb_rows, kb_metrics = run_kb(args.kb_testset)
    write_report(args.report, results, metrics, kb_rows, kb_metrics)
    print(json.dumps({"session": metrics, "knowledge": kb_metrics}, ensure_ascii=False))
    failed = metrics["passed"] != metrics["total"] or kb_metrics["recall_at_3"] < 0.95
    raise SystemExit(1 if failed else 0)
