from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from rag.indexer import build_snapshot


ROOT = Path(__file__).resolve().parents[1]

# 检索时过滤口语化虚词，避免“怎么/操作/流程”等泛词把政策条款带偏。
QUERY_STOPWORDS = {
    "怎么", "如何", "什么", "可以", "能否", "是否", "操作", "流程", "处理", "一下",
    "请问", "需要", "这个", "那个", "这款", "那款", "问题", "吗", "呢", "的", "了",
    "我", "想", "要", "呀", "啊", "呢", "么", "怎", "样", "多少", "少钱", "多久",
    "怎么样", "怎样", "么样", "啥", "如何", "怎么",
}


def tokenize(text: str) -> list[str]:
    """中英混合的轻量分词：中文同时保留二元词与单字，英文/数字按词切。"""
    tokens: list[str] = []
    for part in re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9]+", (text or "").lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", part):
            tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
            tokens.extend(part)
        else:
            tokens.append(part)
    return tokens


def query_terms(text: str) -> set[str]:
    text = (text or "").strip()
    bigrams = [token for token in tokenize(text) if len(token) >= 2]
    terms = {token for token in bigrams if token not in QUERY_STOPWORDS}
    # 单字查询、英文/数字查询保留，避免“退”“M”这类短 query 无法召回。
    if len(text) <= 2 or re.fullmatch(r"[a-zA-Z0-9]+", text):
        terms |= {token for token in tokenize(text) if token not in QUERY_STOPWORDS}
    return terms


class LocalRetriever:
    """BM25 召回 + 词法重排，对应设计文档中的“召回 top10 → 重排 top3”。

    不依赖 embedding 服务，保证没有 API Key、没有向量库时也能完整演示；
    对外数据结构保持与向量检索一致，后续可替换为 bge-m3 + FAISS/Milvus。
    """

    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self.documents = documents
        self.corpus = [
            f"{d.get('title', '')} {d.get('category', '')} {' '.join(d.get('keywords') or [])} {d.get('text', '')}"
            for d in documents
        ]
        self.tokens = [tokenize(text) for text in self.corpus]
        self.avgdl = sum(map(len, self.tokens)) / max(len(self.tokens), 1)
        self.df: dict[str, int] = {}
        for doc in self.tokens:
            for term in set(doc):
                self.df[term] = self.df.get(term, 0) + 1

    def search(
        self,
        query: str,
        limit: int = 3,
        threshold: float = 0.24,
        kb: str | None = None,
        doc_id: str | None = None,
        policy_type: str | None = None,
    ) -> list[dict[str, Any]]:
        terms = query_terms(query)
        if not terms or not self.documents:
            return []
        candidates: list[tuple[float, int, int]] = []
        total = len(self.documents)
        for index, doc_tokens in enumerate(self.tokens):
            document = self.documents[index]
            if kb and document.get("kb") != kb:
                continue
            if doc_id and str(document.get("doc_id")) != str(doc_id):
                continue
            if policy_type and document.get("policy_type") != policy_type:
                continue
            frequencies = {term: doc_tokens.count(term) for term in terms}
            matched = sum(1 for frequency in frequencies.values() if frequency)
            if not matched:
                continue
            score = 0.0
            for term, frequency in frequencies.items():
                if not frequency:
                    continue
                idf = math.log(1 + (total - self.df.get(term, 0) + 0.5) / (self.df.get(term, 0) + 0.5))
                score += idf * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * len(doc_tokens) / max(self.avgdl, 1)))
            candidates.append((score, index, matched))
        candidates.sort(reverse=True)
        candidates = candidates[: min(10, len(candidates))]
        if not candidates:
            return []
        max_score = candidates[0][0] or 1.0
        reranked: list[tuple[float, int]] = []
        for score, index, matched in candidates:
            document = self.documents[index]
            title_tokens = set(tokenize(document.get("title", "")))
            keyword_tokens = set(tokenize(" ".join(document.get("keywords") or [])))
            title_overlap = len(terms & title_tokens) / max(len(terms), 1)
            keyword_overlap = len(terms & keyword_tokens) / max(len(terms), 1)
            coverage = matched / max(len(terms), 1)
            suffix_bonus = 0.08 if any(
                len(term) >= 2 and document.get("title", "").endswith(term) for term in terms
            ) else 0.0
            final = (score / max_score) * 0.55 + title_overlap * 0.2 + keyword_overlap * 0.15 + coverage * 0.1 + suffix_bonus
            reranked.append((final, index))
        reranked.sort(reverse=True)
        best = reranked[0][0]
        if best < threshold:
            return []
        return [
            {**self.documents[index], "score": round(min(score, 1.0), 3)}
            for score, index in reranked[:limit]
        ]


class KnowledgeBase:
    """三个知识库的统一入口：商品 / 售后政策 / FAQ。"""

    def __init__(self) -> None:
        self.reload()

    def reload(self) -> None:
        self.snapshot = build_snapshot()
        self.chunks: list[dict[str, Any]] = self.snapshot["chunks"]
        self.retriever = LocalRetriever(self.chunks)

    @property
    def stats(self) -> dict[str, Any]:
        return {**self.snapshot["stats"], "indexed_at": self.snapshot["indexed_at"], "total_chunks": len(self.chunks)}

    def search(
        self,
        query: str,
        kb: str | None = None,
        limit: int = 3,
        threshold: float = 0.24,
        policy_type: str | None = None,
        doc_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.retriever.search(query, limit=limit, threshold=threshold, kb=kb, policy_type=policy_type, doc_id=doc_id)

    def search_product(self, query: str, limit: int = 3, threshold: float = 0.24, doc_id: str | None = None) -> list[dict[str, Any]]:
        return self.search(query, kb="product", limit=limit, threshold=threshold, doc_id=doc_id)

    def search_policy(self, query: str, limit: int = 2, threshold: float = 0.2, policy_type: str | None = None) -> list[dict[str, Any]]:
        return self.search(query, kb="policy", limit=limit, threshold=threshold, policy_type=policy_type)

    def search_faq(self, query: str, limit: int = 2, threshold: float = 0.26) -> list[dict[str, Any]]:
        return self.search(query, kb="faq", limit=limit, threshold=threshold)

    def chunks_for(self, doc_id: str) -> list[dict[str, Any]]:
        return [chunk for chunk in self.chunks if str(chunk.get("doc_id")) == str(doc_id)]

    def document(self, doc_id: str) -> dict[str, Any] | None:
        for collection in ("products", "policies", "faqs"):
            for item in self.snapshot[collection]:
                identifier = item.get("sku_id") or item.get("policy_id") or item.get("faq_id")
                if str(identifier) == str(doc_id):
                    return {"kind": collection, "item": item}
        return None

    def documents(self, kb: str, limit: int = 100) -> list[dict[str, Any]]:
        collection = {"product": "products", "policy": "policies", "faq": "faqs"}.get(kb)
        return self.snapshot.get(collection, [])[:limit] if collection else []


_KB: KnowledgeBase | None = None


def get_kb() -> KnowledgeBase:
    global _KB
    if _KB is None:
        _KB = KnowledgeBase()
    return _KB


def reload_kb() -> KnowledgeBase:
    global _KB
    _KB = KnowledgeBase()
    return _KB


def load_policies() -> LocalRetriever:
    """兼容旧调用：只加载政策条款的轻量检索器。"""
    return LocalRetriever([chunk for chunk in get_kb().chunks if chunk["kb"] == "policy"])
