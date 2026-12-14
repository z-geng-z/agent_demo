from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE_DIR = ROOT / "knowledge"

# 设计文档 §6：商品详情按语义段落切 300~500 字、重叠 50；
# 参数表按字段切；政策按条款切；FAQ 一问一答一整条。
CHUNK_SIZE = 380
CHUNK_OVERLAP = 50

SOURCE_LABELS = {
    "product": "商品知识库",
    "policy": "售后政策库",
    "faq": "FAQ 知识库",
}


def split_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """按中文句末标点聚合切分，保证段落语义完整并保留上下文重叠。"""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return []
    if len(text) <= size:
        return [text]
    sentences = [part for part in re.split(r"(?<=[。！？；])", text) if part]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if current and len(current) + len(sentence) > size:
            chunks.append(current.strip())
            current = current[-overlap:] if overlap else ""
        current += sentence
    if current.strip():
        chunks.append(current.strip())
    return chunks


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _product_chunks(product: dict[str, Any]) -> list[dict[str, Any]]:
    sku = product["sku_id"]
    title = product["title"]
    category = product.get("category", "")
    keywords = product.get("keywords", [])
    base = {
        "kb": "product",
        "doc_id": str(sku),
        "sku_id": sku,
        "title": title,
        "category": category,
        "keywords": keywords,
    }
    chunks: list[dict[str, Any]] = []
    detail = _clean(product.get("detail", ""))
    for index, piece in enumerate(split_text(f"{title}。{detail}")):
        chunks.append({
            **base,
            "chunk_id": f"sku-{sku}-detail-{index}",
            "chunk_type": "detail",
            "text": piece,
            "title": f"{title} · 商品详情",
            "source": f"{SOURCE_LABELS['product']} · SKU {sku}",
        })
    for key, value in (product.get("specs") or {}).items():
        chunks.append({
            **base,
            "chunk_id": f"sku-{sku}-spec-{key}",
            "chunk_type": "spec",
            "text": f"{title} 参数 · {key}：{_clean(value)}",
            "title": f"{title} · 规格参数",
            "source": f"{SOURCE_LABELS['product']} · SKU {sku}",
            "keywords": [*keywords, key],
        })
    for size_name, size_text in (product.get("size_chart") or {}).items():
        chunks.append({
            **base,
            "chunk_id": f"sku-{sku}-size-{size_name}",
            "chunk_type": "size",
            "text": f"{title} 尺码表 · {size_name}：{_clean(size_text)}",
            "title": f"{title} · 尺码表",
            "source": f"{SOURCE_LABELS['product']} · SKU {sku}",
            "keywords": [*keywords, "尺码", "尺码表", size_name],
        })
    for index, faq in enumerate(product.get("faqs") or []):
        question, answer = _clean(faq.get("q", "")), _clean(faq.get("a", ""))
        chunks.append({
            **base,
            "chunk_id": f"sku-{sku}-faq-{index}",
            "chunk_type": "sku_faq",
            "text": f"{title} 常见问题：{question}\n答：{answer}",
            "title": f"{title} · 常见问题",
            "source": f"{SOURCE_LABELS['product']} · SKU {sku} · FAQ",
            "keywords": [*keywords, "常见问题", "问答"],
        })
    return chunks


def _policy_chunks(policy: dict[str, Any]) -> list[dict[str, Any]]:
    policy_id = policy["policy_id"]
    title = policy.get("title", "")
    text = _clean(policy.get("text", ""))
    return [{
        "kb": "policy",
        "doc_id": policy_id,
        "policy_id": policy_id,
        "policy_type": policy.get("policy_type", ""),
        "category": policy.get("category", ""),
        "title": title,
        "keywords": policy.get("keywords", []),
        "chunk_id": f"{policy_id}-clause-0",
        "chunk_type": "policy_clause",
        "text": f"{policy_id} {title}：{text}",
        "source": f"{SOURCE_LABELS['policy']} · {policy_id}",
    }]


def _faq_chunks(faq: dict[str, Any]) -> list[dict[str, Any]]:
    faq_id = faq["faq_id"]
    question, answer = _clean(faq.get("question", "")), _clean(faq.get("answer", ""))
    return [{
        "kb": "faq",
        "doc_id": faq_id,
        "faq_id": faq_id,
        "category": faq.get("category", ""),
        "title": question,
        "keywords": faq.get("keywords", []),
        "chunk_id": f"{faq_id}-qa-0",
        "chunk_type": "faq",
        "text": f"问：{question}\n答：{answer}",
        "source": f"{SOURCE_LABELS['faq']} · {faq_id}",
    }]


def load_json(name: str, directory: Path = KNOWLEDGE_DIR) -> list[dict[str, Any]]:
    path = directory / name
    return json.loads(path.read_text(encoding="utf-8"))


def build_chunks(directory: Path = KNOWLEDGE_DIR) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    for product in load_json("products.json", directory):
        chunks.extend(_product_chunks(product))
    for policy in load_json("policies.json", directory):
        chunks.extend(_policy_chunks(policy))
    for faq in load_json("faq.json", directory):
        chunks.extend(_faq_chunks(faq))
    return chunks


def build_snapshot(directory: Path = KNOWLEDGE_DIR) -> dict[str, Any]:
    products = load_json("products.json", directory)
    policies = load_json("policies.json", directory)
    faqs = load_json("faq.json", directory)
    chunks = build_chunks(directory)
    return {
        "chunks": chunks,
        "products": products,
        "policies": policies,
        "faqs": faqs,
        "stats": {
            "product": {"docs": len(products), "chunks": sum(c["kb"] == "product" for c in chunks)},
            "policy": {"docs": len(policies), "chunks": sum(c["kb"] == "policy" for c in chunks)},
            "faq": {"docs": len(faqs), "chunks": sum(c["kb"] == "faq" for c in chunks)},
        },
        "indexed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
