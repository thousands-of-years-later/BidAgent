# Docker Elasticsearch 接入设计

## 设计方案

Docker Compose 新增 `elasticsearch` 单节点服务，使用固定版本的官方镜像、独立命名卷 `elasticsearch_data`、HTTP 端口映射和集群健康检查。服务与 PostgreSQL、MinIO、Redis 一样使用 `pull_policy: never`，因此镜像由开发人员在启动前手动拉取或导入。配置集中在 `.env`：镜像标签、宿主机端口、应用访问地址、JVM 堆内存和健康检查参数均可调整。

该服务仅面向本地开发，设置 `discovery.type=single-node`，并关闭 Elasticsearch 安全认证，便于后续应用侧接入 `http://localhost:9200`。生产环境不得复用此安全设置，必须部署 TLS、身份认证、节点发现和资源限制。

## 运行逻辑流程

1. 开发人员按 `.env.example` 配置 Elasticsearch 参数，并手动获得指定镜像。
2. `docker compose up -d elasticsearch` 创建或挂载 `elasticsearch_data`，以单节点模式启动 Elasticsearch。
3. Elasticsearch 启动完成后，Docker 将 `ELASTICSEARCH_HEALTHCHECK_TIMEOUT_SECONDS` 注入容器；健康检查调用 `/_cluster/health`，仅在集群状态为 `yellow` 或 `green` 时将容器标记为健康。
4. 后续应用侧需要建立索引、写入向量或查询时，应通过环境配置的 HTTP 地址访问该服务；索引数据在容器重建后由命名卷保留。

# 阿里云远程 Embedding 接入设计

## 设计方案

远程向量服务使用阿里云百炼 OpenAI 兼容接口，模型契约固定为 `text-embedding-v4`、向量维度固定为 1024。运行时通过 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、模型、批量上限、超时和有界重试参数完成配置；Base URL 与 API Key 必须同时存在，API Key 使用 `SecretStr` 保存且不得进入日志、异常或提交内容。未配置远程服务时，现有应用仍可启动，但构造 Embedding 客户端会明确失败。

应用层仅依赖 `EmbeddingClient.embed_texts` 端口。基础设施实现直接复用 `httpx` 调用 `{base_url}/embeddings`，每次最多提交 10 条非空文本，请求显式携带 `dimensions=1024` 与 `encoding_format=float`。客户端只对传输错误、HTTP 429 和 500、502、503、504 执行指数退避重试；鉴权错误、参数错误和响应契约错误不重试。成功响应必须与输入数量一致，索引必须完整且唯一，每个向量必须恰含 1024 个有限数值，最终按响应索引恢复输入顺序。

数据库迁移 `20260810_08` 将类别及产品语义文本的模型检查约束切换为 `text-embedding-v4`。模型变化后旧 Elasticsearch 向量不能继续视为有效：类别向量元数据被删除且类别状态改为 `DIRTY`；产品语义文本保留源文本、来源证据和哈希，将模型更新为新值并清空错误码、完成时间，产品及语义块统一回到 `DIRTY`。降级时同样保持向量失效，只恢复旧模型约束，不伪造已重建状态。

## 运行逻辑流程

1. 部署人员在未跟踪的 `.env` 中把 `<WorkspaceId>` 替换为北京地域业务空间 ID，并写入对应地域的 API Key；配置加载时校验地址、密钥、固定模型、维度、批量大小、超时和重试边界。
2. 调用方通过统一构造函数从 `Settings` 创建 `AliyunEmbeddingClient`；缺失远程地址或密钥时在发起网络请求前失败。
3. `embed_texts` 校验批次非空、每条文本非空且数量不超过配置上限，然后构造 OpenAI 兼容请求并设置显式超时。
4. 遇到可重试错误时按配置进行有上限指数退避；遇到不可重试 HTTP 错误时立即向上游抛出，不记录密钥或原始文本。
5. 成功响应经过 JSON、数量、索引、维度和数值有限性校验，再按输入顺序返回不可变向量元组；响应冲突或缺失保持错误状态，不猜测结果。
6. 部署数据库迁移后，所有旧模型向量记录保持 `DIRTY`，必须由后续独立的 Elasticsearch 重建流程生成新向量并完成一致性写回后才能恢复 `READY`。

# 类别与 Product 混合检索向量存储设计

## 设计方案

PostgreSQL 继续作为类别、Product、语义原文、来源证据和同步状态的权威数据源，Elasticsearch 只保存可重建的全文与向量检索投影。投影拆分为两个版本化物理索引：`bid-agent-category-vectors-v1` 和 `bid-agent-product-vectors-v1`，应用分别通过 read/write alias 访问，后续映射升级可以建立新版本索引、重建数据并原子切换别名。两个索引均使用 `dynamic: strict`，中文原文字段采用 `ik_max_word` 建索引、`ik_smart` 查询，向量字段固定为 1024 维、cosine 相似度和 `int8_hnsw`，因此同一文档可以同时参与 BM25 与 kNN，后续检索层可在两路召回后执行融合排序。

类别不是只生成一个模糊的总向量，而是按 `IDENTITY`、`PURPOSE`、`FUNCTION`、`TECHNOLOGY`、`SCENARIO`、`FULL_PROFILE` 六个语义面生成六个稳定文档。文档 ID 由类别 ID 和语义面确定，`source_text` 保存实际送入 Embedding 的完整原文，同时保留类别名称、关键词、搜索增强词、层级、状态、原文 SHA-256、模型、维度、同步代次和向量。这样既能按具体意图做精细向量召回，也能直接在相同原文上执行全文检索和结果解释。

Product 每个语义块对应一个稳定 Elasticsearch 文档，文档 ID 由 Product ID 和连续序号确定。`semantic_text` 原样保存实际向量化文本，`source_refs` 原样保存块 ID、JSON Pointer、物理页码和表格定位；同时保存产品名称、型号、类别、来源文档、状态、原文 SHA-256、模型、维度、同步代次和向量。PostgreSQL 的 `product_semantic_texts` 仍保留相同的原文、证据和哈希，能够审计 ES 投影是否可由当前权威数据确定性重建。

迁移 `20260810_09` 为类别和 Product 语义块增加 `embedding_generation`、`embedding_lease_owner`、`embedding_lease_until`。源数据或来源证据改变时，事务内递增代次、清空旧租约并恢复 `DIRTY`；Worker 通过 `FOR UPDATE SKIP LOCKED` 短事务领取任务，远程调用不占用数据库事务。Elasticsearch Bulk 使用稳定文档 ID、`external_gte` 外部版本和当前代次写入，旧 Worker 即使延迟返回也不能覆盖新代次结果；数据库写回还必须同时匹配 owner、generation，Product 额外匹配 source hash，防止过期任务错误写成 `READY`。

类别停用时不再调用 Embedding，而是以当前高代次覆盖六个稳定文档并设置 `is_active=false`，随后删除 PostgreSQL 中失效的类别向量元数据并标记 `NOT_APPLICABLE`。可重试的网络、限流或服务不可用错误只释放租约并保持 `DIRTY`；不可重试的响应契约或单条写入错误标记 `FAILED`。Product Bulk 对每个语义块独立写回成功、可重试失败或永久失败，产品表的 embedding 状态由全部语义块状态聚合。未来混合检索应只使用活动类别，并将 PostgreSQL 当前状态与代次作为最终有效性依据，避免把外部系统的短暂部分写入视为权威事实。

## 运行逻辑流程

1. 运行迁移后，已有旧模型投影保持 `DIRTY`；新建 ACTIVE 类别和新建 Product 语义块从代次 1 开始等待同步。类别或语义块被修改时，在同一个 PostgreSQL 事务中递增代次并清除旧完成状态、错误和租约。
2. 独立 `embedding_worker` 启动后先调用 `ensure_indices`。若版本化索引不存在，则创建严格映射和 read/write alias；若索引已存在，则核对动态映射策略、向量类型、维度和相似度，不兼容时立即停止写入。
3. Worker 在类别和 Product 队列之间公平轮转。领取类别时锁定一个最早且租约为空或过期的 `DIRTY` 记录；领取 Product 时按配置批量上限锁定一批语义块。事务仅写入 owner 和 lease deadline，提交后才开始远程操作。
4. 处理 ACTIVE 类别时，领域函数从当前名称、定义和人工特征确定性生成六份原文；Worker 一次批量请求远程 Embedding，严格核对返回数量和每个 1024 维向量，再组装六个同时包含原文和向量的 ES 文档。处理非 ACTIVE 类别时直接生成六个去激活占位文档，不消耗远程向量额度。
5. 处理 Product 时，Worker 按领取顺序把每个 `semantic_text` 原样提交远程服务；返回向量与 Product、语义块原文、`source_refs`、source hash 和当前 generation 组装为 ES 文档。后台心跳在外部调用期间周期性延长当前 owner 持有的租约；租约或代次已变化时停止续租。
6. Elasticsearch 通过 write alias 执行 NDJSON Bulk，每条 action 携带稳定 `_id`、当前 generation 和 `external_gte`，并使用 `refresh=wait_for`。适配器逐条解析结果，只对传输错误、超时、限流和明确可恢复的服务端错误进行有上限指数退避，且只重试失败的子集。
7. 类别六条均成功后，PostgreSQL 在一个事务中核对当前源文本并 upsert 六份 `source_text`、source hash、模型和维度元数据，再清除租约并标记 `READY`。Product 每条成功后以 product ID、序号、source hash、owner 和 generation 条件写回完成时间与 `READY`，随后重新聚合 Product 状态。
8. 外部可重试失败时释放相应租约，记录保持 `DIRTY` 供后续轮询；不可重试失败只保存受限错误码或失败状态，不保存密钥、远程原始响应或敏感原文到日志。数据库条件写回失败表示任务已经过期或失去所有权，不得覆盖当前数据。
9. 后续混合检索分别针对 category/product read alias：全文分支在 `source_text` 或 `semantic_text` 上执行 BM25，向量分支在 `embedding` 上执行 kNN，并使用类别状态、语义面、category ID、document ID 等 keyword 字段过滤；融合结果直接携带 ES `_source` 中的对应原文和来源证据用于解释与回溯。

# 历史不完整类别的向量队列隔离设计

## 设计方案

类别向量 Worker 不能假定数据库中的所有历史 `ACTIVE` 记录都经过了当前领域模型校验。旧迁移、人工 SQL 或早期测试数据可能留下缺少 `PURPOSE`、`SCENARIO`、`FUNCTION`、`TECHNOLOGY` 任一必需语义特征的 ACTIVE 类别；这类记录没有足够事实生成六类确定性原文，因此不能将其猜测为可向量化数据，也不能让单条坏记录终止整个队列。

`claim_next_embedding` 在写入租约前加载特征并构造完整 `CategoryProfile`。若领域校验明确失败，则在同一领取事务中把该记录标记为 `FAILED`、清除 owner 和 deadline，并继续按更新时间扫描下一条 `DIRTY` 记录。该状态不是不可恢复的终态：通过正式类别更新流程补齐必需特征时，会递增 `embedding_generation`、清空旧租约并重新置为 `DIRTY`，随后可正常进入向量同步。

数据迁移 `20260810_10` 对升级前已经存在的同类记录执行一次确定性修复：仅处理 `ACTIVE + DIRTY` 且缺少至少一种必需特征的类别，将其置为 `FAILED` 并清除遗留租约。迁移不在 downgrade 时把失败记录恢复成 `DIRTY`，因为数据库无法可靠区分迁移识别的失败和此前真实的向量失败；保持失败并要求补齐事实后重新更新，是不会伪造有效性的安全策略。

## 运行逻辑流程

1. 升级到 `20260810_10` 时，数据库逐个检查 ACTIVE、DIRTY 类别是否同时存在四类必需特征；缺少任一类型即标记 `FAILED` 并清空租约。
2. Worker 后续领取最早的可用 DIRTY 类别时，先持有行锁但尚不设置租约，然后加载当前特征并构造领域快照。
3. 领域快照有效时才写入当前 worker ID 和租约截止时间，提交短事务后进入远程 Embedding 和 Elasticsearch 流程。
4. 领域快照无效时，领取事务根据明确校验结果隔离该记录为 `FAILED`，不调用远程服务、不创建 ES 文档，并继续扫描下一条任务。
5. 管理端或正式仓储调用补齐类别定义与四类特征后，更新事务递增 generation 并恢复 DIRTY；旧 Worker 和旧 ES 版本仍受 owner、generation 与 external version 共同保护。
