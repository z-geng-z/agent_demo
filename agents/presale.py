from __future__ import annotations

import re
import sqlite3
from typing import Any

from agents.preprocess import PreprocessResult
from agents.result import AgentReply, Citation
from rag.retriever import get_kb
from services.llm import grounded_answer


PRODUCT_MIN_SCORE = 0.30


def _citation(chunk: dict[str, Any]) -> Citation:
    return Citation(
        kind=chunk["kb"],
        doc_id=str(chunk["doc_id"]),
        title=chunk.get("title", ""),
        source=chunk.get("source", ""),
        score=float(chunk.get("score", 0)),
        snippet=chunk.get("text", "")[:180],
    )


def _product_sku(results: list[dict[str, Any]], slots: dict[str, Any]) -> int | None:
    if slots.get("sku_id"):
        return int(slots["sku_id"])
    scores: dict[int, float] = {}
    for item in results:
        sku = item.get("sku_id")
        scores[sku] = scores.get(sku, 0) + float(item.get("score", 0))
    return max(scores, key=scores.get) if scores else None


def _local_answer(product: dict[str, Any], chunks: list[dict[str, Any]], message: str) -> str:
    title = product["title"]
    parts: list[str] = []
    specs = product.get("specs") or {}
    if re.search(r"多少钱|价格|售价|优惠|活动|折扣", message):
        parts.append(f"{title} 当前页面价 ¥{product['price']:g}，库存 {product['stock']} 件。")
        if re.search(r"优惠|活动|折扣|券", message):
            parts.append("是否有额外优惠以商品页和结算页显示为准，客服无法手动改价。")
    if re.search(r"尺码|码数|身高|体重|多大码|选码|多高|斤", message):
        size_chart = product.get("size_chart") or {}
        if size_chart:
            parts.append("尺码参考：" + "；".join(f"{name} {text}" for name, text in list(size_chart.items())[:4]))
        else:
            parts.append("该商品为均码/统一规格，具体适用范围可参考商品详情页。")
    if re.search(r"材质|面料|成分|填充|内胆|鞋面|中底|面料|克重", message):
        keys = [key for key in specs if re.search(r"材质|面料|成分|填充|内胆|鞋面|中底|克重", key)]
        if keys:
            parts.append("参数：" + "；".join(f"{key} {specs[key]}" for key in keys) + "。")
    if re.search(r"容量|尺寸|重量|多厚|多高|多大|续航|保温|防水|透气|含量|净含量", message):
        keys = [key for key in specs if re.search(r"容量|尺寸|重量|厚度|高度|续航|保温|防水|透气|含量|口径", key)]
        if keys:
            parts.append("参数：" + "；".join(f"{key} {specs[key]}" for key in keys) + "。")
    if not parts:
        top = chunks[0]
        text = top["text"]
        text = re.sub(rf"^{re.escape(title)}[。·]?", "", text).strip()
        parts.append(text)
    answer = " ".join(dict.fromkeys(parts))
    return f"{answer}\n来源：商品知识库 · SKU {product['sku_id']}（{title}）"


def answer_presale(db: sqlite3.Connection, session: sqlite3.Row, pre: PreprocessResult) -> AgentReply:
    kb = get_kb()
    query = pre.rag_query
    results = kb.search_product(query, limit=6, threshold=0.22)
    if pre.slots.get("sku_id"):
        by_sku = kb.search_product(query or "商品", limit=6, threshold=0.0, doc_id=str(pre.slots["sku_id"]))
        if by_sku:
            results = by_sku + results
    sku = _product_sku(results, pre.slots)
    if sku is None:
        # 只有明确在问“怎么用/怎么洗/能否”等通用问题时才回退 FAQ，
        # 避免把“量子滑板多少钱”这类知识库外商品硬套到无关 FAQ。
        faq_intent = re.search(r"怎么|如何|能不能|可以|能不能|清洗|保养|使用|搭配|区别|存放|注意", pre.message)
        faq = kb.search_faq(query, limit=2, threshold=0.5) if faq_intent else []
        if faq:
            top = faq[0]
            return AgentReply(
                reply=f"{top['text']}\n来源：{top['source']}",
                intent="presale",
                tools=["search_faq_kb"],
                citations=[_citation(top)],
                confidence="medium",
                slots=pre.slots,
            )
        return AgentReply(
            reply="我暂时没找到足够准确的商品资料，不想给您不确定的答案。您可以告诉我商品名称或款号，我再帮您核实；也可以为您转接人工客服。",
            intent="presale",
            tools=["search_product_kb"],
            confidence="low",
            slots=pre.slots,
        )

    document = kb.document(str(sku))
    if not document:
        return AgentReply(
            reply="我暂时没有查到这款商品的完整资料，建议您提供商品名称或款号，我帮您进一步核实。",
            intent="presale",
            tools=["search_product_kb"],
            confidence="low",
            slots=pre.slots,
        )
    product = document["item"]
    candidates = [item for item in results if str(item.get("doc_id")) == str(sku)]
    if len(candidates) < 2:
        candidates += kb.search_product(query or product["title"], limit=4, threshold=0.0, doc_id=str(sku))
    if not candidates:
        candidates = [{**item, "score": 0.35} for item in kb.chunks_for(str(sku))]
    seen: set[str] = set()
    chunks: list[dict[str, Any]] = []
    for item in candidates:
        if item["chunk_id"] not in seen:
            seen.add(item["chunk_id"])
            chunks.append(item)
    chunks.sort(key=lambda item: item.get("score", 0), reverse=True)
    chunks = chunks[:3]
    best_score = chunks[0].get("score", 0) if chunks else 0
    if best_score < PRODUCT_MIN_SCORE:
        return AgentReply(
            reply="这款商品我找到了相近资料，但不确定是否能准确回答您的问题。为避免误导，建议您补充具体想了解的参数，或转人工核实。",
            intent="presale",
            tools=["search_product_kb"],
            citations=[_citation(chunks[0])] if chunks else [],
            confidence="low",
            slots=pre.slots,
        )

    context_lines = [f"{product['title']}（SKU {product['sku_id']}，售价 ¥{product['price']:g}，库存 {product['stock']} 件）"]
    for item in chunks:
        context_lines.append(f"- [{item['source']}] {item['text']}")
    context = "\n".join(context_lines)
    answer = grounded_answer(pre.message, context)
    if not answer:
        answer = _local_answer(product, chunks, pre.message)
    elif "来源" not in answer:
        answer += f"\n来源：商品知识库 · SKU {product['sku_id']}（{product['title']}）"
    confidence = "high" if best_score >= 0.5 else "medium" if best_score >= PRODUCT_MIN_SCORE else "low"
    citations = [_citation(item) for item in chunks]
    return AgentReply(
        reply=answer,
        intent="presale",
        tools=["search_product_kb"],
        citations=citations,
        confidence=confidence,
        slots=pre.slots,
    )
