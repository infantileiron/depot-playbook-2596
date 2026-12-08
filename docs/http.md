# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 查询答复形态

- `cited`：单话题命中，items 带脱敏原文与出处。
- `clarify`：问句话题不明（例如裸问“延误”），需补充取件、归还或验收情形，不会回退到通用预约说明。
- `abstain`：无足够依据，或复合问句涉及当前角色不可见的条款；不返回任何不可见段落的正文或出处。
- `guided`：当前问句同时命中两个现行条款（如“归还 破损 超时”同时涉及超时归还与验收点交）。
  metadata.guidance 按固定先后给出步骤，每步含 action、item_id、quote 与 citation，metadata.reply 是可直接转述给借用人的下一步；
  同一次答复的建议、引文和 snapshot 全部来自响应声明的同一个完整 generation。

## 发布快照缓存

release_documents 按 generation 不可变，服务在进程内按 generation 缓存校验过的整版快照和评分索引，最多保留 8 代。
缓存未命中时仍重算 SHA-256 校验和，损坏检测与逐次校验等价；扩馆只追加新 generation 并原子切换 live，
未完成而回滚的导入不产生 release，查询继续使用上一完整发布。24 并发、2000 段下查询 p95 预算为 300 毫秒。
