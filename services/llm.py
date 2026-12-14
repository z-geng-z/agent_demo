from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any


INTENTS = {"presale", "aftersale", "ticket", "chitchat", "complaint"}
SENTIMENTS = {"normal", "negative", "angry"}

FEW_SHOT = [
    ("这个羽绒服保暖吗", "presale", "normal"),
    ("保温杯容量多大，有优惠吗", "presale", "normal"),
    ("订单 SG20261120001 到哪了", "aftersale", "normal"),
    ("我昨天买的鞋想退货，怎么操作", "aftersale", "negative"),
    ("帮我创建一张物流问题的工单", "ticket", "normal"),
    ("我的工单处理到哪一步了", "ticket", "normal"),
    ("你们太差了，我要投诉！", "complaint", "angry"),
    ("转人工", "complaint", "angry"),
    ("你好呀", "chitchat", "normal"),
    ("刚才那款还有 M 码吗", "presale", "normal"),
]


def _config() -> tuple[str, str, str] | None:
    key = os.getenv("LLM_API_KEY", "").strip()
    if not key:
        return None
    base = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "deepseek-chat")
    return base, key, model


def available() -> bool:
    return _config() is not None


def chat(messages: list[dict[str, str]], max_tokens: int = 256) -> str | None:
    config = _config()
    if not config:
        return None
    base, key, model = config
    payload = json.dumps({"model": model, "messages": messages, "temperature": 0.1, "max_tokens": max_tokens}).encode()
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=payload,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "8"))) as response:
            data: dict[str, Any] = json.loads(response.read())
        return data["choices"][0]["message"]["content"].strip()
    except (OSError, ValueError, KeyError, IndexError, urllib.error.URLError):
        return None


def _few_shot_block() -> str:
    return "\n".join(
        f'用户：{text}\n输出：{json.dumps({"intent": intent, "sentiment": sentiment}, ensure_ascii=False)}'
        for text, intent, sentiment in FEW_SHOT
    )


def classify_full(
    message: str,
    fallback_intent: str,
    fallback_sentiment: str,
    history: list[str] | None = None,
) -> tuple[str, str]:
    """LLM few-shot 意图识别，失败时回退规则结果；解析失败重试 1 次。"""
    if fallback_sentiment == "urgent" and not available():
        return fallback_intent, fallback_sentiment
    system = (
        "你是电商客服系统的意图分类器。结合最近对话判断当前用户消息的意图与情绪。\n"
        "intent 只能是 presale(售前商品咨询)、aftersale(订单/物流/退换/发票)、"
        "ticket(工单创建或进度)、complaint(投诉或要求人工)、chitchat(其他)。\n"
        "sentiment 只能是 normal、negative、angry；明确投诉、辱骂、要求转人工时用 angry。\n"
        "只输出 JSON，不要解释：{\"intent\":\"...\",\"sentiment\":\"...\"}\n\n"
        f"示例：\n{_few_shot_block()}"
    )
    context = "最近对话：\n" + "\n".join(history[-4:]) if history else "没有更早的对话。"
    for attempt in range(2):
        raw = chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": f"{context}\n\n当前用户消息：{message}"},
            ],
            90,
        )
        if not raw:
            continue
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            continue
        try:
            result = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        intent, sentiment = result.get("intent"), result.get("sentiment")
        if intent in INTENTS and sentiment in SENTIMENTS:
            if intent == "complaint" or sentiment == "angry":
                return "complaint", "urgent"
            return intent, "urgent" if sentiment == "negative" else sentiment
    return fallback_intent, fallback_sentiment


def classify(message: str, fallback: tuple[str, str]) -> tuple[str, str]:
    """兼容旧接口。"""
    return classify_full(message, fallback[0], fallback[1])


def grounded_answer(question: str, context: str) -> str | None:
    return chat(
        [
            {
                "role": "system",
                "content": (
                    "你是拾光商城官方客服小助手。只依据给定资料回答，不得推断资料外的参数、金额、"
                    "承诺或政策；资料不足时明确说不确定并建议转人工。金额、时效必须来自资料原文。"
                    "中文口语化，最多 150 字，保留来源引用。禁止使用“赔偿、保证退款、肯定退款、百分百”等越界话术。"
                ),
            },
            {"role": "user", "content": f"用户问题：{question}\n\n可信资料：\n{context}"},
        ],
        240,
    )
