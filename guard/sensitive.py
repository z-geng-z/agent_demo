from __future__ import annotations

import re
from dataclasses import dataclass


# 输入侧敏感词：只拦截明确违法/高风险诉求，正常投诉与情绪表达不拦截。
ILLEGAL = re.compile(r"代开发票|出售枪支|毒品交易|刷单返利|银行卡套现|洗钱|办假证")
ABUSE = re.compile(r"操你|傻逼|去死|狗东西")
SPAM = re.compile(r"(https?://|www\.)\S+|加微信.*(返利|代理)|兼职刷单", re.I)


@dataclass
class SensitiveResult:
    hit: bool
    category: str = ""
    matched: str = ""


def check(text: str) -> SensitiveResult:
    for category, pattern in (("illegal", ILLEGAL), ("abuse", ABUSE), ("spam", SPAM)):
        match = pattern.search(text or "")
        if match:
            return SensitiveResult(True, category, match.group(0))
    return SensitiveResult(False)
