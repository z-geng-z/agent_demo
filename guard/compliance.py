from __future__ import annotations

import re


# 硬拦截：直接构成越界承诺/结果担保，必须转人工复核。
HARD_FORBIDDEN = re.compile(
    r"赔偿|保证退款|肯定退款|一定退款|无条件退款|包退包换|百分百(?:退款|解决|有效)|投诉无门|我(?:保证|承诺)退款"
)
# 软约束：极限词可改写为合规表述，避免误伤正常解释。
SOFT_REWRITE = {
    "肯定": "通常",
    "绝对": "一般",
    "保证": "按平台规则处理",
    "承诺": "说明",
    "一定能": "有望",
    "百分百": "较大概率",
}
SOFT_FORBIDDEN = re.compile("|".join(SOFT_REWRITE))


def check(reply: str) -> tuple[str, bool, bool]:
    """返回 (最终话术, 是否硬拦截, 是否发生改写)。"""
    if HARD_FORBIDDEN.search(reply):
        return "我目前无法确认该处理结果，已为您转接人工客服进一步核实。", True, False
    rewritten = SOFT_FORBIDDEN.sub(lambda match: SOFT_REWRITE[match.group(0)], reply)
    return rewritten, False, rewritten != reply


def enforce_compliance(reply: str) -> tuple[str, bool]:
    """兼容旧接口：返回 (话术, 是否拦截)。"""
    final, blocked, _ = check(reply)
    return final, blocked
