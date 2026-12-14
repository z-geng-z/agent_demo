from __future__ import annotations

import re
from typing import Any


ANGRY = re.compile(r"气死|愤怒|火大|太差|垃圾|骗子|骗人|欺诈|恶心|无语|曝光|差评|你们怎么回事|什么破|忍无可忍")
NEGATIVE = re.compile(r"失望|不满意|不行|有问题|破损|瑕疵|坏|慢|迟迟|催|等了两天|投诉|举报|退款|退货")
COMPLAINT = re.compile(r"投诉|举报|曝光|欺诈|差评|太差|垃圾|骗子|骗人|气死|愤怒|火大|恶心|无语|忍无可忍")
HUMAN = re.compile(r"转.{0,3}人工|人工客服|找人工|要人工|真人|人工")
TICKET = re.compile(r"工单|处理到哪|处理进度|进度怎么样|催一下|催单|反馈给|登记问题")
AFTERSALE = re.compile(
    r"订单|物流|快递|发货|收货|签收|到货|退款|退货|换货|退换|售后|运费|邮费|价保|发票|"
    r"丢件|破损|漏发|错发|少发|未收到|没收到|取消订单|改地址|收货地址|寄回|专票|"
    r"超时|质量|瑕疵|退款到账|催发货|催办"
)
PRESALE = re.compile(
    r"价格|多少钱|材质|面料|尺寸|尺码|规格|参数|库存|有货|缺货|优惠|活动|折扣|券|"
    r"颜色|款式|适合|保暖|防水|透气|容量|重量|保质期|成分|怎么选|推荐|"
    r"商品|衣服|羽绒服|冲锋衣|针织衫|裤子|家居服|帆布包|腰带|帽|跑鞋|徒步鞋|训练裤|T恤|瑜伽垫|"
    r"露营|咖啡壶|蜡烛|加湿器|四件套|盖毯|枕头|夏凉被|洁面|精华|口红|化妆刷|保温杯|焖烧杯|双肩包|香薰"
)


def detect_intent(text: str) -> tuple[str, str]:
    """轻量规则意图识别，作为 LLM 不可用时的确定性兜底。"""
    text = text or ""
    sentiment = "urgent" if ANGRY.search(text) else "negative" if NEGATIVE.search(text) else "normal"
    if COMPLAINT.search(text) or HUMAN.search(text):
        return "complaint", "urgent"
    if TICKET.search(text):
        return "ticket", sentiment
    if AFTERSALE.search(text):
        return "aftersale", sentiment
    if PRESALE.search(text):
        return "presale", sentiment
    return "chitchat", sentiment


def extract_slots(text: str) -> dict[str, Any]:
    slots: dict[str, Any] = {}
    order = re.search(r"SG\d{11}", text or "", re.I)
    if order:
        slots["order_id"] = order.group(0).upper()
    ticket = re.search(r"TK-?(\d{1,8})", text or "", re.I)
    if ticket:
        slots["ticket_id"] = int(ticket.group(1))
    sku = re.search(r"(?<!\d)(210\d{2})(?!\d)", text or "")
    if sku:
        slots["sku_id"] = int(sku.group(1))
    if re.search(r"退|退款|退货", text or ""):
        slots["issue_type"] = "refund"
    elif re.search(r"换|换货", text or ""):
        slots["issue_type"] = "exchange"
    elif re.search(r"物流|快递|发货|到货|签收", text or ""):
        slots["issue_type"] = "logistics"
    elif re.search(r"质量|破损|瑕疵|坏", text or ""):
        slots["issue_type"] = "quality"
    elif re.search(r"发票", text or ""):
        slots["issue_type"] = "invoice"
    if HUMAN.search(text or ""):
        slots["ask_human"] = True
    return slots
