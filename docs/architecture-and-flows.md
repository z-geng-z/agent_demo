# 系统架构与流程图

本目录保存当前版本的架构图、主流程、工单流程、坐席 Copilot 流程、RAG 流程与人工接管时序图。全部由 Mermaid 源文件生成，可修改 `.mmd` 后重新导出。

| 图 | 源文件 | 预览 |
|---|---|---|
| 系统架构图 | [architecture.mmd](architecture.mmd) | [SVG](architecture.svg) · [PNG](architecture.png) |
| 买家侧主流程图 | [chat-flow.mmd](chat-flow.mmd) | [SVG](chat-flow.svg) · [PNG](chat-flow.png) |
| 售后子流程图 | [aftersale-flow.mmd](aftersale-flow.mmd) | [SVG](aftersale-flow.svg) · [PNG](aftersale-flow.png) |
| 工单状态流程图 | [ticket-flow.mmd](ticket-flow.mmd) | [SVG](ticket-flow.svg) · [PNG](ticket-flow.png) |
| 坐席 Copilot 流程图 | [copilot-flow.mmd](copilot-flow.mmd) | [SVG](copilot-flow.svg) · [PNG](copilot-flow.png) |
| RAG 检索流程图 | [rag-flow.mmd](rag-flow.mmd) | [SVG](rag-flow.svg) · [PNG](rag-flow.png) |
| 人工接管时序图 | [handoff-sequence.mmd](handoff-sequence.mmd) | [SVG](handoff-sequence.svg) · [PNG](handoff-sequence.png) |

> 每一步的输入、输出和功能/实现说明见：[流程输入输出说明.md](流程输入输出说明.md)

---

## 一、系统架构图

![系统架构图](architecture.png)

当前系统分为五层：

1. **接入层**：买家聊天、客服工作台、知识运营。
2. **应用层**：FastAPI REST/SSE、消息持久化与脱敏、统计与评测。
3. **对话与辅助服务**：
   - 对话编排（预处理、意图识别、场景分流）
   - 猜你想问（候选、grounded 校验、去重、合规）
   - 坐席 Copilot（风险、推荐回复、推荐操作、质检）
   - 工单服务（状态机、SLA、分派、时间线、统计）
4. **能力层**：RAG 检索、业务工具、安全合规、LLM 适配。
5. **数据层**：SQLite 业务表 + 知识源 JSON。

---

## 二、买家侧主流程图

![买家侧主流程图](chat-flow.png)

主链路：

```text
用户消息（manual / suggestion_click / first_screen）
  → 会话模式（人工接管 / Agent）
  → 预处理（归一化、敏感词、情绪、指代消解）
  → 意图识别（规则 + LLM few-shot）
  → 售前 / 售后 / 工单 / 闲聊 / 投诉转人工
  → 合规校验
  → 猜你想问（条件满足才生成）
  → 持久化（source + meta + suggestions）
  → JSON / SSE
  → 点击建议回到起点（source=suggestion_click）
```

不展示建议的场景：追问槽位、转人工/排队、投诉/愤怒、低置信度、闲聊兜底、人工已接管。

---

## 三、售后子流程图

![售后子流程图](aftersale-flow.png)

订单号槽位 → 账号归属 → 订单/物流工具 → 状态建议 → 政策规则 → 金额争议 → 指引/转人工。

---

## 四、工单状态流程图

![工单状态流程图](ticket-flow.png)

核心状态：

```text
待处理 → 处理中 → 待客户回复 → 已解决 → 已关闭
```

支持接单/分派、公开回复/内部备注、解决、关闭、重开；SLA 到期进入超时预警；所有操作写工单事件时间线。

---

## 五、坐席 Copilot 流程图

![坐席 Copilot 流程图](copilot-flow.png)

```text
坐席打开 AI 辅助
  → 读取消息/客户/订单/物流/工单
  → 识别意图与情绪
  → 风险评估 + 事实核验 + 质检建议
  → 推荐回复（标准/安抚/简洁/补充）
  → 推荐操作（查订单/物流/政策、建单、转人工、结束接待）
  → 坐席采纳回复 / 执行只读操作 / 打开写操作
  → 发送或结束接待
  → 消息与工单事件留痕
```

---

## 六、RAG 检索流程图

![RAG 检索流程图](rag-flow.png)

```text
Query 改写
  → BM25 召回 top10
  → 词法重排 top3
  → 阈值判断（低于阈值拒答）
  → 拼装 SKU/policy_id/faq_id 上下文
  → LLM grounded 生成 / 本地模板
  → 合规校验 + 来源引用
  → 评测（Recall@3 / MRR）
```

知识规模：商品 50 SKU / 476 切片，政策 36 条 / 36 切片，FAQ 72 条 / 72 切片，共 584 切片。

---

## 七、人工接管时序图

![人工接管时序图](handoff-sequence.png)

触发：投诉/愤怒、主动转人工、RAG 连续两次低置信、工具连续失败、金额超过争议阈值。

接管后：坐席可查看历史、结构化摘要、订单/工单；人工回复时 Agent 静默；结束接待后关联工单解决，会话回到在线。

---

## 八、重新生成图片

```powershell
npx -y @mermaid-js/mermaid-cli -i docs/architecture.mmd -o docs/architecture.svg -b white --size 2600
npx -y @mermaid-js/mermaid-cli -i docs/architecture.mmd -o docs/architecture.png -b white --size 2600 -s 1.5
```

其他图替换文件名即可。
