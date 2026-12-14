from __future__ import annotations

import re


PHONE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
ID_CARD = re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")
BANK_CARD = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")


def mask(text: str) -> str:
    """日志与展示脱敏：手机号、身份证、银行卡只保留首尾。"""
    if not text:
        return text
    text = PHONE.sub(r"\1****\3", text)
    text = ID_CARD.sub(r"\1********\2", text)
    text = BANK_CARD.sub(r"\1********\2", text)
    return text
