# 知识库说明

本目录是 RAG 的**原始知识源**，应用启动时由 `rag/indexer.py` 切分为检索切片，`rag/retriever.py` 建立 BM25 索引并完成“召回 top10 → 重排 top3 → 阈值拒答”。

## 1. 目录与内容

| 文件 | 内容 | 规模 | 切分策略 |
|---|---|---|---|
| `products.json` | 商品详情、规格参数、尺码表、单 SKU 常见问题 | 50 个 SKU / 476 个切片 | 详情按语义段落切（380 字、重叠 50）；参数按字段切；尺码按码数切；单 SKU FAQ 一问答一条 |
| `policies.json` | 退换货、退款、运费、发货、发票、物流、会员、服务条款 | 36 条政策 / 36 个切片 | 按条款切分，每条带 `policy_id` 便于引用溯源 |
| `faq.json` | 售前商品、尺码、订单、物流、退换、发票、会员优惠 | 72 条 FAQ / 72 个切片 | 一问一答整条召回 |

## 2. 数据结构

### 商品 `products.json`

```json
{
  "sku_id": 21001,
  "title": "云感轻羽羽绒服",
  "category": "服饰",
  "brand": "拾光自有",
  "price": 699,
  "stock": 28,
  "status": 1,
  "keywords": ["羽绒服", "外套", "保暖"],
  "detail": "充绒量 90g，含绒量 90%……",
  "specs": {"充绒量": "90g", "含绒量": "90%"},
  "size_chart": {"S": "胸围 104cm，建议 45-52kg"},
  "faqs": [{"q": "羽绒服保暖吗？", "a": "适合 0 至 10℃……"}]
}
```

`sku_id` 同时作为商品表主键。`initialize()` 启动时会把该文件同步到 SQLite `products` 表，保证演示库与知识库同源。

### 政策 `policies.json`

```json
{
  "policy_id": "POL-RET-001",
  "policy_type": "return",
  "category": "退换货",
  "title": "七天无理由退货",
  "effective_at": "2026-01-01",
  "keywords": ["退货", "七天", "无理由"],
  "text": "商品自签收次日起七日内……"
}
```

### FAQ `faq.json`

```json
{
  "faq_id": "FAQ-052",
  "category": "退换",
  "question": "退款多久到账？",
  "answer": "审核通过后按原支付渠道退回……",
  "keywords": ["退款", "到账", "多久"]
}
```

## 3. 检索链路

1. **query 改写**：`agents/preprocess.py` 结合会话历史补全“这个订单 / 这款”等指代。
2. **召回**：BM25 取 top10；中文二元词 + 英文/数字分词，过滤“怎么 / 操作 / 多少”等口语虚词。
3. **重排**：标题命中、关键词命中、覆盖率、标题后缀匹配加权，取 top3。
4. **置信度**：低于阈值不进入生成，直接拒答或引导转人工，避免编造。
5. **溯源**：商品回答带 `SKU` 与“商品知识库”来源；政策回答带 `policy_id`；FAQ 带 `faq_id`。

> 当前实现是**零依赖本地检索**，保证没有 API Key、没有向量库也能完整演示。替换为 `bge-m3 + FAISS/Milvus + bge-reranker` 时，只需保持 `LocalRetriever.search()` 的返回结构不变。

## 4. API 与工作台

| 接口 | 说明 |
|---|---|
| `GET /api/knowledge/overview` | 三类知识库文档数、切片数、商品分类、索引时间 |
| `GET /api/knowledge/search?q=&kb=&limit=` | 知识库检索，返回来源、切片、分数 |
| `GET /api/knowledge/documents?kb=` | 按库列出条目 |
| `GET /api/knowledge/documents/{doc_id}` | 单条详情（SKU / policy_id / faq_id） |
| `POST /api/knowledge/reload` | 重新读取源文件并建索引 |

工作台左侧「▧ 知识库」按钮打开检索面板，可切换三类知识库、查看条目详情与命中分数。

## 5. 评测

`eval/kb_testset.jsonl` 含 46 条检索用例（商品 31 / 政策 8 / FAQ 7），运行：

```powershell
python eval/run_eval.py
```

报告写入 `eval/report.html`，包含 Recall@3、MRR 和未命中明细。当前本地检索在测试集上 Recall@3 = 100%。

## 6. 新增知识

- 新增商品：在 `products.json` 追加对象，保证 `sku_id` 唯一；重启后自动同步商品表。
- 新增政策：使用 `POL-<类目>-<序号>` 编号，`policy_type` 限定为 `return/refund/shipping/invoice/logistics/member/service`。
- 新增 FAQ：使用 `FAQ-<序号>` 编号，一问一答尽量独立成条。
- 调用 `POST /api/knowledge/reload` 可热更新，无需重启服务。
