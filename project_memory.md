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

类别不是只生成一个模糊的总向量，而是按“用途、适用场景、适用对象、功能、核心技术、综合画像”六个中文语义面生成六个稳定文档。文档 ID 由类别 ID 和中文语义面确定，`source_text` 保存实际送入 Embedding 的完整原文，同时保留类别名称、关键词、搜索增强词、层级、状态、原文 SHA-256、模型、维度、同步代次和向量。综合画像包含类别名称、定义和全部五类人工画像；适用对象单独用于候选召回，不在最终加权阶段与综合画像重复计分。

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

类别向量 Worker 不能假定数据库中的所有历史 `ACTIVE` 记录都经过了当前领域模型校验。旧迁移、人工 SQL 或早期测试数据可能留下缺少用途、适用场景、适用对象、功能、核心技术任一必需语义特征的 ACTIVE 类别；这类记录没有足够事实生成六类确定性原文，因此不能将其猜测为可向量化数据，也不能让单条坏记录终止整个队列。

`claim_next_embedding` 在写入租约前加载特征并构造完整 `CategoryProfile`。若领域校验明确失败，则在同一领取事务中把该记录标记为 `FAILED`、清除 owner 和 deadline，并继续按更新时间扫描下一条 `DIRTY` 记录。该状态不是不可恢复的终态：通过正式类别更新流程补齐必需特征时，会递增 `embedding_generation`、清空旧租约并重新置为 `DIRTY`，随后可正常进入向量同步。

数据迁移 `20260810_10` 对升级前已经存在的同类记录执行一次确定性修复：仅处理 `ACTIVE + DIRTY` 且缺少至少一种必需特征的类别，将其置为 `FAILED` 并清除遗留租约。迁移不在 downgrade 时把失败记录恢复成 `DIRTY`，因为数据库无法可靠区分迁移识别的失败和此前真实的向量失败；保持失败并要求补齐事实后重新更新，是不会伪造有效性的安全策略。

## 运行逻辑流程

1. 升级到 `20260810_10` 时，数据库逐个检查 ACTIVE、DIRTY 类别是否同时存在用途、适用场景、适用对象、功能、核心技术五类必需特征；缺少任一类型即标记 `FAILED` 并清空租约。
2. Worker 后续领取最早的可用 DIRTY 类别时，先持有行锁但尚不设置租约，然后加载当前特征并构造领域快照。
3. 领域快照有效时才写入当前 worker ID 和租约截止时间，提交短事务后进入远程 Embedding 和 Elasticsearch 流程。
4. 领域快照无效时，领取事务根据明确校验结果隔离该记录为 `FAILED`，不调用远程服务、不创建 ES 文档，并继续扫描下一条任务。
5. 管理端或正式仓储调用补齐类别定义与五类特征后，更新事务递增 generation 并恢复 DIRTY；旧 Worker 和旧 ES 版本仍受 owner、generation 与 external version 共同保护。

# 产品数据全量重置与未分类状态设计

## 设计方案

迁移 `20260811_11` 将历史产品文档链路作为一个不可恢复的数据边界整体清空。PostgreSQL 按外键依赖从子表到父表删除型号范围分析、人工审核、分析步骤、产品语义块、产品参数、产品、文档范围分析和原始文档元数据；迁移不删除 `product_categories`、类别特征、类别边界、类别向量元数据或 Elasticsearch 类别投影。原始文件与解析产物不属于 PostgreSQL 事务资源，数据库迁移提交后再幂等删除 MinIO 中 `ori-documents/` 和 `product-scope/` 两个确定前缀；Elasticsearch 只清空产品向量 write alias 下的文档并保留索引结构和别名。若外部清理失败，PostgreSQL 仍是已清空的权威状态，遗留对象作为不可访问的孤儿数据按相同目标重复清理，不回滚数据库或伪造跨资源原子性。

产品创建与类别分类从此解耦。`ProductData` 只承载文档、名称、型号、来源对象、摘要和业务状态，不接受类别输入；`SqlAlchemyProductRepository.create_products_from_document` 不查询类别表，始终将 `category_id` 和 `category_level` 同时写为 `NULL`。`products` 表删除固定 `category_level = 2` 约束，将两个字段改为可空，并以成对检查约束禁止半关联状态；原有 `(category_id, category_level)` 组合外键保留，以便未来新增正式分类流程时由数据库验证类别 ID 与真实层级一致。当前版本不提供分类、关联、取消关联或重新分类接口。

PostgreSQL 读取出的 `Product` 快照允许两个类别字段同时为空，并在领域层拒绝一空一非空。产品知识分块、结构化参数和向量同步不依赖类别判定；`ProductVectorDocument.category_id` 因此允许为空，Elasticsearch keyword 映射保持不变，空值不会生成可过滤的类别词项。产品名称、型号、来源证据、文档 ID、语义原文、哈希、同步代次和外部版本控制逻辑均保持原契约。

## 运行逻辑流程

1. 执行重置前停止产品范围分析、型号范围分析和 Embedding 写入，统计八张目标表、两个 MinIO 前缀及 Elasticsearch 产品索引的数量，并确认不存在仍有效的数据库租约。
2. Alembic 在一个 PostgreSQL 事务内依次删除 `product_document_model_scope_analyses`、`product_document_human_reviews`、`product_document_analysis_steps`、`product_semantic_texts`、`product_specifications`、`products`、`product_document_scope_analyses` 和 `ori_documents`，任一步骤失败则整个数据库迁移回滚。
3. 同一迁移删除旧的固定二级检查和旧组合外键，将 `products.category_id`、`products.category_level` 改为可空，再建立成对空值检查与通用组合外键；downgrade 仅在产品表仍为空时恢复旧结构，已删除业务数据无法重建。
4. 数据库提交后，通过产品 write alias 对 Elasticsearch 执行 `match_all` 删除；索引或别名不存在视为已清空，其他错误必须明确报告并重试。
5. MinIO 按对象版本枚举并删除 `ori-documents/`、`product-scope/` 下的全部对象，不删除桶本身、其他未知前缀或类别数据；批量删除返回任何单对象错误时，本次外部清理不得标记完成。
6. 清理后再次核对八张数据库表、两个对象前缀和产品向量文档均为零，同时确认类别主数据仍存在且 Alembic 位于 `20260811_11`。
7. 后续解析结果创建 `ProductData` 时不携带类别字段；仓储锁定并验证原始文档存在后，使用 `NULL/NULL` 类别对幂等写入产品，同一文档、名称和型号的重复输入仍按原唯一索引复用并逐字段核对。
8. 产品知识生成继续从 MinIO 派生产物读取实际内容并保存语义块与参数；Embedding Worker 构造产品向量文档时原样传递空 `category_id`，其余来源、哈希、租约、generation 和 ES 外部版本保护不变。

# 类别画像类型全中文统一设计

## 设计方案

类别画像的业务类型只允许“用途、适用场景、适用对象、功能、核心技术”五类人工特征，并固定生成“用途、适用场景、适用对象、功能、核心技术、综合画像”六类 Elasticsearch 原文与向量投影。领域枚举的代码标识和值、PostgreSQL 检查约束、现有特征数据、Elasticsearch `vector_type`、确定性文档 ID 后缀、测试及设计文档使用同一套中文契约；旧英文值仅在迁移 `20260811_12` 中作为识别已存在数据库数据的兼容输入，不再是有效业务值。第三方 tokenizer 词表属于固定模型资产，不参与业务类型本地化。

ACTIVE 类别必须同时具有非空定义和全部五类人工画像。每个单项向量只包含对应画像的规范化原文，综合画像按类别名称、类别定义、用途、适用场景、适用对象、功能、核心技术的固定顺序拼接。适用对象替代旧的类别身份独立向量并只用于候选召回；类别身份事实仍进入综合画像，现有功能、用途、适用场景、核心技术、综合画像五项评分权重及总和保持不变。

迁移 `20260811_12` 在一个 PostgreSQL 事务内移除旧类型约束、转换现有特征值、删除可重建的类别向量元数据并重建中文约束。画像标签改变会同时改变源文本、哈希和 Elasticsearch 文档 ID，因此迁移清空元数据、递增所有类别的 `embedding_generation`、清除租约，并把完整类别恢复为 `DIRTY`；缺少五类事实的 ACTIVE 类别保留明确的 `FAILED`。特征正文、描述、权重、类别主数据和边界不发生丢失。Elasticsearch 不在 PostgreSQL 事务内，部署时必须先停止旧 Worker，清理旧类别投影，再由中文代次任务重建，外部清理失败不得伪装成数据库回滚或向量已就绪。

## 运行逻辑流程

1. 部署前停止旧 Embedding Worker，记录类别、特征、向量元数据和外部类别投影数量，确保没有仍在执行的旧英文文档写入。
2. Alembic 删除特征与向量类型检查约束，将五类历史特征值逐一映射为用途、适用场景、适用对象、功能和核心技术；映射在同一事务内执行，失败时整体回滚。
3. 迁移删除可重建的 `product_category_embeddings` 元数据，逐类别递增同步代次、清空 owner 与租约截止时间，并根据中文五类完整性确定 `DIRTY` 或 `FAILED`。
4. 数据库重新建立中文 CHECK 约束；新建数据库从基础画像迁移开始就使用中文值，已处于旧版本的数据库通过 `20260811_12` 收敛到相同 head 结构。
5. 应用读取特征时直接构造中文领域枚举；旧英文输入在领域校验或数据库约束处被拒绝，不执行隐式兼容或静默猜测。
6. ACTIVE 类别同步时确定性生成六份中文原文并批量调用 Embedding；六个 Elasticsearch 文档的 `vector_type` 和文档 ID 后缀均为中文，全部成功后才写回六份当前元数据并标记 `READY`。
7. 非 ACTIVE 类别使用同一组六类中文文档 ID 写入去激活投影；任何旧英文外部文档应在部署清理阶段删除，不能与中文投影并存参与召回。
8. downgrade 将特征类型反向恢复为旧值，但仍删除当前派生向量、递增代次并重新排队，避免把中文源文本和哈希错误声明为旧契约下的有效结果。

# 类别示例字段移除设计

## 设计方案

`product_categories` 不再保存 `examples` JSONB 字段；类别主体只保留名称、层级、定义、检索词、状态及同步状态。领域 `CategoryProfileData`、SQLAlchemy 实体和仓储读写映射同步移除该字段，旧调用方携带 `examples` 时由 Pydantic 的 `extra=forbid` 明确拒绝，避免静默丢失输入。该字段从未参与类别向量源文本，删除不会改变 Elasticsearch 向量内容、哈希、代次或同步状态。

迁移 `20260819_14` 在一个 PostgreSQL 事务内先移除仅依赖该列的 JSON 对象检查约束，再删除列，因此已有示例数据不可恢复。降级只恢复结构并将已有记录填充为空对象 `{}`，不伪造被删除的历史内容。

## 运行逻辑流程

1. 部署前备份需要保留的 `product_categories.examples` 业务内容，并停止可能仍向旧 ORM 写入该列的应用实例。
2. Alembic 升级先删除 `ck_product_categories_examples_object`，随后删除 `examples`；任一步失败时 PostgreSQL 迁移事务回滚，字段与约束继续保持原状。
3. 新版本应用创建、读取和整体替换类别时只处理剩余类别字段；向量 Worker 使用未受影响的名称、定义和五类特征继续构造六份向量源文本。

# Product 六维画像生成设计

## 设计方案

Product 画像是原全文语义块向量之上的可重建派生数据，不替代也不删除 `bid-agent-product-vectors-v1` 中的全文原文、来源证据和向量。每个全文向量聚合状态为 `READY` 的 Product 固定生成“功能、用途、适用场景、适用对象、核心技术”五项画像，再按该固定顺序确定性拼接“综合画像”；证据不足时使用固定文本“文档未明确说明”并标记 `has_content=false`，禁止 LLM 使用外部知识补全。五项单项向量的源文本包含对应中文标题和画像内容，综合画像使用大括号、中文标题和空行组成稳定格式，因此同一画像快照始终产生相同的六份向量源文本与 SHA-256。

每个方面使用固定的两类查询：BM25 只使用“功能、用途、适用场景、适用对象、核心技术”标签，Vector 和 Rerank 使用对应的完整业务问题。检索只访问原 Product 全文 read alias，并同时过滤当前 `product_id`、PostgreSQL 当前允许的 ES 文档 ID；返回文档还必须逐项匹配序号、原文哈希和全文向量 generation。每路各召回 top10，BM25 只接受正分，Vector 原始 cosine 相似度默认至少为 0.30；两路按 ES 文档 ID 去重后调用 Rerank，默认只请求 top5，并过滤归一化相关分低于 0.20 的结果。LLM 每方面独立调用一次，输入仅包含产品名称、型号、当前问题和最终 top5 白名单原文；严格 JSON 输出的非空画像必须引用白名单证据，未知结果不得携带证据。仓储在写入事务内再次核对最终证据、rerank 证据及当前全文快照，避免绕过应用层写入其他 Product 或过期文档引用。

PostgreSQL 迁移 `20260811_13` 新增 `product_profiles`、`product_profile_features` 和 `product_profile_embeddings`。主表以每个 Product 一条记录保存 `DIRTY / VECTOR_DIRTY / READY / FAILED` 状态、generation、租约、全文快照 fingerprint、综合画像、模型与 Prompt 版本、失败阶段和受限错误码；特征表固定保存五项内容、`has_content`、最终证据 ID 和三段召回分数；向量元数据表固定保存六份 ES 源文本、SHA-256、模型、维度和 generation，不保存稠密向量值。迁移为已有 Product 幂等补建 `DIRTY` 任务，降级只删除这三张新表，不操作 Product、语义块、原全文 ES 索引或画像 ES 索引。

Product 语义块首次创建或内容、来源证据变化时，Product 仓储在同一 PostgreSQL 事务内使画像失效：创建缺失任务，或删除旧五项内容与六条元数据、递增画像 generation、清空 fingerprint、综合画像、模型、租约和错误状态并恢复 `DIRTY`。画像任务只领取全文向量聚合状态为 `READY` 且全部语义块均为 `READY` 的 Product，使用 `FOR UPDATE SKIP LOCKED`、owner、租约截止时间和心跳支持多个 Worker 并发；所有远程调用均在领取短事务提交后执行。全文 fingerprint 由当前有序 ES 文档 ID、source hash 和全文 generation 确定，画像内容和向量元数据写回都必须同时匹配 owner、画像 generation 与当前 fingerprint，任何过期任务不得覆盖新快照。

六类画像向量写入独立版本化索引 `bid-agent-product-profile-vectors-v1`，通过 `bid-agent-product-profile-vectors-read` 和 `bid-agent-product-profile-vectors-write` alias 访问。严格 mapping 保存 Product 身份、业务状态、画像中文类型、实际 `source_text`、source hash、`has_content`、模型、1024 维 cosine `int8_hnsw` 向量、generation 和 `is_active`；稳定文档 ID 为 `product-profile:{product_id}:{画像类型}`，Bulk 使用 `external_gte` generation 幂等覆盖。原 `bid-agent-product-vectors-v1` 的 mapping、写入方法和全文向量文档保持原样，画像检索只从该原索引召回，画像写入只进入新索引。画像 ES 六条成功但 PostgreSQL 写回失败时允许用相同 ID 和 generation 重试；只有 PostgreSQL 当前状态为 `READY`、generation 与 fingerprint 匹配的外部投影才能被未来消费者视为有效画像。

Rerank 适配器调用 `{RERANK_BASE_URL}/reranks`，发送 `model/query/documents/top_n/return_documents`，严格要求响应下标唯一、有效、数量匹配且 `relevance_score` 位于 `[0,1]` 并按降序排列。Embedding、Rerank、DeepSeek 和 Elasticsearch 都设置显式超时及有界指数退避，只对传输错误、429 和明确的 5xx 服务错误重试；可重试失败释放租约并保留待处理状态，非法响应、证据越界、数量或映射契约错误标记受限失败阶段与错误码，不记录 API Key、远程原始响应或敏感全文。配置通过 `.env` 提供 Rerank 地址、密钥、模型、重试参数、两类阈值以及画像 Worker 的轮询、租约和心跳；首版不新增 HTTP 接口，因此 Scalar/OpenAPI 契约不变。

## 运行逻辑流程

1. 部署迁移 `20260811_13`，为现有 Product 补建画像任务；启动画像 Worker 前在未跟踪的 `.env` 中配置 Embedding、DeepSeek、Rerank 和 Elasticsearch，Rerank 地址、密钥与模型必须成组出现，心跳间隔必须小于租约时长。
2. `product_profile_worker` 启动后调用 `ensure_indices`，创建或验证类别、Product 全文和 Product 画像三个版本化索引；已有索引只做严格契约核对，不重建、不覆盖原全文索引。Worker 支持常驻轮询和 `--once`，DRAFT Product 也允许预生成画像，画像 ES 文档仍原样记录 Product 当前业务状态和 `is_active`。
3. Worker 跳锁领取最早的 `DIRTY` 或 `VECTOR_DIRTY` 画像任务，但只考虑全文向量聚合状态为 `READY` 的 Product；领取事务加载全部有序语义块，要求每块均为 `READY`，计算当前 fingerprint，并写入 owner 与租约截止时间。若待向量化画像的 fingerprint 已过期，则在事务内删除旧画像内容与元数据、递增 generation 并恢复 `DIRTY` 后重新领取。
4. 处理 `DIRTY` 时，一批生成五个完整业务问题的 1024 维查询向量。每方面在原 Product 全文 read alias 上分别执行标签 BM25 top10 和问题 kNN top10，过滤当前 Product、允许文档 ID、source hash 与全文 generation，再按文档 ID 合并两路分数。
5. 合并候选送入 Rerank top5，低于阈值的候选被丢弃；没有可靠候选时确定性生成 UNKNOWN，不调用 LLM。有候选时仅把产品名称、型号、当前方面问题和白名单原文交给 DeepSeek JSON Output，校验内容与证据成对出现且证据 ID 不越界，然后记录最终证据以及 BM25、cosine、rerank 分数。
6. 五方面完成后，应用按功能、用途、适用场景、适用对象、核心技术的固定顺序构造单项源文本和综合画像。PostgreSQL 事务锁定画像与当前全文快照，复核 owner、画像 generation、fingerprint 和证据白名单，原子替换五项特征，保存综合画像及模型版本，清除租约并进入 `VECTOR_DIRTY`。
7. Worker 再次领取 `VECTOR_DIRTY` 任务，从 PostgreSQL 当前五项内容重新确定性构造六份源文本，一批生成六个 1024 维向量，并组装六个包含 Product 身份、画像类型、源文本、哈希、内容标记、业务状态和 generation 的独立 ES 文档。
8. Elasticsearch 通过画像 write alias 执行带稳定 ID、`external_gte` generation 和 `refresh=wait_for` 的 NDJSON Bulk。六条全部成功后，PostgreSQL 在一个事务中重新核对 owner、画像 generation、全文 fingerprint 及六份源文本哈希，upsert 六条向量元数据、清除租约并标记 `READY`；数据库写回冲突表示结果过期，不能把 ES 中的短暂投影声明为当前画像。
9. 远程传输、限流或可恢复服务错误耗尽有界重试后释放租约，任务保持当前可处理状态等待后续轮询；永久契约错误进入 `FAILED` 并只保存失败阶段和受限错误码。全文语义内容或证据后续变化时，Product 仓储在同一事务重新递增画像 generation 并清除当前画像，旧 Worker 与旧 ES 投影同时受到 fingerprint、owner、generation 和外部版本保护。
10. 未来新增画像查询消费者时，先从 PostgreSQL 确认画像为 `READY`，再要求 ES 文档的 product ID、generation、source hash 与当前画像元数据一致；不得仅因 ES 中存在六条文档就把重建期间或数据库写回失败的投影作为有效业务画像。

# 类别语义特征权重字段移除设计

## 设计方案

`product_category_features.weight` 不再承载任何类别画像或向量检索业务语义，因此领域 `CategoryFeature`、SQLAlchemy 实体和类别画像仓储均不再接收、读取或写入该字段。旧调用方传入 `weight` 时由领域模型的 `extra="forbid"` 明确拒绝，避免静默丢弃输入；类别特征的类型、文本、描述、唯一约束、向量原文与同步状态均保持不变。

迁移 `20260819_15` 在同一 PostgreSQL 事务内先删除仅依赖该列的 `ck_product_category_features_semantic_weight` 检查约束，再永久删除该列。降级仅恢复可空 `NUMERIC(6,3)` 结构及原有效范围约束，历史权重值无法恢复，也不会以虚构数据填充。

## 运行逻辑流程

1. 部署前停止仍使用旧 ORM 向 `weight` 列读写的应用实例；如需保留历史权重，须在执行迁移前完成独立备份。
2. Alembic 升级先删除权重有效范围检查，再删除 `weight` 列；任一步失败时 PostgreSQL 迁移事务回滚，原列及约束保持有效。
3. 新版本应用创建、整体替换或读取类别特征时仅处理类型、文本和描述；类别向量输入不依赖权重，故不重建 Elasticsearch 投影、不递增同步代次。
4. 若执行降级，数据库恢复空的可选列和范围约束；应用也必须同步回退到支持该字段的版本，且不得假定历史权重内容能够恢复。

# 选定类别与产品状态两值收敛设计

## 设计方案

迁移 `20260819_16` 将 `product_categories.status`、`product_categories.embedding_status`、`product_category_boundaries.status`、`products.status`、`products.embedding_status` 与 `product_semantic_texts.embedding_status` 统一为 `DONE` 与 `NOT_DONE`。历史人工状态中 `ACTIVE` 映射为 `DONE`，`DRAFT`、`INACTIVE` 映射为 `NOT_DONE`；历史向量状态中 `READY`、类别的 `NOT_APPLICABLE` 映射为 `DONE`，`DIRTY`、`FAILED` 映射为 `NOT_DONE`。因此旧状态的细粒度差异属于有损迁移，降级时 `DONE` 默认回退为 `ACTIVE`/`READY`，`NOT_DONE` 默认回退为 `DRAFT`/`DIRTY`，不伪造 `INACTIVE` 或 `NOT_APPLICABLE` 历史。

两值状态不再单独表达永久失败。产品语义块继续使用既有 `error_code`：`NOT_DONE + error_code IS NULL` 为可领取任务，`NOT_DONE + error_code IS NOT NULL` 为永久失败且不可自动重试。类别主表新增可空 `embedding_error_code`；类别同步的永久失败或资料不完整会写入受限错误码，领取、续租和释放租约均要求该字段为空。类别编辑、同步成功或类别去激活会清空该错误码，使已修复内容可重新进入正常流程。数据库 CHECK 约束确保 `DONE` 不携带类别错误码，且任何持有租约的类别或语义块都只能是无错误的 `NOT_DONE`。

## 运行逻辑流程

1. 部署前停止旧应用和 Embedding Worker，防止仍写入 `DRAFT`、`ACTIVE`、`DIRTY`、`READY`、`FAILED` 或 `NOT_APPLICABLE` 的进程与迁移并发运行。
2. Alembic 先移除受影响的旧状态、状态字段一致性和租约 CHECK 约束，再新增 `product_categories.embedding_error_code`，避免历史值映射时被旧约束拒绝。
3. 迁移在同一 PostgreSQL 事务内完成六个字段的有损映射；原类别 `FAILED` 同时写入 `CATEGORY_EMBEDDING_PERMANENT_FAILURE`，保留不可自动重试的证据。
4. 迁移重新建立只允许 `DONE`、`NOT_DONE` 的状态约束，并为类别、语义块建立“成功无错误、永久失败不持租约”的一致性约束；任一步失败时事务回滚。
5. 新建或整体更新完成状态的类别会进入 `NOT_DONE` 向量任务；`DONE` 类别同步六类向量后写回 `DONE`。`NOT_DONE` 类别被同步器去激活后也写回 `DONE`，表示该去激活工作已经结束。
6. 语义块新增或内容变化时写为 `NOT_DONE` 且清空 `error_code`；全部语义块均为 `DONE` 时产品聚合状态为 `DONE`，任一块未完成或永久失败时聚合状态为 `NOT_DONE`。
7. Worker 仅领取 `NOT_DONE` 且错误码为空的记录。可重试外部错误释放租约并保持可领取；永久错误保持 `NOT_DONE`、写入错误码且清除租约，等待明确编辑或人工修复后重新入队。

# 七大类文档同步设计

## 设计方案

`doc/7大类.md` 是七个心电一级类别的主表业务字段来源。同步以 `product_categories.name` 的唯一约束作为幂等键，只处理 `name`、`parent_id`、`category_level`、`definition`、`keywords`、`search_boost_terms`、`status` 与 `embedding_status`；保留系统生成的 `id`、`created_at`，不修改类别语义特征、类别边界、向量元数据或其他产品数据。数据库已升级至 `20260819_16`，文档和七条数据均使用当前两值枚举 `NOT_DONE`，不再保留旧的 `DRAFT` 或 `DIRTY` 值。

当任一业务字段与文档不同时，同步在同一事务内递增 `embedding_generation`、清空向量租约并更新 `updated_at`，使后续向量任务不会将旧定义声明为当前内容。全部文档字段已经一致时不写入，重复执行不会新增记录或再次改变时间戳、代次。

## 运行逻辑流程

1. 读取 Markdown 的七张字段表，校验每张表的必填字段、根类别 `parent_id=NULL`、`category_level=1`、关键词列表格式、名称唯一性以及 `NOT_DONE` 两值状态。
2. 连接 PostgreSQL 后先核对 Alembic 版本和 `product_categories` 必要列，再按七个名称只读比较文档与数据库；缺行、额外行或任一字段差异均会作为明确校验结果输出。
3. 从旧数据库升级时，Alembic 先执行 `20260819_15` 删除废弃的类别特征权重列，再执行 `20260819_16`；后者在事务内把 `DRAFT`、`DIRTY` 等旧状态映射为 `NOT_DONE` 并建立只允许 `DONE`、`NOT_DONE` 的数据库约束。
4. 实际同步设置有限的锁和语句超时，在单个事务中 `FOR UPDATE` 锁定七条目标记录。锁定集合、记录数或数据库版本不符合预期时抛出异常并整体回滚。
5. 对存在差异的行使用绑定参数更新文档字段、递增代次、清空租约并写入系统时间；随后仍在提交前重新读取并逐字段比对。任何比对失败都会回滚，只有七行全部一致才提交。
6. 提交后再次执行只读一致性校验。DBeaver 通过当前连接查看 `product_categories` 表即可看到七条具有稳定 UUID、文档定义、关键词、检索增强词及 `NOT_DONE` 状态的记录。

# 七大类语义特征文档入库设计

## 设计方案

`doc/7大类语义特征.md` 是七个一级类别的人工语义特征权威来源。每条事实由类别名称、`feature_type`、`feature_text` 和 `description` 四元组唯一确定；当前文档共定义 7 个类别、109 条记录，并且每个类别均覆盖用途、适用场景、适用对象、功能和核心技术五种类型。入库校验必须逐字比较四元组，不能仅按记录数或特征文本判定成功，以避免描述内容和中文标点发生无声漂移。

本次数据库已处于 `20260819_16`，且七类的类别、109 条特征及用于向量原文的特征类型和文本均已存在。发现的差异只限 3 条 `description` 的中英文标点；描述不参与类别六类向量源文本生成，因此使用单一 PostgreSQL 事务仅修正这 3 条的描述和 `updated_at`，不改变类别主数据、特征 ID、边界、向量元数据、同步状态或同步代次。

## 运行逻辑流程

1. 解析 Markdown 标题和表格，取得文档四元组并验证类别数为 7、特征数为 109。
2. 只读查询 `product_categories` 与 `product_category_features`，按四元组集合逐项比对；缺行、重复行、类型或文本差异以及描述标点差异都会被视为失败。
3. 仅在已验证的差异行上，以类别名称、特征类型和特征文本作为精确条件，在一个事务中更新描述和 `updated_at`；受影响行数必须与差异数一致，否则事务报错而不提交。
4. 提交后运行集成测试，重新读取数据库并与 Markdown 四元组集合作严格相等比较；只有 7 类、109 条记录全部一致时验收通过。

# Category 五类聚合语义设计

## 设计方案

`product_category_features` 保留物理表名和 `category_id` 外键，但其业务语义收敛为 Category 的五类当前语义，而不是可无限追加的特征明细。每个 Category 对“功能、用途、适用场景、适用对象、核心技术”五个 `aspect` 各保存一条不可为空的 `content`，以 `(category_id, aspect)` 唯一约束和领域完整性校验保证一类一行。五类方面的名称和固定顺序与 `product_profile_features` 保持一致；Category 没有 Product 画像的来源证据和未知标记，因此不伪造 `has_content` 或证据字段。

`content` 无损融合旧的 `feature_text` 和 `description`：同一方面的旧记录按 `feature_text` 的 C 排序及 UUID 打破并列，逐行写成 `1.feature_text：description`、`2.feature_text：description`；描述为空时仅保留 `序号.feature_text`。换行是内容契约的一部分，领域层逐行折叠普通空白、拒绝空行并统一中文冒号。七大类 Markdown 同步改为每类五行，以 `<br>` 表示数据库内容中的换行，供集成测试逐字验收。

迁移 `20260819_17` 在事务中先拒绝缺少任一方面或 `feature_text` 为空的历史 Category，再新增 `content`、聚合每组并仅保留一个稳定记录、删除旧 `feature_text`/`description`，最后建立 `aspect` 检查、内容非空检查、唯一约束和新索引。由于 description 现在进入六类类别向量原文，迁移删除可重建的类别向量元数据、递增所有 Category 的向量代次、清空租约与错误码并置为 `NOT_DONE`；任何迁移前延迟返回的 Worker 均无法写回当前代次。降级只能把完整 content 保留为旧 `feature_text` 并将 description 置空，绝不伪造无法可靠恢复的拆分边界。

## 运行逻辑流程

1. 管理端或仓储创建、更新 DONE Category 时，领域层要求正好五个不同的 aspect 和非空编号 content；仓储在一个短事务中整体替换五行语义、递增 embedding generation、清空租约和错误码，并将向量同步置为 `NOT_DONE`。
2. Category Embedding Worker 领取任务时读取这五条 current content；领域函数按方面生成五个标签加换行的原文，以及包含类别身份和五项内容的综合画像。缺失或重复方面的历史数据被错误码隔离，不能猜测为可向量化内容。
3. Worker 批量生成六个向量并以 Category ID、中文向量类型和当前 generation 写入稳定 Elasticsearch 文档；写回 PostgreSQL 时再次根据五项 current content 构建并核对 source text，防止旧语义或旧租约覆盖当前元数据。
4. 已升级数据库中的七个预置 Category 由 109 条旧特征收敛为 35 条语义；集成测试读取 `aspect/content`，将文档中的 `<br>` 还原为换行后逐字比较，只有全部五类方面和编号内容一致才通过。

# Category 综合画像持久化设计

## 设计方案

`product_category_features` 在五类人工语义之外新增每个 Category 唯一的 `aspect='综合画像'` 派生行，仍复用现有 `content`、`(category_id, aspect)` 唯一约束和非空约束，不新增冗余列。综合画像不是第六个人工输入：`CategoryProfileData.semantics` 和 Product 对齐契约仍只接受功能、用途、适用场景、适用对象、核心技术五类；仓储仅在类别定义和五类语义全部完整时确定性生成综合画像，资料不完整的 `NOT_DONE` Category 不写占位内容，也不把未知事实伪装成完整画像。

综合画像固定写为 `类名：{name}`、`概述：{definition}`、`5类语义画像：`，随后按功能、用途、适用场景、适用对象、核心技术顺序拼接五个“标签加换行内容”段。领域 `build_category_composite_profile` 是该格式的唯一构造入口，数据库第六行和 Elasticsearch 的 `综合画像` source text 共同复用它；类别名称、定义或任一语义变化时，仓储在整体替换事务中删除旧六行并重新生成，避免派生内容与五类事实漂移。读取领域画像时只加载五类人工语义，使现有调用方无需提交或消费冗余的第六个人工字段。

迁移 `20260820_18` 先把 `aspect` CHECK 放宽为五类人工语义加综合画像，再为定义非空且恰有五类语义的历史 Category 回填第六行。综合画像格式改变了类别总向量原文，因此迁移在同一 PostgreSQL 事务内删除 `product_category_embeddings` 可重建元数据、递增所有类别的 embedding generation、清除租约和错误码并置为 `NOT_DONE`；数据库事务不操作 Elasticsearch，旧外部投影必须结合 PostgreSQL 当前 generation、状态和元数据判断为无效。降级先删除综合画像行并恢复五类约束，同时再次使类别向量元数据失效。

## 运行逻辑流程

1. 创建或整体更新 Category 时，领域层先规范化名称、定义和五类语义，并继续对 `DONE` 状态执行非空定义、五类齐全及方面唯一性校验。
2. 仓储在 Category 主表写入成功后构造五类人工语义 ORM 行；若定义和五类方面完整，则调用同一领域函数追加唯一综合画像行，六行在一个事务中共同提交，任何约束或数据库异常都会整体回滚。
3. `NOT_DONE` Category 缺少定义或任一方面时只保存已有人工事实，不生成综合画像；后续通过正式更新流程补齐资料后，整体替换事务自动生成第六行并把向量状态恢复为待同步。
4. Category Embedding Worker 领取时，仓储只把五类人工语义还原为 `CategoryProfile`，领域函数再用当前名称、定义和五类内容构造与数据库综合画像完全相同的 ES 原文；旧租约受递增后的 generation 和 owner 校验阻止写回。
5. 本地数据库升级至 `20260820_18` 后，七个预置 Category 由 35 行变为 42 行。集成测试分别逐字核对 35 行文档人工语义和 7 行按当前名称、定义及固定顺序生成的综合画像，并验证创建、更新、资料补齐与唯一行行为。

# Category 特征与向量元数据融合设计

## 设计方案

`product_category_features` 是 Category 六类向量原文的唯一 PostgreSQL 来源：功能、用途、适用场景、适用对象、核心技术和综合画像各占一行，`content` 直接作为对应 Elasticsearch 文档和 embedding 请求的 `source_text`。五类人工语义不再额外拼接“方面标签 + 换行”；综合画像仍保留自身完整的类名、概述和五类带标签汇总格式。领域 `CategoryEmbeddingSource` 拒绝空内容、首尾空白、重复类型和不完整集合，防止读取数据库后静默改写原文或把缺失事实当作可向量化内容。

原 `product_category_embeddings` 表被删除。每条特征行新增可空的 `embedding_source_hash`、`embedding_model_name` 和 `embedding_dimension`，只保存该行当前 Elasticsearch 向量的可审计生成元数据，不在 PostgreSQL 保存向量值或重复 `source_text`。数据库 CHECK 要求三列同时为空或同时非空，并固定 SHA-256 长度、`text-embedding-v4` 模型和 1024 维度。类别级 `embedding_status`、`embedding_error_code`、`embedding_generation`、lease owner 和 lease deadline 继续保留在 `product_categories`，因为一次任务必须以同一 generation 原子完成六行，而不是让六条特征分别竞争任务。

迁移 `20260820_19` 在一个 PostgreSQL 事务内增加融合列及约束、删除旧表，并递增全部 Category 的 embedding generation、清空错误码和租约、置为 `NOT_DONE`。这会使标签包装格式生成的旧 Elasticsearch 向量全部失效，后续 Worker 使用纯 `content` 幂等覆盖稳定文档 ID。降级只恢复空的旧元数据表并删除融合列，同时再次递增代次使外部投影失效；可重建元数据不以虚构历史记录恢复。新旧 ORM 不能混合运行，部署迁移前必须停止仍访问旧表的 Worker 和应用实例。

## 运行逻辑流程

1. 创建或整体更新 Category 时，仓储写入五类人工语义，并在事实完整时追加综合画像；六行的融合元数据均初始化为空。更新同时递增类别 generation、清空错误码与租约并置为待同步，旧 Worker 即使延迟返回也不能通过 generation 校验。
2. Worker 使用 `FOR UPDATE SKIP LOCKED` 领取 Category。仓储先还原类别领域快照；若类别为 `DONE`，再直接读取六条特征行并校验类型完整性、内容非空及无首尾空白。只有主体和六条来源均合法时才写入租约并返回 `CategoryEmbeddingWorkItem`；损坏记录写入永久错误码后继续扫描，不阻塞后续任务。非完成类别不要求六条来源，只执行旧 ES 文档去激活。
3. `SyncCategoryEmbeddingHandler` 严格按工作项中的六条 `content` 调用 embedding 服务，不再根据 Category 主表重新构造来源。它以稳定的 Category ID 和中文向量类型生成 ES 文档 ID，写入相同原文、SHA-256、当前 generation 和向量；数量不匹配、超时、可重试错误及永久错误继续沿用有界错误分流。
4. ES 六条写入全部成功后，仓储重新锁定 Category 和六条特征行，核对 worker、generation、类别状态以及每条回写 `source_text` 与当前 `content` 完全一致。校验通过后在同一事务中写入六行 hash、模型、维度，清空租约和错误码，并把类别 embedding 状态置为 `DONE`；任一来源缺失、篡改或租约陈旧都会整体拒绝，不产生部分 READY 元数据。
5. 永久同步失败会保留 Category 的 `NOT_DONE + embedding_error_code` 证据并清空全部特征生成元数据；可重试失败只释放当前租约。非完成类别的 ES 去激活成功后同样清空特征元数据并把同步状态置为 `DONE`，表示外部去激活工作已结束，而不是表示该类别可用于检索。

# 类易混边界精简与文档回写设计

## 设计方案

`product_category_boundaries` 的业务事实收敛为 `category_a_features` 与 `category_b_features`：分别描述一对易混类别在各自方向的识别特征。`key_difference` 与 `shared_features` 已从领域模型、SQLAlchemy 实体和数据库表永久移除，旧调用方携带任一字段时由 `CategoryBoundaryData(extra="forbid")` 明确拒绝，避免静默丢弃。类别对仍以 UUID 升序规范化；若调用方或文档提供的业务 A/B 顺序与 UUID 顺序相反，领域层和迁移层都必须同步交换两侧数组，确保特征永远属于正确类别。

`doc/7个类的易混类别边界.md` 是 7 个预置类别 9 个易混对的权威特征来源。迁移 `20260820_20` 在同一 PostgreSQL 事务内先验证全部 7 个类别名称可解析且当前不存在文档外的边界行，再删除两个废弃列，并以 `(category_a_id, category_b_id)` 唯一键幂等写入附件中的 9 组数组。既有行保留 ID、创建时间和状态；只有两侧特征变化时才更新 `updated_at`。缺失的受控行使用由规范化 UUID 对确定的稳定 MD5 UUID 创建并标记 `DONE`。

升级会破坏被删除列的历史数据，因此降级仅在表中恰好保留这 9 条受控边界时允许执行。迁移内携带迁移前文档的关键差异、共有特征和两侧数组作为可验证历史事实；降级先恢复可空结构、写回这些事实，再收紧为非空。任何额外或未知边界都会使升级或降级显式失败并回滚，不会对无法解释的数据执行有损变更。

## 运行逻辑流程

1. 调用方构造 `CategoryBoundaryData` 时只传入两个类别 UUID、两侧特征和 `DONE/NOT_DONE` 状态；领域层标准化特征文本、去重并对 UUID 反向的类别对交换两侧数组。
2. 仓储在短事务中确认两个类别均存在，按规范化类别对加锁；不存在则创建，存在则整体覆盖两侧特征和状态，随后读取为相同的领域快照。
3. 数据库升级时，Alembic 先校验附件涉及的 7 个类别已存在且所有现存边界均属于 9 个受控名称对；校验失败时事务回滚，表结构和数据均不改变。
4. 校验成功后，迁移删除 `key_difference` 与 `shared_features`，由文档名称解析 UUID，以 UUID 升序产生实际 A/B 方向后对 9 个类别对执行 upsert。特征内容未变化的行不更新，重复执行不会产生重复边界或无意义的时间戳变化。
5. 集成测试解析 Markdown，并按类别名称而非文档显示顺序读取数据库，逐项验证两列已删除、9 个边界均为 `DONE`、UUID 对合法且每一侧特征数组逐字相等。

# Product 七大类归属判定设计

## 设计方案

Product 分类只使用“功能、用途、适用场景、适用对象、核心技术”五个同名画像，综合画像不参与评分。五项权重分别为 `0.30 / 0.25 / 0.15 / 0.10 / 0.20`，运行时配置必须五项齐全、均为正数且十进制总和严格等于 1。Elasticsearch cosine kNN 的 `_score` 按 `(2 * _score) - 1` 还原为 `[-1,1]` 原始相似度，每个 Category 保存五项相似度、权重和贡献，最终分数按 Category 汇总并以总分降序、UUID 升序稳定排序。候选集合固定为七个预置一级类别；Product 五向量和 Category 三十五向量都必须与 PostgreSQL 当前文档 ID、类型、source hash、generation、模型及维度完全一致，缺少、重复或过期命中不能在不完整集合上评分。

决策顺序不可交换：任一 Product 画像 `has_content=false` 直接人工复核；Top1 `< 0.60` 记录低分运行后人工复核；Top1 与 Top2 分差 `> 0.05` 直接归为 Top1；分差 `<= 0.05` 才查询双方 `DONE` 易混边界。边界按 UUID 规范化 A/B 保存，调用 LLM 时使用边界实际 A/B 类别名称和对应侧特征，不能把 Top1/Top2 排名误当成边界方向。无有效边界、混合检索没有合格证据、或 LLM 返回 `UNKNOWN` 分别保存独立人工原因。LLM 只能返回当前两个完整类名之一或 `UNKNOWN`；选择类别必须引用本次最多五条 RAG 白名单原文 ID，第三类别、证据越界、重复或空证据、空白和截断 JSON 都是技术契约失败，不伪装为语义 UNKNOWN。

迁移 `20260820_21` 新增每 Product 唯一的 `product_category_classification_analyses` 当前任务、不可变的 `product_category_classification_runs` 机器运行历史和追加式 `product_category_human_reviews` 人工复核历史。当前任务保存状态、机器与最终结论、类别、来源、人工原因、技术失败阶段、版本、运行次数、尝试次数、租约和 ES 投影状态；机器运行保存 Product 与七类指纹、权重和阈值快照、三十五项评分贡献、七类总分、Top1/Top2、边界快照、RAG 证据及 LLM 模型和 Prompt 版本。新 Product 在创建事务中幂等补建 `QUEUED` 任务，旧 Product 由迁移回填。机器或人工写入 CATEGORY 时在同一 PostgreSQL 事务从当前 Category 读取真实层级并更新 `products.category_id/category_level`；人工 OTHER 保留最终审计结论但将这两个 Product 字段置空。

Product 原文或画像失效时，同一事务撤销当前 Product 类别并重置分类任务，旧机器运行与人工历史不删除。七类画像发生实质变化时全量撤销当前分类；边界发生实质变化时只撤销最近 Top1/Top2 为该无序类别对的任务；幂等保存不触发重判。远程处理结束写回前再次核对租约 owner、分析版本、Product 画像指纹、七类向量指纹以及本次实际使用的边界完整快照，任何并发变化都拒绝旧结果并重新排队。PostgreSQL 是类别关联权威源，两个 Product ES 索引中的冗余 `category_id` 使用独立 `NOT_DONE/DONE` 状态异步同步；更新脚本要求每个当前文档 ID 的 product ID、source hash 和 generation 与领取快照完全一致，不一致时保留 `NOT_DONE` 重试，绝不覆盖新向量。

分类 Worker 使用 `FOR UPDATE SKIP LOCKED`、owner、租约和心跳，只有 Product Profile 为 `READY`、五项画像及元数据完整、七个预置类别均为 `DONE` 且三十五条当前向量元数据完整时才领取。远程 ES、Embedding、Rerank 和 DeepSeek 调用均发生在领取事务提交之后，并沿用显式超时和有界退避。传输、限流、非法响应或快照错误进入带失败阶段和受限错误码的 `FAILED`，仅技术失败允许 retry；缺画像、低分、缺边界、无可靠 RAG 和 LLM UNKNOWN 进入 `NEEDS_HUMAN_REVIEW`，不能通过 retry 绕过人工结论。

## 运行逻辑流程

1. 部署 `20260820_21` 后，已有 Product 获得唯一 `QUEUED` 分类任务；新 Product 由 Product 仓储在创建事务内补建。启动 Worker 前配置五项权重、`0.60` 分数阈值、`0.05` 易混分差、RAG top10/top5 与 `0.30/0.20` 阈值，以及轮询、租约和心跳；配置启动校验权重总和、数值范围、Rerank 数量不超过召回数量且心跳小于租约。
2. Worker 跳锁领取最早可执行任务，在短事务内加载 Product、五项画像、当前全文语义块、五项 Product 向量元数据、七类三十五条向量元数据和当前 `DONE` 边界，计算 Product 与类别指纹，写入 owner、lease、attempt 和新版本后提交事务。
3. 若五项画像中任一 `has_content=false`，仓储重新核对当前快照后清空 Product 类别，写入 `INCOMPLETE_PRODUCT_PROFILE` 并进入人工复核，不访问 ES 或 LLM。
4. 对完整画像，ES 先通过 `_mget` 读取五个稳定 Product 画像文档并逐字段核对，再用一次 `_msearch` 发出五个同类型 kNN，每路过滤七个允许文档 ID、相同画像类型和活动状态，且每路必须返回当前七类完整集合。应用还原 cosine，计算七类五项贡献与总分并产生稳定 Top1/Top2。
5. Top1 低于阈值时保存完整低分运行并进入人工；分差大于阈值时以 `KNN_TOP1` 保存机器 CATEGORY，并在同一 PostgreSQL 事务更新 Product 类别和层级。阈值相等时继续处理，分差相等时进入易混边界分支。
6. 易混分支按无序 Top1/Top2 找当前 `DONE` 边界。无边界时保存 `MISSING_BOUNDARY`。有边界时以边界 A/B 的真实类名和对应侧特征构造同一查询，Embedding 生成查询向量，当前 Product 原文索引分别执行 BM25 top10 与 kNN top10，按文档 ID 合并，并继续核对原文 hash 和 generation。
7. 合并候选交给 Rerank，取前五并过滤低于 `0.20` 的结果。没有证据时保存 `INSUFFICIENT_RAG_EVIDENCE`；有证据时只把 Product 名称、型号、两侧边界以及白名单原文交给 DeepSeek。适配器严格验证二选一类别与证据 ID，类别结论以 `BOUNDARY_LLM` 写回，`UNKNOWN` 以 `LLM_UNKNOWN` 进入人工。
8. 每次机器运行写入前，仓储重新锁定当前任务和 Product，复核 owner、版本、两个输入指纹及使用过的边界快照；验证通过后追加运行历史并原子更新当前任务和 Product。画像、类别或边界并发变化时撤销类别、递增版本并拒绝旧结果，旧远程结果不能覆盖新快照。
9. 人工接口只接受当前 `NEEDS_HUMAN_REVIEW` 的 `analysis_version`。选择七类之一时核对类别属于当前七个 `DONE` 一级类别并读取真实层级；选择 OTHER 时保存追加历史和最终 OTHER，但 Product 类别及层级保持为空。并发旧版本、已失效画像、无效类别和非待复核状态均返回冲突。
10. 分类或人工事务提交后把 ES 投影标记为 `NOT_DONE`。Worker 没有可分类任务时领取一个待同步投影，对 Product 原文和画像 write alias 分别执行条件 `_update_by_query`；只有全部当前文档均按 ID、Product、hash、generation 更新成功才以相同分析版本把投影置为 `DONE`，失败或并发变化保留待同步状态。
11. `GET /api/v1/products/{product_id}/category-classification` 返回当前任务和最近机器运行，history 接口有界分页返回机器及人工历史；human-review 提交人工结论；retry 仅重新排队 `FAILED` 技术任务。这四个接口均注册到 FastAPI OpenAPI，由 Scalar 作为唯一交互式文档入口展示。

# 招标文件与器械参数文件统一上传设计

## 设计方案

`POST /api/v1/bid-documents` 是招标文件与器械参数文件共用的单文件上传入口，只接收 PDF 或 DOCX 文件，并要求调用方在 multipart 请求中同时提交必填 `document_type`。`BidDocumentType` 继续只允许 `TENDER_DOCUMENT` 与 `DEVICE_PARAMETER_DOCUMENT`；用户选择是类型的唯一来源，规范化文件名只用于文件版本序列和并发锁，不参与类型推断。`bid_documents` 继续统一保存两种文件的 ID、规范化文件名、格式、SHA-256、统一文件名版本、上传时间、可空页数、MinIO 对象键和枚举值，不修改表、索引、检查约束或迁移。数据库列保持可空仅为读取旧契约产生的历史记录，新上传响应中的类型仍为非空枚举。

产品文档和投标输入文档复用 `DocumentUploadValidator` 的扩展名、媒体类型、PDF 签名、DOCX 必需 ZIP 成员、空文件、大小与 SHA-256 流式校验。产品上传的公开契约保持不变。投标输入对象使用独立 `bid-documents/` 内容寻址前缀，避免清理 `ori-documents/` 产品对象时误删；两个上传入口分别配置最大字节数和读取分块大小，默认均为 100 MiB 与 1 MiB。

版本和幂等键继续使用规范化文件名与 SHA-256：同名同内容且类型相同返回既有记录和 HTTP 200；命中历史 `document_type=NULL` 时，在同一文件名锁事务中按本次用户选择补填后返回 HTTP 200，不创建新版本且不重复访问 MinIO。同名同内容但既有非空类型与本次选择不同时返回 HTTP 409，既不覆盖类型也不创建新版本；同名内容变化则在 PostgreSQL advisory lock 保护下创建带本次指定类型的下一版本并返回 HTTP 201。`(file_name, version)` 仍由数据库唯一约束兜底，未重新上传的历史空记录不做全表迁移。PostgreSQL 是元数据权威源；MinIO 失败时不写元数据，数据库写入失败时允许留下确定性哈希对象，后续重试可安全覆盖或复用，不伪造跨资源事务。

## 运行逻辑流程

1. FastAPI 接收必填 multipart `file` 与 `document_type`；缺少类型或传入两值枚举之外的字符串时由请求校验直接返回 HTTP 422，不进入上传用例。共享校验器剥离客户端路径、核对文件名长度与 PDF/DOCX 媒体类型，再按配置分块读取文件，限制总字节数并计算 SHA-256。
2. PDF 必须以 `%PDF-` 开头；DOCX 只读取 ZIP 目录并确认 `[Content_Types].xml`、`_rels/.rels` 与 `word/document.xml` 存在，不解压用户内容。校验结束后文件流复位到开头。
3. 校验成功后，用例直接采用用户提交的 `document_type`；文件名即使包含或缺少“招标文件”等文字也不会改变用户选择。
4. 用例按 `bid-document:{file_name}` 获取 PostgreSQL 事务级 advisory lock 并查询同名同哈希记录：历史类型为空则只补填用户选择；非空且相同则幂等返回；非空但不同时抛出类型冲突并返回 HTTP 409。三条既有记录路径都不访问 MinIO，冲突路径也不改数据库。
5. 未命中相同内容时，在锁内读取同名最高版本并分配 `1` 或下一整数，把源字节流写入 `bid-documents/{hash前两位}/{sha256}.{pdf|docx}`，随后在同一数据库事务新增带用户指定非空类型的 `bid_documents` 元数据。
6. HTTP 响应对新版本返回 201、同类型幂等重试或历史空值补填返回 200；成功响应返回完整上传元数据和“已按用户指定类型保存，等待后续解析”提示，不包含 `analysis_id`、分析状态或 Worker 任务信息。OpenAPI 将请求与响应中的 `document_type` 声明为必填的两值枚举，由 Scalar 展示，并声明类型冲突的 409 响应。
7. Alembic `20260820_22` 创建可空类型列、两值检查约束、正版本与非负页数约束、文件名版本唯一约束和文件名哈希索引；可空性仅承载历史兼容，降级只删除该新表，不影响产品文档、产品解析任务或 MinIO 对象。

# 招标文件设备参数章节识别设计

## 设计方案

`TENDER_DOCUMENT` 上传成功后在同一 PostgreSQL 事务中幂等创建唯一的章节识别任务；`DEVICE_PARAMETER_DOCUMENT` 不创建任务。任务状态为 `QUEUED`、`PARSING`、`SELECTING`、`COMPLETED`、`NEEDS_HUMAN_REVIEW` 或 `FAILED`，并保存文档 ID、来源编号章节候选、最终章节标识、失败阶段、受限错误码、尝试次数、租约 owner 与 deadline。PostgreSQL 是任务与结论的权威源，`bid_documents.page_count` 在解析成功后由 Worker 单独持久化；迁移 `20260821_23` 只创建任务表、约束和领取索引，不回填历史记录，因为实施时数据库不存在 `TENDER_DOCUMENT`。

PDF 继续通过现有 MinerU 适配器解析，DOCX 继续通过现有 `python-docx + lxml` OOXML 适配器解析；两个适配器只增加可配置的解析产物前缀，产品解析的默认前缀与公开契约保持不变，招标章节任务使用独立 `bid-section` 前缀。PDF 主目录只消费物理页 1–3 的 `INDEX` 条目，页码缺失、非法或位于第 4 页及以后的 INDEX 仍保留在完整 `DocumentIR` 中供审计，但不得成为招标章节候选；DOCX 结构目录不应用该 PDF 页数限制。只有所有真实目录步骤均为空时，PDF 与 DOCX 才读取完整文档的 `TITLE` 结构块执行末级兜底；任何目录来源非空时都不读取或处理 TITLE。TITLE 不被认定为真实目录，也不套用目录顶层规则，只在 HTML 反转义、Unicode NFKC、空白规范化和尾部页码清理后保留文本中包含“第 x 章”“第 x 部分”或“第 x 节”且标识后存在非空名称的条目，按原文顺序和编号首次出现去重后复用目录候选结构交给 LLM。普通数字编号、中文枚举、罗马数字、“编/篇/卷”、无编号 TITLE 以及普通正文、列表和表格均不会进入 TITLE 候选；原始 `DocumentIR` 不被修改。无法得到唯一且可信的候选时进入人工复核，不把不确定性写成失败或伪造章节。

DeepSeek 仅接收清洗后的候选章节标识、标题和固定示例，不接收普通正文、列表、表格或原始招标文件内容。结构化输出只能是 `section_identifier` 一个字段，值必须是输入候选中唯一存在的章节标识或 `UNKNOWN`；多余字段、截断 JSON、标题混入、输入外编号和重复标识均作为 LLM 契约失败。完整候选超过配置的 Prompt 上限时禁止截断并进入人工复核。`UNKNOWN` 保存为 `NEEDS_HUMAN_REVIEW`，查询接口对其返回字符串 `UNKNOWN`；成功时只返回原文候选中的章节标识，例如“第三章”“2.3.1”或“第七部分”，不返回章节名称。

## 运行逻辑流程

1. `POST /api/v1/bid-documents` 完成共享文件校验、对象存储和元数据写入后，仅当类型为 `TENDER_DOCUMENT` 时，在当前上传事务内调用任务仓储 `create_or_get`；同名同哈希幂等上传复用同一文档与同一任务，不会重复排队。响应附带 `analysis_id` 和当前 `analysis_status`，器械参数文件的两个字段为空。
2. Worker 使用 `FOR UPDATE SKIP LOCKED` 领取最早的 `QUEUED` 任务或租约已过期的处理中任务，写入 owner、租约、尝试次数并提交短事务；轮询、租约、心跳和每批数量来自具名配置，启动校验要求心跳严格小于租约。
3. Worker 读取对应 `bid_documents` 元数据，根据 PDF/DOCX 路由到现有 MinerU 或 OOXML 解析器。所有外部调用沿用解析器已有的显式超时和错误边界；解析失败记录 `PARSER` 阶段及受限错误码，日志不输出原始文档或模型原文。
4. 解析成功后更新非负页数；PDF 只从物理页 1–3 的 `INDEX` 产物抽取、清洗最顶层目录，DOCX 从完整结构目录提取。PDF 第 4 页及以后或物理页码缺失的 INDEX 被业务提取器忽略，不删除解析产物。主目录为空时，DOCX 先执行本地 OOXML 前 3000 字符目录兜底；任一目录来源非空都直接进入 LLM 选择，不触发 TITLE。只有 PDF 主目录为空，或 DOCX 主目录与本地目录兜底均为空时，才遍历完整 `DocumentIR` 的 TITLE；两种格式统一查找允许的“第 x 章/部分/节”，不执行目录顶层筛选，普通编号和其他语义单位被丢弃。TITLE 过滤为空时不调用 LLM 并进入人工复核，候选不会跨真实目录与 TITLE 来源混合。
5. 最终候选为空时进入 `NEEDS_HUMAN_REVIEW`，结果对外表现为 `UNKNOWN`，不调用 LLM；候选非空时任务进入 `SELECTING`，适配器只把标识和清洗后的标题逐行交给 DeepSeek 并要求严格 JSON。返回值先经过 Pydantic 禁止额外字段，再按输入白名单验证；只有唯一匹配时写入 `COMPLETED` 和原始章节标识，语义不确定的 `UNKNOWN` 进入人工复核，技术响应错误写入 `FAILED/LLM`。
6. 每次状态写回均核对任务 ID、worker owner 和有效租约；旧 Worker、重复执行或租约丢失不能覆盖新任务状态。终态清除租约，任务历史不由查询或重试接口删除。
7. `GET /api/v1/bid-documents/{document_id}/section-analysis` 返回当前状态、编号章节候选、结果、失败阶段和错误码；仅 `FAILED` 可通过 retry 接口重新置为 `QUEUED`，`NEEDS_HUMAN_REVIEW` 不允许借重试绕过人工判断，也不提供手工回写接口。两个接口均进入 FastAPI OpenAPI，由 Scalar 展示。

# 招标文件章节识别控制台集成测试设计

## 设计方案

`tests/integration/test_bid_document_section_console_e2e.py` 是本地真实文件驱动的诊断测试，只用测试内 `_LocalDocumentStorage` 把用户指定路径流式提供给生产解析器，不经过 PostgreSQL 或 MinIO，也不构造伪造 `DocumentIR`。PDF 直接复用 `MinerUApiClient + MinerUDocumentParser`，通过 `MINERU_API_TOKEN` 调用官方精准解析 API v4；DOCX 直接复用 `DocxDocumentParser`，由其内部现有 `python-docx + lxml` OOXML 提取器解析且不要求 MinerU Token。两种格式随后共同使用生产 `TenderSectionCatalogExtractor` 和 `DeepSeekBidDocumentSectionSelector`，因此目录层级、页码清理、Prompt 构造、JSON 契约和章节白名单均与后台 Worker 保持一致。

测试由 `RUN_INTEGRATION_TESTS=1` 显式启用，以 `TENDER_SECTION_TEST_DOCUMENT` 接收 PDF 或 DOCX 绝对路径；未设置文件路径时自动跳过，路径不存在和扩展名非法时明确失败。`TENDER_SECTION_TEST_TIMEOUT_SECONDS` 可覆盖默认 1800 秒全流程上限。控制台先打印候选实际命中的唯一步骤，再打印清洗后的目录候选和经过严格校验的 LLM JSON 输出；来源只允许 `MinerU 解析（PDF 前3物理页 INDEX 目录块）`、`python-docx 解析（INDEX 目录块）`、`DOCX“目录”规则查找（前 3000 字符 fallback）`、`正文查找（TITLE 结构标题）` 或全部未找到，不根据标题内容猜测来源。测试不打印 API Key、普通正文或 MinerU 原始产物。只有最终候选非空时才校验 DeepSeek Key 并产生真实请求；PDF 解析会产生一次真实 MinerU 任务。主目录、DOCX 字符窗口兜底和正文 `TITLE` 兜底均为空时不调用 LLM，明确打印业务结果 `UNKNOWN`，且任何格式都不会写业务数据库、对象存储或分析状态。

## 运行逻辑流程

1. pytest 收集测试后先检查集成测试开关和 `TENDER_SECTION_TEST_DOCUMENT`；读取真实文件、校验 `.pdf/.docx` 扩展名，并流式计算 SHA-256 构造 `TENDER_DOCUMENT` 快照。
2. 测试根据已校验的文件格式直接构造唯一对应的生产解析器：PDF 使用带官方 v4 Token、模型、语言、OCR/公式/表格开关、上传超时和有界重试配置的 `MinerUDocumentParser + MinerUApiClient`；DOCX 只构造真实 `DocxDocumentParser`，不会为满足无关 PDF 分支而伪装解析器或强制配置 Token。本地存储适配器只负责源文件下载端口，解析派生 JSON 返回稳定测试键并丢弃，不产生持久化副作用。
3. 生产解析器完成全文解析后，正式目录提取器对 PDF 只读取物理页 1–3 的 `INDEX`，对 DOCX 读取完整结构目录；仅当 DOCX 主目录为空时，测试按正式后台任务顺序重新读取同一文件并调用 `LocalDocxTenderDirectoryFallback`，从带全文字符偏移的有序行证据提取目录候选。PDF 不调用该格式专用兜底。
4. 上述真实目录候选仍为空时，PDF 与 DOCX 才统一调用 `extract_body_titles` 遍历完整 `DocumentIR` 的 TITLE；仅把包含“第 x 章/部分/节”且存在非空名称的匹配项按原文顺序复用为 LLM 目录候选，不执行真实目录的顶层筛选。普通数字编号、其他语义单位、普通正文、列表和表格不会进入 LLM 输入。
5. 所有来源仍为空时，测试打印空候选和“未调用 LLM：业务结果为 UNKNOWN”后正常结束，与正式流程进入 `NEEDS_HUMAN_REVIEW` 的契约一致，不再把业务未知误报为 `AssertionError`。
6. 每个步骤只有在返回非空候选时才更新 `DirectoryDiscoveryStage`：PDF/DOCX 主解析分别记录 MinerU/python-docx，DOCX 前 3000 字符兜底记录“目录”规则，最终 TITLE 兜底记录正文查找；全部为空时保留未找到。控制台先输出该步骤，再输出候选。候选非空时把同一章节对象元组交给生产 DeepSeek 选择器，选择器按正式 Prompt 调用真实 API并执行唯一字段、输入标识白名单及 `UNKNOWN` 契约校验；控制台输出经过验证的 `{"section_identifier":"..."}`，测试再次断言结果只能是输入中的一个章节标识或 `UNKNOWN`。全流程受显式超时保护，外部服务失败由 pytest 保留真实异常类型用于定位。

# MinerU 官方精准解析 API 迁移设计

## 设计方案

PDF 解析统一迁移到 MinerU 官方精准解析 API v4，默认远程模型为 `pipeline`，不再启动本地 MinerU 容器、不挂载模型目录，也不保留 GPU Compose 覆盖。运行环境通过 `MINERU_API_TOKEN` 提供 Bearer 密钥；Token 使用 `SecretStr` 保存，只发送给 `mineru.net` v4 控制面，不进入签名上传、CDN 下载、日志或异常。DOCX 继续使用本地受限 OOXML 解析器，不调用 MinerU。

官方 SaaS 返回的 `layout.json` 等价于项目既有 `middle.json` 输入，适配器同时兼容 `_middle.json` 命名，并要求 ZIP 中唯一存在布局 JSON 与旧版 `content_list.json`。远程响应不保证携带开源模型构建版本，因此 `DocumentIR` 明确记录 `parser_version=official-api-v4` 与实际配置的 `parser_backend=pipeline`；新产物写入 `mineru-official-api-v4` 前缀，历史 `mineru-3.4.4` 对象不迁移、不删除。

## 运行逻辑流程

1. PDF Worker 启动时同时校验业务 LLM 密钥与 `MINERU_API_TOKEN`，缺失时在领取任务前失败；DOCX 解析逻辑和公开 HTTP/OpenAPI 契约不变。
2. `MinerUDocumentParser` 从 MinIO 把源 PDF 流式写入受限临时文件，再调用官方客户端。客户端向 `/file-urls/batch` 提交单文件 JSON，携带随机 `data_id`、文件名、语言、OCR/公式/表格开关和 `model_version=pipeline`。
3. 客户端对返回的 HTTPS 签名地址执行无 `Content-Type`、无 Authorization 的裸流 PUT；创建批次 POST 不自动重试，避免响应不确定时产生重复计费任务。同一签名 PUT 和幂等 GET 仅对具名可重试状态执行有上限指数退避。
4. 上传完成后轮询 `/extract-results/batch/{batch_id}`，按 `data_id` 唯一匹配文件并处理等待、运行、转换、完成与失败状态。任务失败只抛出受限错误，不传播远程 `err_msg`；总轮询时间受配置限制。
5. 完成后从服务返回的 HTTPS `full_zip_url` 分块下载，下载总字节和必要 ZIP 成员解压大小均受上限约束。客户端拒绝非 ZIP、重复/缺失 JSON、非法根类型、非 HTTPS 外部地址和不匹配的批次结果。
6. `MinerUDocumentIRNormalizer` 使用客户端提供的版本元数据，把布局、目录、标题、正文、表格、页码、bbox 与 JSON Pointer 转换成既有 `DocumentIR v2.0`。解析器继续以稳定名称保存 `middle.json`、`content_list.json` 和 `document_ir-v2.0.json`，下游证据规则无需感知 SaaS 文件名变化。

# DOCX 招标目录本地兜底识别设计

## 设计方案

DOCX 章节识别继续优先使用现有 `DocumentIR INDEX` 目录提取流程；只有文件格式为 DOCX 且主流程没有得到任何目录候选时，才调用本地 OOXML 兜底提取器。主流程已有候选、PDF 文件以及 LLM 返回 `UNKNOWN` 都不会触发该 DOCX 专用兜底。该步骤返回空后，DOCX 与 PDF 一样进入共用正文 `TITLE` 末级兜底。OOXML 适配器从同一 MinIO 对象重新下载 DOCX，在受限临时文件中读取 OOXML，不上传 MinerU，也不调用其他外部解析服务；数据库表、HTTP 契约和任务状态模型均不变。

OOXML 行证据按正文顺序记录推算页码、来源指针以及零基、左闭右开的全文字符偏移。字符流统计正文可见文字、空格、Tab，并为每个逻辑行（包括空行）计一个换行符，不统计 XML 标签、样式和删除文本。分页证据仍来自 Word 的 `w:lastRenderedPageBreak`、手工分页符、段落 `pageBreakBefore`、非连续分节符和 `docProps/app.xml` 声明页数；渲染分页符存在时标记可信，否则只有声明页数与推导页数完全一致才标记可信。`pagination_reliable` 只用于诊断，不参与目录字符窗口判断。

兜底只在前 3000 个字符中寻找独立成行、Unicode NFKC 规范化后等于“目录”的标记；标记两字必须完整落入窗口，即行文本结束偏移不得大于 3000。找到标记后从下一条有效行开始逐行记录，目录内容可越过字符窗口继续读取；纯空白、纯标点和纯页码行跳过。每行沿用章节目录语法解析，去除点线和尾部页码，但保留“第一章、1.2”等章节标识以及标题内部数字。首条候选的比较键忽略空白和标点，保留章节标识与标题内数字；在后续正文再次出现相同比较键时停止，重复正文行不纳入目录。若任一非空目录行无法可靠解析或首条候选未在正文重现，则整份兜底结果作废，不把不完整目录发送给 LLM。

兜底成功后，每个物理行作为一个目录候选并保留 OOXML 来源指针；原始行证据同时保留推算页码和字符偏移。DeepSeek Prompt v1.1 接收通用“目录候选”而不是限定“一级目录”。语义不确定仍保存为 `NEEDS_HUMAN_REVIEW`；本地下载、ZIP 或 OOXML 技术错误继续记录受限的 `DIRECTORY` 阶段错误，不在日志或异常中暴露原始文档内容。

## 运行逻辑流程

1. Worker 按既有路由在本地解析 DOCX，生成 `DocumentIR` 并持久化页数；主目录提取器首先只消费 `INDEX` 块，行为与既有方案一致。
2. 主目录候选非空时直接进入 LLM 选择；候选为空时检查格式，只有 DOCX 才调用本地前 3000 字符目录兜底，PDF 跳过该格式专用步骤并等待共用正文标题兜底。
3. 本地兜底从同一对象存储键重新下载源 DOCX，复核文件格式和 OOXML 必需成员，并读取文档段落、表格、分页节点与应用属性；整个过程不经过 MinerU。
4. OOXML 提取器按文档顺序生成带推算页码、字符起止偏移和来源指针的行证据；正文、空格、Tab 与每个逻辑行的换行符均参与字符累计。分页一致性继续计算为独立诊断字段，证据不足不会阻止字符窗口规则执行。
5. 提取器仅检查全文前 3000 个字符是否存在完整落入范围的独立“目录”标记。未找到标记时返回空；找到后逐行过滤空白、纯标点和纯页码，规范化页码点线并解析章节候选，后续候选不受 3000 字符窗口限制。
6. 第一条有效候选建立忽略标点和空白、但保留章节标识与标题内数字的正文比较键。提取器继续跨页读取，直至正文再次出现相同键；该重复行被排除，之前每个有效物理行成为一个候选。遇到不可解析行或直到文档结尾仍未重现时，丢弃全部暂存候选。
7. DOCX 字符窗口目录兜底非空时按原顺序交给 DeepSeek，且不再读取 TITLE；结果为空时才遍历既有 `DocumentIR TITLE` 块，统一过滤出包含“第 x 章/部分/节”的条目并保留来源块定位，不执行目录顶层筛选，普通编号 TITLE 和普通正文不会进入候选。
8. 最终候选非空时交给 DeepSeek 严格结构化选择；LLM 返回合法章节标识时完成任务，返回 `UNKNOWN` 时进入人工复核，且不会再次执行兜底。最终候选为空时保存为 `NEEDS_HUMAN_REVIEW`；目录提取技术异常按既有错误分类保存为 `FAILED/DIRECTORY`。重复领取和租约写回仍受原任务 owner 与 deadline 约束。

# MinerU 指定 PDF 目录控制台集成测试设计

## 设计方案

`tests/integration/test_mineru_tender_directory_console.py` 是只验证 MinerU PDF 可信目录范围的真实远程集成测试。测试默认读取指定的医疗设备采购招标 PDF，也允许通过 `MINERU_DIRECTORY_TEST_PDF` 覆盖本地路径，并要求 `RUN_INTEGRATION_TESTS=1` 才创建官方 MinerU 解析任务。测试直接复用生产 `MinerUApiClient`、`MinerUDocumentIRNormalizer` 与 `TenderSectionCatalogExtractor`，只输出统一文档页数、物理页 1–3 清洗后的可信顶层目录数量以及被忽略的后续 INDEX 块数量，不调用 PostgreSQL、MinIO、DeepSeek，不持久化原始 JSON，也不输出 Token、普通正文或完整解析产物。

本地路径在远程调用前必须存在且扩展名为 PDF；`MINERU_API_TOKEN` 缺失时测试跳过。MinerU 基础地址、模型、语言、OCR、公式、表格、连接与读取超时、上传超时、任务轮询上限、结果大小、有界重试和退避全部来自项目 `Settings`，测试不复制或削弱生产网络边界。前三页可信目录允许为空；测试验证任何返回候选都能追溯到物理页 1–3 的 INDEX，并明确禁止已知的第 14 页 `2.17`、`2.18` 假目录进入结果。

## 运行逻辑流程

1. pytest 收集测试后先检查真实集成测试开关；测试启用时优先读取 `MINERU_DIRECTORY_TEST_PDF`，未配置则使用具名默认 PDF 路径，并在任何网络请求前校验文件存在及 `.pdf` 扩展名。
2. 测试读取项目 `.env` 配置；MinerU Token 缺失时安全跳过，存在时按生产配置构造官方 v4 客户端，不在控制台或异常中展开密钥。
3. 测试以二进制只读流把本地 PDF 交给 `MinerUApiClient.parse_pdf`；客户端负责创建批次、签名上传、轮询、受限下载、必要 ZIP 成员校验以及对可重试请求执行有上限退避。
4. 官方返回的布局 JSON 和内容列表由 `MinerUDocumentIRNormalizer` 转换为统一 `DocumentIR`；测试把完整 `DocumentIR` 交给正式 `TenderSectionCatalogExtractor.extract`，仅从物理页 1–3 的 MinerU `INDEX` 块执行目录行清洗、顶层判断和章节标识去重，不启用正文 `TITLE` 或 LLM 兜底。
5. 控制台依次打印文档名、物理页数、前三页可信目录数量、被忽略的后续 INDEX 块数量和每条“章节标识 + 标题”；最后断言页数为正、每个候选来源块均属于前三页可信集合，且结果不包含 `2.17`、`2.18`。测试完成后内存中的原始响应随进程释放，不写业务数据库、对象存储或本地解析产物。

# DOCX 指定文档标题控制台集成测试设计

## 设计方案

`tests/integration/test_docx_title_console.py` 是本地真实文件驱动的标题诊断测试。测试默认读取指定的医疗设备采购招标 DOCX，也允许通过 `DOCX_TITLE_TEST_DOCUMENT` 覆盖绝对路径，并要求 `RUN_INTEGRATION_TESTS=1` 才执行。测试直接复用生产 `DocxDocumentParser` 及其内部 `DocxOOXMLExtractor`，只选择统一 `DocumentIR` 中类型严格等于 `DocumentBlockType.TITLE` 的全部标题块，按照原始文档顺序逐行输出块的 `text`；不把 `INDEX`、`TEXT`、`LIST` 或 `TABLE` 内容自行转换为标题，也不复制生产标题识别规则。

测试内 `_LocalReadOnlyStorage` 以固定大小缓冲区把本地文件流式提供给解析器，并对解析器请求的对象键执行一致性校验；`put_json` 仅返回稳定的测试对象键并丢弃内存中的序列化载荷，因此不访问 PostgreSQL、MinIO、MinerU 或 DeepSeek，不写本地解析产物，也不修改业务数据。路径不存在、不是普通文件或扩展名不是 `.docx` 时在解析前明确失败；解析后标题集合为空或任一标题文本为空时测试失败，避免无有效控制台结果却误报通过。测试复用项目现有 `python-docx`、`lxml` 和 `pytest` 依赖，不引入新依赖，不修改数据库、HTTP/OpenAPI 契约或生产解析行为。

## 运行逻辑流程

1. pytest 收集测试后检查 `RUN_INTEGRATION_TESTS=1`；启用时优先读取 `DOCX_TITLE_TEST_DOCUMENT`，未配置则使用具名默认 DOCX 路径，并校验文件存在及扩展名。
2. 测试流式计算真实文件的 SHA-256，以规范化绝对路径 URI 生成稳定 UUID，构造只读 `OriDocument` 快照；DOCX 结构分页无法可靠映射物理页，因此 `page_count` 保持为空。
3. `DocxDocumentParser` 通过本地只读存储端口取得源文件，调用生产 OOXML 提取器校验压缩包并读取 `word/document.xml` 和样式信息，生成结构分页的 `DocumentIR v2.0`；派生 JSON 只保留在当前调用返回值中。
4. `_title_blocks` 依次遍历 `DocumentIR.pages` 和每页 `blocks`，保留生产解析器已经判定为 `TITLE` 的全部块，不对文本执行二次语义猜测、去重或重排。
5. 控制台输出固定分隔线和“DOCX 解析后的全部标题文本”，随后逐行打印每个标题的原始 `text`；最后断言标题元组非空且每条标题去除首尾空白后仍非空。
6. 运行命令为 `$env:RUN_INTEGRATION_TESTS="1"`、`$env:PYTHONIOENCODING="utf-8"` 后执行 `.\.venv\Scripts\python.exe -m pytest tests/integration/test_docx_title_console.py -s -v --no-cov`。测试仅产生控制台输出和 pytest 进程内临时状态，结束后不保留业务或解析产物。

# MinerU 指定 PDF 全部标题控制台集成测试设计

## 设计方案

`tests/integration/test_mineru_title_console.py` 是指定本地招标 PDF 的真实 MinerU 标题诊断测试。测试默认读取“2026年医疗设备采购项目（第一批医疗设备）招标文件（2026022702）.pdf”，也允许通过 `MINERU_TITLE_TEST_PDF` 覆盖路径，且只有显式设置 `RUN_INTEGRATION_TESTS=1` 才会上传文件并创建官方 MinerU 任务。测试使用项目生产 `MinerUDocumentParser + MinerUApiClient + MinerUDocumentIRNormalizer` 全文解析链路，只选择统一 `DocumentIR` 中严格等于 `DocumentBlockType.TITLE` 的块，不把 `INDEX`、普通正文、列表或表格推断成标题，不去重、不重排，确保控制台输出覆盖 MinerU 识别到的全部标题。

测试内 `_LocalReadOnlyStorage` 仅以固定缓冲区把本地 PDF 流式提供给生产解析器，并校验解析器请求的对象键；三个派生 JSON 的 `put_json` 调用只返回稳定测试键并丢弃载荷，因此不写 PostgreSQL、MinIO 或本地解析文件，也不调用 DeepSeek。MinerU Token、官方 API 地址、模型、语言、OCR、公式、表格、连接/读取/上传/任务超时、结果大小、重试与退避全部来自项目 `Settings`，测试另用 `MINERU_TITLE_TEST_TIMEOUT_SECONDS` 提供全流程总超时，默认值为 1800 秒。控制台为每个标题打印顺序号、物理页、MinerU 标题级别和完整文本；缺失 Token 时安全跳过，路径非法、远程任务失败、响应契约错误、标题集合为空或标题文本为空时明确失败。该测试不新增依赖，不修改数据库、HTTP/OpenAPI 契约或生产解析行为。

## 运行逻辑流程

1. pytest 收集测试后检查 `RUN_INTEGRATION_TESTS=1`；启用时优先读取 `MINERU_TITLE_TEST_PDF`，未配置则使用具名默认 PDF 路径，并在任何远程调用前校验文件存在及 `.pdf` 扩展名。
2. 测试流式计算真实文件 SHA-256，用规范化绝对路径 URI 生成稳定 UUID，构造 `TENDER_DOCUMENT` 类型的只读 `BidDocument` 快照；本地存储适配器只实现生产解析器需要的下载和派生 JSON 端口，源文档上传端口被显式禁止。
3. 测试读取 `.env` 和项目设置；Token 缺失时跳过，存在时完全按生产参数构造 `MinerUApiClient`，再注入 `MinerUDocumentParser`。外层 `asyncio.timeout` 约束完整解析耗时，客户端内部继续负责精确的请求超时、有界重试、批次创建、签名上传、任务轮询、受限 ZIP 下载和响应校验。
4. `MinerUDocumentParser` 把源 PDF 流式写入受限临时文件并调用官方 MinerU；返回的内容列表与布局 JSON 经 `MinerUDocumentIRNormalizer` 转为物理分页的 `DocumentIR v2.0`，临时文件在解析调用结束时自动释放，派生 JSON 不落盘。
5. `_located_titles` 依次遍历 `DocumentIR.pages` 和每页 `blocks`，保留每个 `TITLE` 块及所在物理页；重复文本仍各自输出，标题级别和完整文本直接来自标准化结果，不执行二次标题识别。
6. 控制台先打印文档名、98 个物理页和 171 个标题总数，再按文档顺序输出每条标题的页码、级别和文本；最后断言物理页数为正、标题集合非空、每条标题文本非空且类型仍为 `TITLE`。真实验收命令为 `$env:RUN_INTEGRATION_TESTS="1"`、`$env:PYTHONIOENCODING="utf-8"` 后执行 `.\.venv\Scripts\python.exe -m pytest tests/integration/test_mineru_title_console.py -s -v --no-cov`。

# 招标文件医疗设备信息库设计

## 设计方案

设备信息库只为 `TENDER_DOCUMENT` 建立，复用已经持久化的设备参数章节结论和 `DocumentIR`，不重新调用 MinerU。现有 `bid_device_library_extractions`、`bid_tender_devices`、`bid_tender_device_facts` 以及 `TEXT_SEGMENTS / TABLE_FALLBACK` 公开契约保持不变；本次不新增迁移。设备原文名称、原子事实、冲突状态和来源引用继续由 PostgreSQL 权威保存，名称规范化只用于同文档归并，不覆盖展示原文。

章节正文定位继续优先复用可信 `TITLE` 和 DOCX bookmark。对于物理分页 PDF，只有当 `TITLE` 无法定位时，才允许 `content_list.json` 中来源指针严格符合 `/<块序号>/table_caption/<序号>`、块类型仍为 `TEXT`、且整行首尾锚定为完整“第 N 章/节等 + 非空标题”的 MinerU `table_caption` 参与边界匹配。起点必须与选中章节标识逐字规范化相等且全篇唯一；终点可以是下一同语义单位的可信 `TITLE` 或同样严格的唯一 `table_caption`，终点块本身不进入设备证据区间。同一章节标识出现于多个可信边界块时保留 `SECTION_BOUNDARY_UNRESOLVED`，不得按首次出现猜测。普通 PDF 文本、“详见第四章”一类包含式引用、错误 artifact/source pointer、结构分页文档和非完整标题均不能冒充边界。

解析采用严格互斥的三级优先级。第一层对普通非表格行提取所有包含字面量“附表”的文本，不再把“标的”当作该层关键词；PDF 的 MinerU `table_caption` 会在对应 TABLE 前规范化为独立 TEXT，使独立表题与 DOCX 正文遵循同一规则。MinerU 还可能把几十个附表合并成一个超大 HTML TABLE，因此表格内部额外只接受去空白后以“附表”开头的逻辑行作为附表标题，并按原始单元格顺序无分隔拼接断裂名称；“技术要求详见附表一”等引用行不会被误当成标题或分段边界。所有候选按文档顺序交给设备名识别，只要任一行识别到设备名就锁定附表表格路径，不再运行标题/粗体或全表兜底。

普通正文或 PDF `table_caption` 的单设备行绑定其下方第一张表，并只取表首到首个内嵌附表标题之前的逻辑行；内嵌附表行则取该行之后到下一个以“附表”开头的逻辑行之前作为独立参数子表，原始 `cell_id`、逻辑行列与来源引用均保持不变。无后续表记录 `ANNEX_TABLE_MISSING`，多个外部候选绑定同一完整表时整组记录 `ANNEX_TABLE_SHARED` 且不猜测归属；同一物理大表内边界不同的附表切片使用不同绑定 ID，不构成共享冲突。单行多设备只记录人工复核，其他唯一绑定仍可形成部分结果。附表事实使用原文设备名作为控制字段，参数子表转换为 Markdown 后分批提取，数据库路径沿用 `TABLE_FALLBACK`。

第二层只在不存在附表行或全部附表行均为业务 UNKNOWN 时执行。DOCX 候选由 `TITLE` 与可唯一映射的有效整行粗体组成；PDF 因 `DocumentIR` 没有可靠字体证据而只使用 `TITLE`，不引入 PDF 字体启发式依赖。TITLE 设备区间从设备名行开始，结束于下一设备名或下一个同级/更高级 TITLE；粗体设备行继承此前最近父 TITLE 的层级并使用相同边界。设备名起始行保留为证据，使同一行的真实参数可以被提取，但与目标设备名完全相同的单独陈述会被过滤。区间内表格必须先解析为 Markdown，非法表格进入人工复核。只要本层识别出任一设备名就不再运行全表兜底，数据库路径为 `TEXT_SEGMENTS`。

第三层只在前两层均无设备名时遍历章节全部表格。DOCX OOXML 提取阶段先把 `w:gridSpan` 横向合并和 `w:vMerge` 纵向合并展开为重复逻辑值，结合 `gridBefore/gridAfter` 补齐边缘空位，并用显式首尾管道保留首列或末列空单元格；因此后续管道表解析不会把真实三列表误判为不等宽网格。HTML 或管道表再还原为矩形逻辑网格，colspan/rowspan 展开后的逻辑单元格继续指向原始行列来源；Markdown 序列化会转义反斜杠、竖线和换行。表头 LLM 只接收第一逻辑行的 `control + table_markdown`，不发送 `evidence_cells`，并且只返回 `CONTAINS_PARAMETERS / DOES_NOT_CONTAIN / UNKNOWN` 三态 verdict，不承担证据字段定位。明确包含参数后，应用把第二逻辑行的全部非空单元格交给强制二态交叉引用 LLM；明确不包含参数或 `HAS_REFERENCE` 的表跳过，表头 `UNKNOWN`、不足两行、第二行全空或非法网格进入人工复核，交叉引用非法第三态则按响应契约错误拒绝。

确认包含参数且不跳转的表先独立识别设备原文名、来源单元格和零基逻辑行号，不再同时提取事实。设备名必须逐字存在于引用单元格，行号必须与引用单元格一致。应用在所有分批结果合并后执行全表约束：任意连续三条逻辑数据行最多一个设备名；相邻设备行距离小于三行时整表记录 `TABLE_DEVICE_THREE_ROW_CONFLICT`。设备标记缺失记录 `TABLE_DEVICE_NAME_UNKNOWN`，重叠分批对同一行给出不同设备则记录 `TABLE_DEVICE_ROW_CONFLICT`。

通过设备名校验的表从每个设备名行切到下一设备名行之前，并为每段重复原表头；首设备名前的数据行按已确认规则直接忽略，不自动归属且不产生复核项。事实分批始终保留表头，兜底切片还在每一批重复目标设备名行。除只做三态判断的表头操作外，交叉引用、表格设备名和表格事实用户消息继续包含 `control`、真实 `table_markdown` 和扁平 `evidence_cells` 白名单；Markdown只表达结构，设备名和事实的 source ID 必须引用白名单单元格。表头字段因此只在 Markdown 中出现一次，不再为无需来源输出的判定重复占用 Prompt。

PDF 表格识别服务可能把视觉上的三列表误还原成十余列：一部分是 `colspan/rowspan` 展开值，一部分是相邻单元格中仅空白位置不同的同一长文本。所有表格 LLM 调用前统一生成只读展示网格：相同原始 `origin_cell_id` 的展开副本只保留首个；相邻且去空白后逐字相同的长文本只保留首个，短值即使相同也保留，且禁止模糊相似去重。该投影视图不修改底层来源网格、逻辑行号或保留单元格 ID；Markdown 和 `evidence_cells` 必须从同一投影视图产生，投影后不等宽的行在 Markdown 右侧补空格形成矩形，证据列仍映射回原始来源。由此减少重复 Prompt 和重复事实，同时保持来源白名单、表头证据列、切片边界及数据库来源引用可审计。

DeepSeek 端口拆为六类非思考 JSON Output：候选行设备识别、文本区间事实、表头参数判定、第二行交叉引用、表格设备名识别、指定设备表格事实。审计版本键为 `identify_lines / text_facts / table_header / cross_reference / table_device_names / table_facts`；候选行和文本事实为 `2.0`，表头纯 verdict 契约和完整第二逻辑行交叉引用为 `2.2`，表格设备名为 `2.1`，指定设备表格事实为 `2.3`。`table_facts` 的控制字段明确声明目标设备与当前切片的归属已由程序确定；附表绑定表内设备名单元格为空时，模型仍须从其他证据单元格提取事实，不得反向要求证据单元格重复设备名。带编号参数必须机械复制完整连续原文，不得删除条目前导编号、空格或标点，无法逐字复制时不输出。每种操作显式规定根对象、空结果和全部允许枚举；`KEY_VALUE` 只用于明确字段和值关系，普通描述保持逐字 `STATEMENT`。代码拒绝根数组、额外字段、漏项、越界 ID、改写设备名、错误行号、非连续原文和截断输出。只有传输错误及 429/5xx 使用显式超时和有界指数退避，响应契约错误不重试；日志、数据库和 API 不保存完整 Prompt、模型原始响应或敏感正文。

同名设备的多个可信区间或表格切片按首次出现顺序归并；任一区间没有有效事实时整台设备不发布，其他完整设备仍能随 `NEEDS_HUMAN_REVIEW` 部分发布。指定设备表格事实的单批响应若违反 JSON、来源白名单或连续原文契约，记录不含正文的 `FACT_SOURCE_CONTRACT_REJECTED`，不重试该批，继续后续批次和其他设备；该不完整设备整体不发布，已完成设备仍按原事务原子入库。相同属性的不同原值全部保留并标记 `CONFLICT`，不覆盖证据。表格和文本分批都按完整序列化消息字符数计算，不截断候选行、逻辑行或单元格；单个不可分项目超限作为受限技术失败。

仓储继续通过 `FOR UPDATE SKIP LOCKED`、随机 owner、租约、心跳和每次领取递增 generation 保证排他处理。最终短事务重新核对任务、owner 与 generation，删除旧设备子树并原子插入新结果。由于设备和事实 ORM 未建立 relationship，同一事务显式先 flush 全部父设备，再插入事实，避免数据库先执行子表外键；任一步失败仍整体回滚。迟到 Worker 不能覆盖新代次，数据库不可用时不伪造失败状态。

## 运行逻辑流程

1. 招标文件新上传、同内容幂等上传或历史空类型补填完成后，在文件名 advisory lock 所在事务中先幂等创建章节任务，再以文档 ID 幂等创建 `WAITING_FOR_SECTION` 设备库任务；`DEVICE_PARAMETER_DOCUMENT` 的章节与设备库字段均为空。上传响应增加可空 `device_library_analysis_id` 和 `device_library_status`，不改变既有章节字段语义。
2. 设备库 Worker 按文档 ID 关联章节任务，只领取对应章节为 `COMPLETED` 的等待任务或租约过期任务；领取事务写入 owner、deadline、attempt，并递增 generation 后立即提交。心跳使用独立短事务按任务、owner 和 generation 续租。
3. 应用读取章节的 `document_ir_object_key`，通过受限流式对象读取器校验最大字节数、JSON 和 `DocumentIR` Pydantic 契约。章节正文起点优先使用正文 `TITLE` 或 DOCX bookmark；物理分页 PDF 在这些来源缺失时，才以 `content_list.json` 的可信来源指针校验首尾锚定的完整 `table_caption` 标题，并要求选中标识全篇唯一。终点按同一语义单位或编号体系和深度确定，可来自可信 `TITLE`，也可来自同样严格且唯一的 PDF `table_caption`；重复边界、包含式引用或来源不可信时直接以 `SECTION_BOUNDARY_UNRESOLVED` 进入人工复核，无下一边界才取到文末。
4. DOCX 从 MinIO 读取源 OOXML 并映射有效粗体；PDF 直接跳过粗体，但仍完整执行附表、标题和表格兜底三级方案。DOCX 表格文本在生成 DocumentIR 时展开横向、纵向合并单元格并保留边缘空单元格；PDF 规范化阶段把 `table_caption` 作为 TABLE 前的普通文本证据保留。应用提取普通附表行以及 PDF 表格内以“附表”开头的逻辑标题行并调用候选设备识别：任一命中即进入附表表格路径；外部表题绑定首张后续表，内嵌表题按下一个附表标题截取参数子表，绑定冲突、缺表和单行多设备形成复核码。唯一绑定切片先生成去除确定性视觉副本的 LLM 展示网格，再由同一网格产生 Markdown 和证据白名单，最后按已确定目标设备提取事实；即使表内设备名列为空，也从切片的其他白名单单元格提取参数。
5. 附表全部 UNKNOWN 时才提取 TITLE/粗体候选。每个设备标记到下一设备或同级/更高级 TITLE 之间形成独立区间，起始行包含在证据中，区间表格先转 Markdown；单行多设备只作为边界，完整单设备区间分批提取文本事实。
6. 标题/粗体仍无设备时才运行全表兜底。每张表先对原始来源网格建立只读展示投影；第一逻辑行只以 Markdown 发送给表头 LLM 并取得三态 verdict，不发送或接收证据字段。明确包含参数后，把完整第二逻辑行的非空单元格用于跳转判定，再依次执行 Markdown 设备名识别、全表三行窗口校验、按设备行切表和指定设备事实提取；UNKNOWN 与结构异常进入人工复核，明确不包含或跳转的表跳过。
7. 六类 LLM 调用均在数据库事务外执行。所有表格调用由同一展示网格同时生成 Markdown 和证据白名单，适配器再根据原始来源网格验证每个名称、行号、键、值、原句和 source ID；分批只发生在完整候选行或完整表格逻辑行边界，兜底事实批次重复表头及设备名行。表格事实的单批契约拒绝不重试，编排器标记当前设备不完整后继续其余批次和设备；网络或基础设施错误仍按原技术失败边界传播。
8. 编排器合并同名设备、过滤无事实或不完整设备、标记同键异值冲突，并为可发布设备和事实生成连续序号。没有复核问题时生成 `COMPLETED`；存在复核问题时生成 `NEEDS_HUMAN_REVIEW` 并保留其他完整设备，`partial` 由实际已发布设备自动反映。
9. 仓储短事务重新核对 owner 与 generation，删除旧结果，先插入并 flush 父设备，再插入事实并更新任务终态；提交后 API 继续按原分页和 OpenAPI 契约查询设备、事实、来源和复核状态，只有 `FAILED` 允许重试。

# 招标文件解析到设备事实入库控制台端到端测试设计

## 设计方案

`tests/integration/test_bid_document_parsing_persistence_e2e.py` 提供 `TestBidDocumentParsingPersistenceE2E`，由 `BID_DOCUMENT_E2E_TEST_DOCUMENT` 接收用户指定的 PDF 或 DOCX 绝对路径，在一个 pytest 用例内执行“源文件上传与任务入库、招标章节解析、章节 DeepSeek 选择、设备信息提取、设备与原子事实入库”的完整纵向链路。测试直接组装生产 `UploadBidDocumentHandler`、`RunBidDocumentSectionAnalysisHandler` 和 `RunBidDeviceLibraryExtractionHandler`，使用真实 PostgreSQL、MinIO、PDF MinerU、DOCX OOXML 与 DeepSeek 适配器，不构造假的 `DocumentIR`、章节候选、设备或事实。测试不经过 HTTP 层，不改变 FastAPI、OpenAPI、数据库迁移或生产端口契约。

每次运行生成随机 `run_id`、唯一上传文件名和只属于本次运行的 MinIO 桶；源文件字节保持不变，唯一文件名只用于避免复用历史终态分析。任何上传或对象存储副作用前，测试读取 `alembic_version` 并通过 PostgreSQL `to_regclass` 核对完整链路所需的五张表；缺表时输出当前版本、要求版本 `20260824_25`、缺失表清单和 `alembic upgrade head` 命令，不把迁移缺失包装成章节仓储失败，也不由测试自动修改数据库结构。测试仍使用配置中的 PostgreSQL，但章节与设备库任务不调用会领取任意最早记录的 `claim_next`，而是在短事务中以精确任务 UUID、初始状态和空租约为条件模拟生产领取字段更新，因此不会修改共享库中的其他排队任务。章节任务记录 owner、deadline、attempt 和 version；设备库任务同时进入 `EXTRACTING` 并递增 generation，后续最终发布仍由生产仓储按 owner 与 generation 执行迟到写保护。运行期间要求停止两个招标 Worker；若任务已被抢占，定向领取条件不成立并明确失败。

控制台跟踪器只包装生产解析器、受限设备编排观察端口和 LLM 端口。解析跟踪输出实际解析器、文件格式、页数以及三个派生对象键；章节跟踪输出清洗后的候选和生产适配器完成严格 JSON、Pydantic 与候选白名单校验后的章节结果；设备编排观察器只输出正文起止页、`TITLE/TABLE_CAPTION` 边界来源、附表候选数、TITLE/粗体候选数、最终互斥分支、数据库路径和章节内表格数。因此候选数为零或章节边界失败时也能看见实际执行阶段，同时不会把正文、表格或 Prompt 写入阶段日志。设备库 LLM 跟踪按批次输出候选行设备识别、文本区间事实、表头参数判定、第二行交叉引用、表格设备名识别和指定设备表格事实六类已校验结构化结果。默认不输出完整 Prompt；只有本地运行者确认招标正文允许展示并显式设置 `BID_DOCUMENT_E2E_PRINT_LLM_INPUT=1` 时，章节跟踪器才使用生产提示词构造器输出实际 system/user message，设备诊断适配器则在生产 `_request` 接收到最终字符串后原样输出同一组 message content，从而避免测试重组提示词产生漂移。该诊断不输出 API Key、Authorization、请求头、DeepSeek 原始响应信封或思考内容。测试使用生产设备 LLM 的诊断子类，成功路径完全复用生产 `_parse`；生产解析返回结构契约错误时，从同一响应中区分响应信封、`message.content` JSON 语法和 Pydantic 字段错误，输出最多 20000 个字符的模型 `message.content`，并以 `include_input=false` 打印不含原文输入值的校验位置和错误类型。响应通过结构校验但区间或表格事实随后未通过生产来源忠实度校验时，诊断子类只缓存并输出本次调用的受限 `message.content` 和受限错误类型，不输出引用来源全文，也不会把上一次响应误认为本次结果。Windows 控制台若无法编码 PDF 原文中的上标或生僻字符，只在诊断输出层把不支持字符转为反斜杠转义，不改变内存事实或数据库原文，避免打印副作用中断流水线。设备应用把未受限处理的 JSON 契约、来源校验和内部编排异常统一包装为 `LLM_EXTRACTION_FAILED` 时，测试还记录最后开始的 LLM 操作及批次，并只展开包装异常的直接原因类型和最多 500 个规范化字符；不递归展开可能携带原文输入的深层异常。最终验收从全新数据库会话分页回读章节、设备和事实，核对文档页数、DocumentIR 键、设备事实计数、事实状态和来源定位，证明结果已经提交而不是仅停留在内存。

测试默认总超时为 1800 秒，可由 `BID_DOCUMENT_E2E_TIMEOUT_SECONDS` 覆盖；MinerU 和 DeepSeek 内部继续使用生产配置的单次超时及有界重试。章节 `UNKNOWN` 或空候选保留 `NEEDS_HUMAN_REVIEW`，控制台完成持久化验收后明确终止设备阶段，不伪造成功或技术失败。设备库的 `COMPLETED` 与 `NEEDS_HUMAN_REVIEW` 都是已执行完并入库的语义终态；技术异常按生产 Worker 契约写入受限失败阶段和错误码后使测试失败。无论成功、业务未知、技术失败还是总超时，`finally` 都严格按本次 document UUID 逆依赖删除设备库、章节和文档记录，再删除随机 MinIO 桶；不会按文件名模糊匹配，也不会删除配置中的业务桶。

## 运行逻辑流程

1. pytest 只有在 `RUN_INTEGRATION_TESTS=1` 时启用测试；测试读取 `BID_DOCUMENT_E2E_TEST_DOCUMENT`，未配置时安全跳过，路径不存在、不是普通文件或扩展名不是 `.pdf/.docx` 时在任何外部调用前失败。PDF 额外要求 `MINERU_API_TOKEN`，两种格式都要求 `DEEPSEEK_API_KEY`。
2. 测试生成随机运行标识、合法的唯一 MinIO 桶名和不超过文件名上限的唯一测试文件名，并复制当前 `Settings` 只替换测试桶。随后以只读查询取得数据库当前 Alembic 版本并核对 `bid_documents`、章节任务、设备库任务、设备和事实五张表；缺少任一表立即给出迁移命令并停止。检查通过后才打印源路径、测试文件名、运行标识和桶名，不展开任何密钥。
3. 生产上传用例流式校验指定文件的大小、扩展名、媒体类型、PDF 签名或 DOCX 必需成员并计算 SHA-256，把原始字节写入随机桶，再在文件名 advisory lock 事务中新增 `TENDER_DOCUMENT`、唯一章节任务和等待章节完成的设备库任务。测试要求 `created=true` 并打印三个 ID、初始状态和源对象键。
4. 测试按章节任务精确 UUID 更新租约、owner、attempt 和 version，然后调用生产章节应用用例。PDF 使用带官方配置的 `MinerUDocumentParser + MinerUApiClient`，DOCX 使用 `DocxDocumentParser`，派生 JSON 均写入随机桶的 `bid-section` 前缀；状态观察器在独立短会话中输出实际状态迁移。
5. 章节用例持久化解析产物和页数，按生产顺序执行主目录、DOCX 前 3000 字符目录规则和正文 TITLE 末级兜底。候选非空时跟踪选择器委托真实 DeepSeek，打印候选及已通过唯一字段、候选白名单和 `UNKNOWN` 契约校验的 JSON 输出；解析或 LLM 技术异常按阶段保存受限错误码。
6. 章节结束后测试从新会话回读文档与章节，要求 `document_ir_object_key` 非空且两个页数字段一致，并输出候选、选中编号、模型和 Prompt 版本。只有 `COMPLETED` 且存在唯一章节时继续；`NEEDS_HUMAN_REVIEW` 保持真实结论并使完整设备入库验收失败。
7. 测试按设备库任务 UUID、`WAITING_FOR_SECTION` 和空租约定向进入 `EXTRACTING`，写入测试 owner、deadline、attempt，并递增 generation 与 version。回读得到真实 generation 后构造生产 artifact reader、格式路由字体提取器和设备库应用用例。
8. 设备库用例从随机桶读取已持久化 DocumentIR，定位选中章节正文；严格 PDF caption 命中时控制台先打印起止页和边界来源，再依次打印附表、TITLE/粗体候选数量以及最终互斥分支和章节内表格数，边界歧义则只打印受限复核阶段。DOCX 再读取源 OOXML 计算粗体证据，PDF 跳过字体判断。每次真实 DeepSeek 操作由控制台跟踪器打印用途、批次编号、输入数量摘要和经过来源连续片段校验的结构化输出；显式设置 `BID_DOCUMENT_E2E_PRINT_LLM_INPUT=1` 时还在请求前输出实际 system/user message content，未设置时不展示完整正文，任何模式均不打印请求头和鉴权信息。
9. 生产仓储按 owner 与 generation 原子发布完整设备及事实，语义问题进入可发布部分结果的 `NEEDS_HUMAN_REVIEW`。测试以仓储公开分页方法回读全部设备和事实，核对总数与摘要计数，输出提取路径、partial、复核代码、设备原文名称、事实文本、`CONFIRMED/CONFLICT` 和精确来源引用。
10. 流程退出时，测试先按唯一 document UUID 删除会级联清理设备与事实的设备库任务，再删除章节任务和文档元数据；随后枚举并删除随机桶中的对象和桶本身。真实运行命令为 `$env:RUN_INTEGRATION_TESTS="1"`、`$env:BID_DOCUMENT_E2E_TEST_DOCUMENT="D:\\docs\\招标文件.pdf"`，需要查看完整 LLM 输入且文档允许本地展示时再设置 `$env:BID_DOCUMENT_E2E_PRINT_LLM_INPUT="1"`，随后执行 `.\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_bid_document_parsing_persistence_e2e.py -s -v`。

# 表格参数判定提示词格式修复

## 设计方案

`HEADER_SYSTEM_PROMPT` 使用标准 Python 双引号字符串和显式换行符表达多行判定规则，保留“包含参数、明确不包含、证据不足”三态判定语义，并继续复用 `HEADER_OUTPUT_CONTRACT` 与 `JSON_ONLY_SUFFIX` 约束输出。此次修复不修改用户消息构造、LLM 端口、HTTP/OpenAPI、数据库或部署契约，也不新增依赖。

## 运行逻辑流程

1. Python 导入 `app.agents.bid_device_library_prompts` 时，相邻字符串字面量先拼接成格式合法、带换行规则列表的 `HEADER_SYSTEM_PROMPT`。
2. DeepSeek 表格参数判定调用继续把该系统提示词与 `build_header_prompt` 生成的用户消息组合发送，并只接受 `CONTAINS_PARAMETERS`、`DOES_NOT_CONTAIN` 或 `UNKNOWN` 三态根对象结果。

# 招标参数表关键词单元格与 PDF 视觉兜底设计

## 设计方案

本次变更只替换设备库 `TABLE_FALLBACK` 的设备名定位阶段，附表绑定、正文标题和 DOCX 粗体路径保持原有优先级及事实来源契约。PDF 表格先按物理页组合：只允许相邻页的上一页最后一张表与下一页第一张表连接，二者之间非空 `TITLE/TEXT/LIST/EQUATION/OTHER` 立即断组，页码、目录索引和图片不阻断；同页表、跳页表及 DOCX OOXML 表不合并。组合网格重新编号全局逻辑行，后页表头与首表头经 NFKC 和空白折叠后完全一致时只删除重复展示表头，所有单元格仍保留原 `cell_id`、原块、局部行列、页码和数据库来源引用。单片段可以只有一行，结构完整性统一在组表后按组合表至少两行判断。

表组通过现有参数表三态判定和第二逻辑行交叉引用判定后，程序对去重后的原始视觉格执行 NFKC、忽略空白的“设备名称”包含匹配。存在关键词格时，文本模型只能接收这些格的 `cell_id` 与完整 `text`；适配器要求每个输入格恰好返回一次，设备名逐字存在于本格。任一格只含标签、返回空数组、多个名称或不在数据行时，整组舍弃关键词结果并转视觉；完全没有关键词时不再发送整表 Markdown 查找设备名。连续设备行按确定性规则只保留连续段最后一行，间隔至少一个完整逻辑行的设备同时保留；同一来源行出现不同名称时记录 `TABLE_DEVICE_ROW_CONFLICT`。

PDF 视觉端口只负责返回图片中逐字可见的设备名、原表块 ID 和一基于原解析网格的零基局部数据行号，不提取任何参数事实。PDFium 只渲染表组涉及页面，并按 MinerU 0–1000 归一化 bbox 加受限边距裁剪为内存 PNG；缺失或越界 bbox、页码错误、损坏 PDF 和单图超过 10 MiB 均拒绝。OpenAI Chat Completions 兼容适配器把每个完整表格片段作为一张 `data:image/png;base64` 图片，单次最多四张，超过时按片段分批；控制文本只列块 ID、物理页和局部行数。请求使用独立 `VISION_BASE_URL/VISION_API_KEY/VISION_MODEL`，显式 60 秒超时、最多两次重试、0.5 秒指数退避和 2048 输出 Token；只重试传输错误与 429/5xx，非法 JSON、字段、块白名单和行号越界不重试。图片、Base64、鉴权值、完整 Prompt 和原始响应均不持久化或写日志。

视觉名称无法逐字回匹配 MinerU OCR 单元格时，设备来源保存为物理页、原表块和局部行的行级 `TenderSourceReference`；关键词名称保存精确单元格来源。无论名称来自哪条路径，参数事实仍由现有文本模型从组合网格切片的 Markdown 和单元格白名单提取，并必须通过键、值、陈述及 `source_id` 的逐字来源校验。视觉空结果是业务未知并记录 `TABLE_VISION_DEVICE_UNKNOWN`；DOCX 缺少可用关键词名称时不调用视觉或旧整表设备名模型，记录 `DOCX_TABLE_VISION_UNAVAILABLE`。视觉网络、响应契约、位置或渲染异常统一包装为 `FAILED/VISION`，不把业务未知伪装为技术失败。

数据库继续只使用 `bid_device_library_extractions`、`bid_tender_devices` 和 `bid_tender_device_facts`。迁移 `20260824_25` 为提取任务增加可空 `vision_model_name VARCHAR(128)` 并允许失败阶段 `VISION`；语义终态在同一 owner/generation 保护事务中保存实际调用的视觉模型名，未调用时为 `NULL`。retry 显式删除旧设备子树并清空文本/视觉模型审计值、Prompt、复核和失败字段，再递增 generation；历史终态不自动重算。降级把既有 `VISION` 失败兼容映射为旧版 `LLM` 后再恢复旧约束。Worker 在领取任务前同时校验文本密钥和完整视觉连接三元组，并注入独立视觉端口；最终设备与事实仍按“删旧子树、先设备、flush、后事实”原子发布，迟到 Worker 不能覆盖新代次。

## 运行逻辑流程

1. Worker 读取已完成章节的 `DocumentIR`；PDF 跳过粗体源文件读取，DOCX 仍按原流程提取 OOXML 字体。附表和标题/粗体候选均无设备时才进入 `TABLE_FALLBACK`。
2. 编排器先解析章节内全部有效表格片段，再按物理页、页内首尾位置和中间可见文字规则生成 `TenderTableGroup`。每个组建立组合网格、全局逻辑行及原块局部行到全局行的可逆映射；组合后不足两行才记录网格复核。
3. 每个表组先调用现有表头三态判定；表头 `UNKNOWN` 进入人工复核。明确包含参数后，把组合表第二逻辑行全部非空格交给强制二态交叉引用判定；明确不含参数或要求跳转的组直接跳过，交叉引用非法第三态按响应契约错误拒绝。
4. 程序匹配组合网格中包含“设备名称”的去重原格。命中时只调用关键词格文本接口，并检查逐格完整返回、唯一名称和原格逐字存在；全部合法则直接形成精确单元格设备标记，全程不打开 PDF、不调用视觉。
5. 无关键词或任一关键词格不确定时，DOCX 记录视觉不可用复核并继续其他表组；PDF 第一次需要视觉时才按需打开源对象，此后同次任务复用并回卷同一受限流。视觉适配器在工作线程中渲染当前组、按完整图片分批请求并验证返回块与局部行白名单；空数组形成业务复核，其他异常形成受限 `VISION` 技术失败。
6. 视觉位置映射回组合全局行，并生成不要求 OCR 文本匹配的行级设备来源。同一行冲突整组复核；其余设备按行排序，连续行段只保留最后一行，再以保留行切分组合表。首设备名前的数据不归属任何设备，每个切片重复组合表头和目标设备行。
7. 现有表格事实模型按完整逻辑行分批接收切片 Markdown 与原单元格证据白名单；每条事实必须引用实际包含原文键、值或陈述的单元格。事实契约拒绝使当前设备不完整但不阻断其他设备或表组；同键异值全部保存并标记冲突。
8. 编排器按首次出现顺序合并同名完整设备。无复核码时生成 `COMPLETED`；视觉空结果、DOCX 不可用、行冲突或事实不完整时生成可包含其他完整设备的 `NEEDS_HUMAN_REVIEW`。仓储在一个短事务中核对 owner/generation、删除旧设备、依次写设备和事实，并原子保存文本模型、实际视觉模型及 Prompt 版本。

# 参数表第二逻辑行交叉引用强制二态设计

## 设计方案

参数表第二逻辑行的交叉引用判断只允许 `HAS_REFERENCE` 和 `NO_REFERENCE`。`CrossReferenceVerdict` 删除 `UNKNOWN`，系统提示词和根对象输出契约同步删除第三态，并明确要求模型依据当前行可见文本强制二选一。交叉引用 Prompt 审计版本从 `2.2` 升至 `2.3`，历史提取结果仍保留原版本，数据库结构、HTTP/OpenAPI 契约和表头参数判定的三态语义均不改变。模型若仍返回 `UNKNOWN`，Pydantic 响应契约立即拒绝该结果，沿现有 LLM 契约错误边界失败且不重试，不把不确定结果静默映射成任一业务结论。

## 运行逻辑流程

1. 编排器确认表格包含参数后，提取完整第二逻辑行中的非空单元格并调用交叉引用判断。
2. DeepSeek 接收只包含该逻辑行 Markdown 和证据单元格的输入，必须返回 `{"verdict":"HAS_REFERENCE"}` 或 `{"verdict":"NO_REFERENCE"}` 根对象。
3. 适配器使用二态 `TableCrossReferenceOutput` 校验响应；任何 `UNKNOWN`、额外字段或非法结构均作为不可重试的响应契约错误拒绝。
4. `HAS_REFERENCE` 表示该表要求跳转或参见其他文档位置，当前表组停止后续设备事实提取；`NO_REFERENCE` 表示继续执行设备名称定位、切表和事实提取。

# 设备参数文件按标题分段提取设备信息设计

## 设计方案

设备参数文件使用与招标文件相同的设备库、设备事实和查询接口，但建立独立的解析与提取入口。上传 `DEVICE_PARAMETER_DOCUMENT` 时直接幂等创建 `QUEUED` 设备库任务，不创建章节识别任务；招标文件仍按原流程创建 `WAITING_FOR_SECTION` 任务并等待章节完成。任务状态约束增加 `QUEUED`，失败阶段增加 `PARSER`，提取任务保存 `middle_json_object_key`、`content_list_object_key` 和 `document_ir_object_key` 三个可空解析产物键。迁移为历史设备参数文档幂等补建任务，仓储继续使用唯一约束、租约、owner 和 generation 围栏防止重复处理及迟到 Worker 覆盖结果，重试按文档类型恢复到各自初始状态。

PDF 继续通过 MinerU 生成统一 `DocumentIR`，DOCX 继续通过现有 `python-docx + lxml` 解析器生成同一结构。设备参数 Worker 使用独立的 `bid-device-parameter` 派生产物前缀和格式路由，不依赖招标章节、粗体识别、附表绑定或视觉模型。已有 `document_ir_object_key` 时直接复用；不存在时才解析源文件，按稳定对象键保存中间产物，并以 owner 与 generation 围栏持久化解析键和文档页数。解析器或 MinerU 失败记录 `FAILED/PARSER`，解析产物读取失败记录 `FAILED/ARTIFACT`，LLM 调用失败记录 `FAILED/LLM`；数据库提交失败不伪造任务失败，由租约到期后重新领取。

设备识别只读取 `DocumentIR` 阅读顺序中的非空 `TITLE`，正文、目录文本和表格均不能被程序猜成标题。标题按完整项目分批发送给专用 DeepSeek 提示词，任何标题都不得被截断；模型必须为每个标题 ID 返回且只返回一次结果，设备名必须逐字存在于对应标题，不得补充型号、类别或外部知识。非法 JSON、漏 ID、重复 ID、额外 ID或越界名称均作为响应契约错误拒绝。识别到单一设备名的标题形成设备内容区间，起点在标题之后，终点为下一条识别到任意设备名的标题之前；零设备标题不是边界并保留在当前区间，多设备标题只作为阻断边界且不自动归属，防止内容泄漏给前后设备。同名标题的多个独立区间按规范化名称和首次出现顺序合并，同时保留全部标题来源。

区间内容严格按原始阅读顺序提取。普通块聚合为带来源行白名单的文本批次；遇到表格时先刷新前置文本，再用现有矩形网格解析器恢复逻辑行列，通过 Markdown 序列化表达结构，并把原始 `cell_id` 作为表格事实唯一证据，之后继续处理表后文本。设备参数路径不运行招标文件的表头设备判定、交叉引用、设备行切表、附表绑定或视觉兜底，因为表格归属已经由标题区间确定。事实继续复用招标设备库的逐字原文契约，只允许 `KEY_VALUE` 或 `STATEMENT`，保存来源、顺序和实际提示词版本；同一规范化属性出现不同原值时全部保留并标记 `CONFLICT`，不覆盖任何证据。

确定设备在同一 owner 与 generation 保护的短事务中发布。多设备标题、无设备标题、设备无有效事实、非法表格或事实来源契约拒绝均形成受限人工复核码；受影响设备不发布，其他事实完整的设备仍可发布，任务终态为 `NEEDS_HUMAN_REVIEW` 并准确反映部分结果。所有设备都确定且有事实时终态为 `COMPLETED`；完全没有可发布设备时仍保留业务复核结果而不伪造技术失败。公开上传响应、设备列表、事实分页和失败重试继续复用现有 `/device-library`、`/facts` 和 `/retry` 契约，OpenAPI/Scalar 同时展示两类文档、`QUEUED` 状态和 `PARSER` 失败阶段。

## 运行逻辑流程

1. 上传用例完成文件校验和对象存储后，在文档事务中按类型创建分析任务：招标文件创建章节任务和 `WAITING_FOR_SECTION` 设备库任务；设备参数文件只创建 `QUEUED` 设备库任务。上传响应返回非空 `device_library_analysis_id`、`device_library_status=QUEUED` 和设备参数解析已排队消息。
2. 设备参数 Worker 只领取 `DEVICE_PARAMETER_DOCUMENT`，招标设备 Worker 只领取 `TENDER_DOCUMENT`。领取事务写入随机 owner、租约、attempt 并递增 generation，后台心跳用相同 owner 与 generation 续租。
3. 应用校验文档类型。存在 DocumentIR 对象键时通过受限对象读取器复用；否则按扩展名路由到 MinerU PDF 或 DOCX 解析器，上传稳定派生产物、围栏保存三个对象键，并更新 `bid_documents.page_count`。
4. 应用展平 DocumentIR，按页和块顺序提取全部非空 TITLE，按照完整标题边界控制 Prompt 大小并分批调用设备参数标题识别接口。合并结果前校验每个标题 ID 的完整性、唯一性和设备名逐字来源。
5. 分段器把所有识别到设备名的标题作为半开边界。单设备标题产生标题后至下一设备标题前的区间；普通零设备标题随当前内容保留；多设备标题只截断相邻区间并记录复核；重复同名标题产生多个待合并区间。
6. 编排器逐块处理每个设备区间。普通文本按完整来源块分批提取，表格解析为逻辑网格和 Markdown 后按完整逻辑行分批提取；每个表格事实 source ID 必须回指原始单元格，每个文本事实必须回指包含逐字原文的来源块，任何来源越界或改写均拒绝该批。
7. 编排器按规范化名称合并同名区间和标题来源，按文档首次出现顺序排列设备与事实；相同属性的不同原值统一标记冲突。无事实、非法表格或契约拒绝的设备被排除，确定设备继续形成部分发布结果。
8. 仓储在短事务中再次核对任务、owner 和 generation，删除旧设备子树，先写入并 flush 设备，再写入事实，最后原子保存终态、解析产物键、模型和提示词版本。失败任务只能通过现有 retry 接口恢复；设备参数恢复为 `QUEUED`，招标文件恢复为 `WAITING_FOR_SECTION`。

# 设备参数文档控制台端到端测试设计

## 设计方案

新增 `tests/integration/test_device_parameter_document_console_e2e.py`，通过 `DEVICE_PARAMETER_E2E_TEST_DOCUMENT` 接收用户指定的 PDF 或 DOCX 绝对路径。测试不访问 PostgreSQL、MinIO 或 HTTP 业务接口：本地只读存储适配器把源文件流式交给正式解析器并丢弃派生 JSON 写入，内存文档仓储和设备库仓储只承接生产应用用例的页数、解析产物及终态发布副作用。PDF 完整复用 `MinerUApiClient + MinerUDocumentParser`，DOCX 完整复用 `DocxDocumentParser`，设备标题分段、文本事实、表格事实、来源校验、冲突判定和人工复核继续由 `RunDeviceParameterLibraryExtractionHandler` 执行，不复制业务判断。

真实文本模型按设备参数 Worker 的 DeepSeek 地址、模型、超时、重试、输出 Token 和输入字符上限组装。诊断子类只在请求边界接收生产适配器即将序列化的最终 system/user message，不修改 Prompt 或响应；控制台跟踪装饰器分别记录设备标题识别、正文事实提取和表格事实提取的调用序号、输入摘要以及已通过生产 JSON、白名单和逐字来源契约校验的结构化输出。为防止设备正文默认泄露，完整 LLM 输入仅在显式设置 `DEVICE_PARAMETER_E2E_PRINT_LLM_INPUT=1` 时打印，鉴权头、API Key 和 HTTP 响应信封始终不输出。测试使用 `asyncio.timeout` 提供全流程上限，外部客户端继续保留各自显式请求超时和有界重试；不新增依赖，不修改数据库、OpenAPI、Scalar 或生产契约。

## 运行逻辑流程

1. pytest 仅在 `RUN_INTEGRATION_TESTS=1` 时启用测试；测试读取 `DEVICE_PARAMETER_E2E_TEST_DOCUMENT`，在任何远程调用前校验文件存在且扩展名为 PDF 或 DOCX，并流式计算 SHA-256 构造 `DEVICE_PARAMETER_DOCUMENT` 文档快照及带 owner、generation 和租约的内存 `EXTRACTING` 任务。
2. DOCX 直接进入本地生产解析器；PDF 先校验 `MINERU_API_TOKEN`，再使用正式 MinerU 配置上传解析。控制台打印格式、页数、结构块数和 TITLE 数；解析器返回的 middle、content list 与 DocumentIR 对象键只记录在内存任务中，源文件和派生 JSON 均不落盘或上传 MinIO。
3. 应用用例从 DocumentIR 阅读顺序提取非空 TITLE 并按正式字符上限分批。每次真实 DeepSeek 请求前，跟踪器打印操作和输入数量；显式开启完整输入后，诊断适配器原样打印实际 output schema、system message 与 user message。标题输出必须逐项覆盖输入且设备名逐字存在于标题，随后按识别到的设备边界切分内容区间。
4. 每个设备区间依次处理普通文本和表格。正文事实请求打印设备名、来源行数和契约校验后的 JSON；表格事实请求打印设备名、逻辑行、单元格数和契约校验后的 JSON。来源不忠实、非法 JSON、超限或远程技术错误仍沿生产异常边界失败，不被测试静默吞掉。
5. 内存设备库仓储使用 extraction id、worker id 和 generation 围栏接收 `COMPLETED` 或 `NEEDS_HUMAN_REVIEW` 终态，控制台输出复核码、LLM 调用总数、设备名、事实状态、事实文本和来源数量。测试断言解析产物已生成、终态已发布、状态合法且每台设备的 `fact_count` 与实际事实数一致。
6. 完整运行命令依次设置 `$env:RUN_INTEGRATION_TESTS="1"`、`$env:DEVICE_PARAMETER_E2E_TEST_DOCUMENT="D:\\docs\\设备参数.pdf"` 和 `$env:DEVICE_PARAMETER_E2E_PRINT_LLM_INPUT="1"`，再执行 `.\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_device_parameter_document_console_e2e.py -s -v --no-cov`；可用 `DEVICE_PARAMETER_E2E_TIMEOUT_SECONDS` 覆盖默认 30 分钟全流程超时。

# 表格 LLM Prompt 紧凑证据结构

## 设计方案

所有表格 LLM 用户 Prompt 均删除 `evidence_cells`。无需返回来源 ID 的表头判定和第二逻辑行交叉引用继续使用单份 `table_markdown`；需要返回来源 ID 的表格设备识别和表格事实提取不再同时发送 Markdown 与扁平证据数组，统一改为 `table_rows` 二维 JSON 数组。外层数组下标表示零基逻辑行号，内层数组保持该行单元格阅读顺序，每个单元格严格表示为 `[cell_id,text]`，因此原文、来源 ID 和行列结构都只序列化一次。关键词设备名单元格彼此独立，使用紧凑 `cells: [[cell_id,text],...]` 输入。原始文本由 JSON 直接承载，竖线、换行和 Unicode 不经过 Markdown 转义或标签替换；空网格继续在远程请求前拒绝。

表格展示仍先经过 `TenderTablePromptGridNormalizer` 的只读去重投影，合并单元格展开副本和确定性相邻长文本重复项不会进入 Prompt。DeepSeek 适配器使用同一投影建立实际外发来源白名单，只接受出现在 `table_rows` 中的 `cell_id`；原始网格中被投影折叠、但名称上可猜测的 ID 也必须拒绝。LLM 输出的 `source_cell_ids`、`source_ids`、设备行号和事实对象契约保持不变，应用层继续用真实 cell ID 映射 `TenderSourceReference`，数据库、HTTP、OpenAPI 和 Scalar 契约均不变。提示词审计版本分别升级为表格设备识别 `2.2`、交叉引用 `2.4` 和表格事实 `2.4`，文本事实及表头版本保持不变。

## 运行逻辑流程

1. 应用层按既有设备边界和完整逻辑行规则构造 `TenderTableGrid`，Prompt 大小仍通过最终 system/user messages 的实际 JSON 序列化字符数计算。
2. Prompt 构造器先生成只读去重投影。表头和交叉引用把所需行序列化一次为 Markdown；设备识别和事实提取把投影网格编码为 `table_rows`，关键词设备格编码为 `cells`，不再生成行号、列号、重复 text 或 `evidence_cells`。
3. DeepSeek 根据外层数组位置理解逻辑行，根据每项 `[cell_id,text]` 读取原文并在既有根对象响应中返回真实来源 ID。由于单元格原文只发送一次，配置的字符上限可在不改变分批算法的情况下容纳更多完整逻辑行。
4. 适配器解析响应后再次对同一 Prompt 投影建立 `cell_id -> TenderTableCell` 白名单。设备名必须逐字存在于引用格且返回行号必须等于来源格逻辑行；事实键、值或陈述必须逐字存在于引用格，未外发 ID、越界 ID、改写文本和错误行号均作为不可重试契约错误拒绝。
5. 编排器只接收已通过校验的原输出对象，继续从批次原网格按真实 `cell_id` 回填文档块、页码及表格行列来源。冲突判定、部分发布、人工复核、事务围栏和重复执行行为均沿用原流程。
6. 仓储随解析结果持久化新的 Prompt 版本，用于区分历史 `table_markdown + evidence_cells` 请求与当前紧凑表格请求；无需迁移历史事实或数据库结构。

# 设备事实 LLM 输出截断恢复

## 设计方案

DeepSeek 设备库适配器把响应 `finish_reason=length` 映射为应用端口定义的 `BidDeviceLLMOutputTruncatedError`，与非法 JSON、Pydantic 结构错误、来源白名单越界及原文忠实度错误明确区分。截断表示当前输入能够合法处理但模型在配置的输出 Token 上限内没有完成 JSON，因此应用层允许缩小事实批次；其他契约错误仍然不可重试。恢复过程不提高全局 Token 上限、不解析残缺 JSON、不改变 Prompt、数据库、HTTP 或 OpenAPI 契约。

招标文件标题区间事实以完整 `BidDevicePromptSource` 为最小单位二分，表格事实以完整逻辑数据行为最小单位二分。表格子批继续重复原表头；表格兜底设备切片还继续重复已绑定设备名行，保证每次请求的归属上下文和来源 ID 白名单完整。截断请求的响应从未通过 JSON 校验，不进入聚合器，因此不会与后续子批形成重复事实。若单个文本来源行或单个表格逻辑数据行仍被截断，禁止继续拆分正文、单元格或来源 ID，设备标记为不完整并产生不含正文的 `FACT_OUTPUT_TRUNCATED` 人工复核码；其他已经完整验证的设备仍按既有部分发布和事务围栏规则入库。

## 运行逻辑流程

1. 应用层先沿用最终序列化字符数限制生成初始文本或表格事实批次，DeepSeek 请求继续携带显式超时、4096 默认输出 Token 和既有 429/5xx 有界退避。
2. 适配器只在响应信封明确给出 `finish_reason=length` 时抛出可细分异常；`finish_reason=stop` 下的非法 JSON 仍包装为普通不可重试契约错误。
3. 文本事实批收到截断后按来源项数量平分，保持原阅读顺序插回待处理队列；表格事实批按可变数据行数量平分，同时给两个子批重复固定表头以及需要保留的设备行。
4. 子批成功后执行原有 Pydantic、来源白名单和逐字原文校验，只有通过校验的事实才写入设备聚合器。缩小后的批次如果再次截断，继续二分直至成功或只剩一个不可拆来源单位。
5. 不可继续细分时停止该最小单位的远程重发，将设备标记为不完整并返回 `FACT_OUTPUT_TRUNCATED`；不会无限循环，也不会把残缺响应、未知事实或部分设备伪装成成功结果。
6. 最终设备归并、同键异值冲突、部分发布、PostgreSQL 原子替换、owner/generation 围栏及迟到 Worker 防护保持不变；本修复不需要数据库迁移或历史数据回填。

# 单设备候选参数字段主动分批与事实合并

## 设计方案

招标文件设备库和独立设备参数文件使用同一事实批次字段上限。配置项 `BID_DEVICE_FACT_BATCH_MAX_FIELDS` 默认值为 30，必须为正整数，并由各自 Worker 显式传入应用处理器；处理器构造时再次校验，防止测试、脚本或其他直接调用绕过配置校验。原有 40000 个最终序列化 Prompt 字符上限继续生效，字段数或字符数任一先达到时即结束当前批次。一个非空文本来源行计为一个候选字段，一个表格逻辑数据行计为一个候选字段；每批重复的表头和兜底切片设备名行只提供结构与设备归属上下文，不占字段配额。分批仅发生在完整来源行或完整表格逻辑行边界，禁止截断单行、单元格或原文。

招标标题区间内的混合内容按 DocumentIR 阅读顺序处理：连续普通文本先组成文本事实批，遇到表格时刷新文本批，再把表格解析为逻辑网格并按数据行计数字段，表后正文继续进入后续文本批。这样 TITLE/粗体路径中的表格与附表、全表兜底一样，都以逻辑数据行为计量单位，不会把整张 Markdown 表错误视为一个文本字段。附表批次重复表头；全表兜底设备切片批次重复表头和设备名行。独立设备参数文件同样在文本与表格边界刷新批次，并对表格重复原表头。

主动分批是输入侧第一层保护，既有 `finish_reason=length` 二分恢复是输出侧第二层保护。模型输出截断时，文本按完整来源行、表格按可变逻辑数据行保持顺序二分；表格子批继续补回不计配额的固定表头和设备名行。单个不可拆来源单位仍被截断时，当前设备标记为不完整并记录不含正文的 `FACT_OUTPUT_TRUNCATED`，不解析残缺 JSON、不无限重试，也不发布残缺设备；其他完整设备仍可部分发布。

同名设备的所有成功批次在最终建包阶段统一合并。事实精确去重键由 `kind`、`key_text`、`value_text`、`statement_text` 和排序后的完整 `source_ids` 组成，只删除内容与来源完全相同的重复事实，并保留第一次出现的文档顺序；相同内容但来源不同的事实继续保留。相同键但不同值也全部保留，并沿用最终 `CONFLICT` 标记。完成校验和去重后，每台设备只生成一个记录，事实序号重新连续编号，`fact_count` 使用去重后的实际数量，最终仍由现有 owner/generation 围栏事务原子替换 PostgreSQL 中的设备和事实。本功能不修改 HTTP、OpenAPI、数据库表、迁移、事实 JSON 契约或 Prompt 审计版本。

## 运行逻辑流程

1. 两个设备库 Worker 从 Settings 读取正整数 `BID_DEVICE_FACT_BATCH_MAX_FIELDS`，并与既有 Prompt 字符上限一同传入对应应用处理器；非法值在 Settings 或处理器构造边界立即拒绝，不启动任务处理。
2. 编排器为单个设备收集候选内容。普通文本以每个非空来源行为可变项；表格以每个逻辑数据行为可变项，表头以及兜底设备名行作为固定上下文单独保存。
3. 批次构造器按文档顺序逐项试装，使用完整最终 LLM 消息的序列化字符数校验字符上限，同时检查可变项数量是否达到 30。任一上限将被超过时先发出当前批次，再从该完整来源单位开始新批次；单个来源单位自身超限时沿用既有受限技术失败规则。
4. 招标 TITLE/粗体区间遇到表格时先发送已缓存文本，再按逻辑网格发送表格，之后恢复文本缓存；附表和表格兜底直接按表格行分批。独立设备参数区间使用相同的文本刷新和表格行分批规则。所有事实调用严格串行，保持来源顺序并避免并发限流和事实乱序。
5. 每个事实响应先完成 JSON、来源白名单和逐字原文校验。明确输出截断时按完整可变项二分并重发；成功子批按原顺序加入设备聚合器，契约拒绝或不可再分的截断只把当前设备标记为不完整。
6. 所有批次结束后，聚合器按完整精确键去重并保留首次顺序，再执行同键异值冲突判定、连续事实编号和去重后事实计数。仓储最后核对任务、owner 与 generation，在一个短事务中删除旧子树并写入单个设备记录及其全部有效事实。

# 设备事实空输出有界重提取

## 设计方案

招标文件与独立设备参数文档的正文、表格事实请求共用同一条非空证据前置契约：应用编排在调用 LLM 前已经完成设备识别、内容分段或表格设备绑定，因此外发证据域保证包含目标设备参数。`facts=[]` 不再表示合法的“没有事实”，而表示模型遗漏了必须提取的参数；`TenderSourceFidelityValidator` 将其转换为专用 `TenderSourceFidelityError`，由 `DeepSeekBidDeviceLibraryLLM` 既有的原文忠实度循环执行首次请求后最多三次重提取。输出模型仍允许解析空数组，使空响应能够先通过 JSON/Pydantic 结构边界，再准确进入可重试的语义错误分支，而不会被混同为不可重试的响应格式错误。

正文和表格事实提示词同步声明输入证据保证包含目标设备参数、`facts` 不得为空，并要求模型重新检查全部证据后至少输出一项满足逐字来源约束的事实。文本事实审计版本升级为 `2.1`，表格事实审计版本升级为 `2.5`；历史提取结果继续保留原版本，不迁移或重算。重试期间每次发送相同完整 Prompt，被拒绝的空结果不进入聚合器、日志持久化或数据库；网络超时、429/5xx 重试预算、输出截断二分预算与本语义重试相互独立。四次仍为空时重新抛出忠实度异常，应用沿既有契约拒绝边界把设备标记为不完整并进入人工复核，其他设备或后续部分仍可继续，禁止无限重试和未知事实发布。本功能不修改数据库、HTTP、OpenAPI 或 Scalar 契约。

## 运行逻辑流程

1. 应用层先从招标章节或设备参数标题区间构造正文来源批次，或从已绑定目标设备的参数表构造表格逻辑行批次；设备名只作为控制字段，实际事实仍只能来自外发 `evidence_sources[].text` 或 `table_rows` 单元格原文。
2. DeepSeek 返回响应后先完成响应信封、JSON 和 Pydantic 结构校验。非法 JSON、字段缺失、额外字段或事实对象形态错误仍立即失败，不进入空输出重试。
3. 结构合法的事实集合进入 `TenderSourceFidelityValidator.validate_facts`。空集合立即抛出 `TenderSourceFidelityError`；非空集合继续校验来源 ID 白名单以及键、值或陈述是否逐字存在于引用原文。
4. 忠实度异常由共享适配器捕获，并按既有指数退避间隔重新发送同一 Prompt。任何一次返回非空且逐字忠实的事实后立即结束重试，只把该次结果交给应用聚合器；单个逻辑事实调用最多产生四次物理 LLM 请求。
5. 四次均为空或仍不忠实时，适配器把最后一个专用异常交还应用。当前批次不会写入事实，设备被标记为 `FACT_SOURCE_CONTRACT_REJECTED`；整个设备区间没有有效事实时同时记录 `NO_VALID_FACTS`，不完整设备不会发布并进入 `NEEDS_HUMAN_REVIEW`。
6. 成功事实继续沿原流程按完整来源去重、标记同键异值冲突、生成连续序号和实际事实计数。终态写入仍在全部远程请求结束后使用 owner、generation 和租约围栏原子发布，重提取不会产生数据库中间状态或破坏重复执行行为。

# 设备参数 LLM 输出原文校验三次重试

## 设计方案

招标文件与独立设备参数文件的 PDF、DOCX 提取路径继续共用 `DeepSeekBidDeviceLibraryLLM`，原文重试只在该共享适配器实现。来源白名单越界、设备名未逐字出现于候选行/标题/表格格、表格设备行号与引用格不一致，以及事实键、值或陈述未逐字出现于引用原文，统一抛出专用 `TenderSourceFidelityError`。适配器对这类错误保留首次请求并最多重新请求三次，即单个逻辑 LLM 调用最多四次；任何一次通过校验即立即返回，四次均失败才把最后一次错误交给既有契约拒绝、人工复核或技术失败边界。

原文忠实度重试使用固定具名业务上限，并复用已有指数退避间隔，但与传输错误、HTTP 429 及明确 5xx 的网络重试预算相互独立。每次原文重试重新发送相同的完整 Prompt，不消费或合并被拒绝输出，不记录原文、Prompt、密钥或远程原始响应。非法 JSON、Pydantic 字段结构、输入输出基数错误继续立即失败；`finish_reason=length` 继续交由应用层按完整文本来源行或表格逻辑行二分，不进入原文重试。表头参数三态判断与第二逻辑行交叉引用不返回需要逐字落库的原文，因此不纳入本次重试。该功能不修改数据库、HTTP、OpenAPI、Scalar、Prompt 版本或历史事实。

## 运行逻辑流程

1. 招标文件沿章节路径、设备参数文件沿标题分段路径处理 PDF 或 DOCX，并在候选设备名、设备参数标题、关键词设备格、表格设备名、文本事实和表格事实六类调用中进入同一个“请求、解析、原文校验”入口。
2. 单次 `_request` 先执行既有显式超时和网络有界重试，再完成响应信封、JSON 与 Pydantic 校验；这些结构错误不会被原文重试捕获。
3. 结构合法的输出交给当前操作的来源校验函数。候选行和标题要求设备名属于对应原文，表格设备要求来源 ID 属于实际外发投影且设备名和逻辑行匹配引用格，事实要求来源 ID 属于白名单且键、值或陈述逐字属于引用原文。
4. 校验抛出 `TenderSourceFidelityError` 时，适配器按既有退避基数等待后重新发送同一请求；最多执行初次请求一次和重试三次。期间若发生网络错误，则只由单次 `_request` 的网络预算处理，不会被误判为原文错误。
5. 某次输出通过原文校验后只返回该次结果，前面被拒绝的设备名或事实不会进入应用聚合器，也不会造成重复事实或数据库部分写入。
6. 第四次输出仍不忠实时重新抛出最后的专用异常。事实调用沿既有应用边界把当前设备标记为契约拒绝且不发布残缺设备，其他完整设备仍可部分发布；设备识别阶段无法恢复的错误继续按既有 LLM 失败边界处理。
7. 最终仓储写入仍由原 owner、generation 和租约围栏保护，原文重试全部发生在数据库终态事务之前，因此不会改变持久化幂等性、事务一致性或迟到 Worker 防护。

# 招标设备名称、稀疏同语义 KNN 与 LLM 消歧分类

## 设计方案

每台已发布的招标设备拥有唯一的异步类别判定任务，机器流程固定为“数据库受控名称词命中 → 五类语义稀疏映射 → 同语义 KNN → Top2 LLM 消歧”，不允许 Agent 自行改变顺序或扩大候选集。名称阶段从 PostgreSQL 当前七个有效产品类别读取类别名、关键词和检索增强词，执行 NFKC、大小写和空白规范化后的最长唯一包含匹配；跨类别同长度冲突不直接判定。名称不能唯一确定时，LLM 只把 `CONFIRMED` 设备事实归入功能、用途、适用场景、适用对象、核心技术，输出事实 UUID，不改写原文；程序再按原事实顺序拼接可向量化文本，`CONFLICT` 事实保留在输入指纹与权威设备库中但不能单独支撑确定结论。

设备仅对实际存在的语义方面生成 `text-embedding-v4/1024` 向量。Elasticsearch 对每个方面只检索七类中相同 `vector_type` 的当前向量，并逐条核对文档 ID、类别 ID/名称、来源哈希、模型、维度、generation 和 `is_active`，缺项、重复或陈旧命中全部拒绝。完整五维先验权重为功能 0.30、用途 0.25、适用场景 0.15、适用对象 0.10、核心技术 0.20；评分时只在设备已有维度内重新归一化。Top1 低于 0.60 进入人工复核；达到阈值且与 Top2 分差大于 0.05 时由 KNN 直接确定；分差不大于 0.05 时，LLM 只能查看 Top1/Top2、设备已有语义、对应类别同名语义和分数，只能返回其中一个带原事实证据的类别或 `UNKNOWN`。业务未知保留原因并进入人工复核，网络、响应、向量或持久化问题进入明确失败阶段，禁止把未知当成功或失败。

迁移 `20260903_27` 新增当前任务、不可变机器运行和追加式人工复核三张表，并为历史 `bid_tender_devices` 幂等回填 `QUEUED` 任务。设备发布时在原事务中创建分类任务；类别画像或向量元数据更新时在同一事务中撤销全部设备当前结论、递增 generation 并重新排队。Worker 使用 `SKIP LOCKED`、owner、租约、generation、设备输入 SHA-256 和类别快照 SHA-256 防止并发重复和迟到结果覆盖。人工复核只允许当前七类之一或 `OTHER`，需携带分析版本；机器运行和人工记录永不覆盖。五个文档范围 HTTP 接口提供分页、详情、历史、人工复核和失败重试，所有详情与写操作均以 `document_id + device_id` 校验归属并进入 OpenAPI/Scalar。功能复用现有 PostgreSQL、Elasticsearch、Embedding 和 DeepSeek 客户端，不新增依赖。

## 运行逻辑流程

1. 招标设备库以 owner/generation 围栏原子发布设备及事实后，在同一数据库事务中为每台设备幂等创建唯一 `QUEUED` 分类任务；迁移对已有设备执行同样的确定性回填。
2. 独立分类 Worker 启动时校验 DeepSeek、Embedding、Elasticsearch 和权重/阈值配置，只初始化一次向量索引；每轮以 `FOR UPDATE SKIP LOCKED` 领取最早可运行或租约过期的任务，写入随机 owner、未来租约、attempt 和版本，后台用相同 owner 与 generation 有界续租。
3. 领取事务从 PostgreSQL 一次形成受控快照：设备名称、全部原始事实、七个 `DONE` 且向量就绪的类别、各类别五项语义正文及对应当前向量元数据，并分别计算设备输入指纹和类别体系指纹。七类或三十五条类别向量不完整时不发起分类。
4. 程序先用类别名、关键词和增强词解析设备名。最长命中只属于一个类别时直接保存 `NAME_MATCH` 运行，不调用 LLM、Embedding 或 Elasticsearch；无命中或跨类别并列时继续语义路径。
5. 若不存在 `CONFIRMED` 事实，保存 `UNKNOWN/NO_SEMANTIC_FEATURE`。否则语义归组 Agent 只接收设备名和事实 ID/逐字正文，严格 JSON 输出稀疏方面到事实 ID 的映射；适配器与应用层双重校验事实白名单和方面唯一性，程序从原事实重建每项语义文本。
6. Embedding 客户端按稀疏语义顺序生成向量；Elasticsearch 为每个已有方面执行一次只含七个精确文档 ID、同名向量类型和活动状态过滤的 kNN 查询，响应必须形成“已有方面数 × 七类”的完整矩阵。程序把 ES cosine 分数还原为原始相似度，按已有维度动态归一化权重并稳定排序 Top1/Top2。
7. Top1 低于阈值时保存 `UNKNOWN/LOW_SCORE`；Top1 与 Top2 分差大于歧义边界时保存 `CATEGORY/KNN_TOP1`；接近时只把两个候选交给消歧 Agent。Agent 选择类别时必须给出实际外发事实 ID 和已有语义方面，类别 ID 必须属于 Top2；证据不足、语义冲突或仍不确定时返回受限 `UNKNOWN` 原因并等待人工复核。
8. 写回事务重新锁定当前任务，校验 owner、generation 和两个输入指纹，再追加包含名称命中、稀疏语义、各方面分数、动态权重、路由阈值、模型名和证据的机器运行，并原子更新当前结论。任一远程阶段失败只保存受限阶段及异常类型，不记录密钥、Prompt、原文或远程响应；失败任务只能显式重试。
9. 查询接口按招标文件分页返回当前任务，详情附最近机器运行，历史接口返回不可变运行与人工记录。人工对 `NEEDS_HUMAN_REVIEW` 任务提交当前版本和类别或 `OTHER` 后追加审计记录；并发版本变化返回冲突。类别数据变化会清空当前机器/最终结论并重新排队，但历史运行与复核证据继续保留。

# 招标设备参数与同类别产品自主匹配 Agent

## 设计方案

产品合规匹配以一台已经完成类别判定的招标设备为入口，只在 PostgreSQL 中选择 `products.category_id` 等于设备最终类别且产品状态为 `DONE` 的公司产品。调用方必须显式 POST 启动；相同当前批次重复 POST 幂等返回，不会重复产生 LLM 成本。没有同类别产品时设备结论为 `UNKNOWN` 并直接完成。设备事实逐条作为原子要求，同一个产品必须处理全部要求，即使前一条已经不满足也不得提前跳过。单要求使用 `SATISFIED / NOT_SATISFIED / UNKNOWN` 三态；产品只有全部要求满足才 `PASS`，任一明确不满足即 `FAIL`，其余为 `UNKNOWN`；设备只要存在一个通过产品即 `PASS`，全部候选都明确失败才 `FAIL`，其他情况为 `UNKNOWN`。设备响应列出全部通过产品，产品响应始终列出全部要求结论。

招标事实的 `CONFIRMED / CONFLICT` 状态随要求进入匹配快照和查询响应。`CONFLICT` 要求仍保留在每个产品的完整要求列表和来源证据中，但控制器不调用 Agent，直接保存 `UNKNOWN/TENDER_REQUIREMENT_CONFLICT`，必须先人工确认要求本身；禁止从冲突的招标输入生成明确通过或失败。

每个“设备要求 × 产品”运行一个受控 Agent 循环。DeepSeek 每轮只能选择 `SEARCH_PRODUCT_EVIDENCE`、`COMPARE_NUMERIC`、`COMPARE_NON_NUMERIC` 或 `FINISH`，自主决定是否继续检索、比较或结束；程序默认限制八步和两次不同查询，重复查询、检索预算或步数耗尽均确定性收敛为 `UNKNOWN`。初始证据来自当前产品的 `CONFIRMED` KV 参数，后续检索复用现有产品全文索引的 BM25+kNN 混合召回、查询 Embedding 和 PostgreSQL 当前语义块哈希/generation 校验。召回结果映射回数据库语义块 UUID 后才能加入证据白名单；过期、跨产品或没有当前来源映射的 Elasticsearch 命中直接丢弃。产品正文被视为不可信证据，不能向 Agent 注入可执行指令。

数值要求由 Agent 只提取运算符、标量或能力区间、单位、产品数值和来源，不允许模型自行完成运算。程序使用有限 `Decimal` 执行 `> / >= / < / <= / =` 边界比较；`RANGE` 表示产品能力闭区间必须完整覆盖招标要求区间。单位不同才调用远程 mcp-units，固定 Streamable HTTP 工具契约为 `convert(value, from_unit, to_unit)`；客户端每次先核验工具名、三参数 JSON Schema 和禁止额外参数，只读取 `structuredContent.result` 的有限数值，忽略返回文本、资源、提示词、采样和诱导请求。显式 `INCOMPATIBLE_UNITS` 是业务未知，传输超时、MCP 协议、工具结构或结果结构错误是技术失败；幂等换算只对超时、传输与 MCP 错误执行有上限指数退避。非数值要求只有产品原文明示支持或明示冲突才能形成确定结论，资料未提及始终为 `UNKNOWN`。

任何机器确定结论必须同时绑定招标事实 UUID、当前产品来源 UUID 和逐字产品片段。控制器验证来源属于初始或本轮召回白名单、引用片段逐字存在，并要求 `FINISH` 结论与最近一次可信数值或非数值比较观察完全一致；越界来源、自行改写或绕过比较的确定结论全部降级为 `UNKNOWN`。人工复核按单要求提交乐观锁版本，可以覆盖三态结论；人工明确结论同样必须引用当前产品 KV 或语义块，并由服务端重新核验所有权与逐字片段，不能提交任意自造来源。机器结论保留，`final_decision` 标记来源为 `MACHINE` 或 `HUMAN`，每次人工操作追加不可变记录并重新聚合产品和设备结论。

迁移 `20260903_28` 新增六张表：设备级当前分析、当前候选产品任务、不可变 Agent 运行、逐要求当前结论、不可变 Agent 步骤、不可变人工复核。产品任务使用 `FOR UPDATE SKIP LOCKED`、owner、租约、generation、attempt 和 version 防止并发重复、迟到写回与人工覆盖冲突；完整机器输出同时保存到不可变运行 JSON，当前要求表便于查询和人工覆盖。候选任务带 `active` 标记：类别或产品集合变化后保留旧任务、运行、步骤和复核审计，但领取、展示与聚合只读取新批次重新激活的候选。设备类别、产品类别、产品全文或 KV 参数变化会在同一上游事务把相关设备分析标记为 `STALE`、清空当前设备结论且中断旧 generation，不自动重跑；调用方再次显式 POST 后才按新快照激活任务。

HTTP 契约全部进入 OpenAPI/Scalar：设备级 POST 启动和 GET 查询、单产品 GET、单要求人工历史 GET、单要求人工复核 PUT、技术失败任务 POST retry。批次存在任一技术失败时设备分析为 `FAILED`，已完成的其他产品结果仍可查询，retry 只重新排队失败产品；业务未知使产品或设备进入 `NEEDS_HUMAN_REVIEW`，不得伪装成技术失败。运行配置提供 Agent 步数/检索预算、混合召回数量与向量阈值、Worker 轮询/租约/心跳、MCP URL/Token/超时/重试；`mcp==2.1.1` 固定为直接运行依赖并提供项目内离线 wheel。

## 运行逻辑流程

1. 调用方对设备发送产品合规 POST。仓储在短事务中校验设备属于路径中的招标文件、设备最终类别已经确定并且至少有一条原子事实，然后读取同类别 `DONE` 产品，分别计算设备事实快照 SHA-256 和候选产品范围 SHA-256。首次启动创建分析及每产品 `QUEUED` 任务；当前批次重复启动直接返回；`STALE` 批次递增 generation，撤销旧候选的 active 状态并只重新激活当前产品。无候选时立即返回 `COMPLETED/UNKNOWN`。
2. 独立产品合规 Worker 以 `SKIP LOCKED` 领取最早的 `QUEUED` 或租约已过期任务，写入随机 owner、未来租约和 attempt，同时把设备分析置为运行中。领取事务构造全部设备事实、当前产品名称、`CONFIRMED` KV 初始证据以及产品语义块/参数/设备输入的稳定摘要；后台使用相同 owner 与 generation 在独立短事务续租。
3. Worker 在数据库事务外依次处理产品的全部设备要求。冲突要求先直接形成 `UNKNOWN` 且不调用模型；确认要求从 KV 白名单开始，向 DeepSeek 发送当前要求、可用产品证据、可信工具观察、当前步数和剩余检索预算。LLM 以严格 JSON 返回一个动作，禁用 thinking；非法 JSON、额外字段、非法动作形态或输入字符超限均在适配器边界拒绝。
4. `SEARCH_PRODUCT_EVIDENCE` 使用独立数据库会话读取当前产品语义块，对查询生成 Embedding，并在该产品文档 ID 范围内执行 BM25+kNN 混合召回。适配器再次比对 ES 文档 ID、source hash 和 embedding generation，再把合法语义块 UUID、正文与来源指针加入当前要求白名单；重复查询和第三次查询不再访问外部服务，直接形成业务未知。
5. `COMPARE_NUMERIC` 先校验 Agent 引用的产品 UUID 与逐字片段。单位相同则直接进入 `Decimal` 比较；单位不同则只把三个固定参数发送给 mcp-units，忽略服务端其他内容，把两个产品区间边界换算到要求单位后比较。单位不兼容产生可信 `UNKNOWN` 观察；MCP 传输或契约失败抛到 Worker 并记录 `UNIT_CONVERSION` 技术阶段。
6. `COMPARE_NON_NUMERIC` 只接受白名单产品原文支撑的三态比较观察。`FINISH` 为未知时可以直接结束；明确满足或不满足时必须与最近一次比较的结论和证据完全一致，否则控制器保存 `UNKNOWN`。达到八步仍没有合法结束动作时保存 `STEP_LIMIT_REACHED/UNKNOWN`，随后继续处理同产品下一条设备要求。
7. 产品全部要求处理完后按三态规则聚合。Worker 在新事务重新锁定任务，核对 owner 与 generation，追加不可变运行及每轮 Agent 步骤，写入或更新每条当前要求结果，然后把产品任务置为 `COMPLETED` 或 `NEEDS_HUMAN_REVIEW` 并释放租约。事务聚合所有 active 产品：记录全部通过产品；存在技术失败时批次为 `FAILED`，仍有运行任务时保持运行/排队，存在业务未知时等待人工，否则完成。
8. 远程或 Agent 技术异常由 Worker 在独立事务按 `EMBEDDING / RETRIEVAL / AGENT / UNIT_CONVERSION / PERSISTENCE` 受限阶段和异常类型标记产品任务，不保存密钥、Prompt、完整正文或远程原始响应。租约丢失不写失败，交由已接管 Worker 完成；失败重试接口只递增失败任务 generation 并重新排队。
9. 人工复核 PUT 先锁定设备分析、active 产品任务和指定事实结果，核对请求版本。明确结论查询当前产品 KV 与语义块，要求全部来源 UUID 属于该产品且引用片段逐字出现；未知结论禁止附带确定证据。通过后追加复核历史、只更新当前 final 字段、递增任务版本，并重新计算产品与设备结论；并发版本变化返回 409。
10. 设备/产品分类或产品知识写事务调用失效传播函数。事务按“父分析 -> 产品任务”的统一顺序加锁，停用全部 active 候选、释放租约并递增父子 generation，随后把设备分析原子转为 `STALE`、设备结论恢复 `UNKNOWN`、通过产品清空且版本递增；已经离开数据库执行远程调用的旧 Worker 会因 active、状态、owner 或 generation 不匹配而拒绝回写，不会后台自动触发 LLM。部署先执行 `alembic upgrade head`，配置 `MCP_UNITS_URL` 及可选 Token，再以 `.\\.venv\\Scripts\\python.exe -m app.infrastructure.tasks.bid_device_product_compliance_worker` 常驻运行，或加 `--once` 单次领取。

# 招标 DOCX 表格视觉路由：结构标记

## 设计方案

DocumentIR 的表格块新增可选 `table_layout`，值为 `SIMPLE` 或 `COMPLEX`；旧解析产物没有该字段时保持 `None`，表示尚未核查原始结构，不伪装为简单表格。DOCX 解析器在仍持有原始 `w:tbl` 时判断结构：横纵合并、嵌套表、绘图/图片/对象、文本框、单元格含管道或换行、行网格宽度不一致、多行表头均标记 `COMPLEX`。否则标记 `SIMPLE`。无可见文字的表格仍保留 `TABLE` 块及 OOXML 来源路径，供后续视觉定位。

## 运行逻辑流程

1. DOCX 解析器沿正文 XML 顺序遍历表格，生成稳定块 ID 与 `word/document.xml` 的 OOXML 路径。
2. 对每个原始表格行检查表头属性、单元格跨度、纵向合并、内部对象以及逻辑宽度；任一复杂特征成立即返回 `COMPLEX`，全部通过才返回 `SIMPLE`。
3. 表格文本仍按现有逻辑生成用于检索和普通参数提取的管道文本；即使结果为空，也保存原表格块。旧 JSON 在反序列化时保持未知结构状态，后续路由不能将其当成 `SIMPLE`。

# 招标 DOCX 表格视觉路由：原文定位与隔离

## 设计方案

表格视觉处理不从扁平 DocumentIR 文本反建表格，而是以表格块 `source.artifact=word/document.xml`、`locator_kind=OOXML_PATH` 和受限 OOXML 节点路径回到 MinIO 原 DOCX。定位器复用现有 DOCX 安全校验，要求路径唯一命中 `w:tbl` 且重新解析后的表格文字与持久化块一致。隔离器生成新的 DOCX 包，正文只保留目标原表格和原页尺寸/边距，保留包内样式、关系和媒体资源以维持渲染；页眉页脚引用从正文节属性删除。

## 运行逻辑流程

1. 定位器验证块类型、原始 XML 成员、路径类型与只含带序号 OOXML 元素的路径语法，重新解析原文并比对同一路径唯一表格和文字。
2. 从原 DOCX 的 `word/document.xml` 精确找到该表格 XML 节点；路径失效、文字不一致或节点类型错误立即拒绝，不回退到相似文本搜索。
3. 隔离器复制目标表格到新包的唯一正文位置，删除其他正文和页眉页脚引用，其他样式、媒体、主题及关系成员保持原样，输出可由 python-docx 打开的独立 DOCX 字节流。

# 招标 DOCX 表格视觉路由：受限 PDF 转换

## 设计方案

隔离 DOCX 的 PDF 转换器使用可配置 LibreOffice 可执行文件、显式秒级超时和字节级输出上限。每次转换在独立临时目录写入表格 DOCX、使用独立 LibreOffice 用户配置并只读取固定名称的 PDF 输出。外部进程的 stdout/stderr 不进入日志或异常，临时目录在成功和异常时均自动清理。

## 运行逻辑流程

1. 校验可执行路径、超时、输出上限和非空输入；创建一次性临时目录及独立 profile。
2. 使用参数数组调用 headless LibreOffice 导出 PDF，明确设置进程超时，不通过 shell 拼接命令。
3. 检查进程退出码、固定输出文件、文件大小和 PDF 签名；失败给出受限错误码语义，成功返回 PDF 字节并清理所有临时文件。

# 招标表格视觉路由：文字网格可信度

## 设计方案

`TenderTableVisualRouter` 只把能够稳定解析为文本单元格网格的表格留在原有路径。DOCX 仅在新解析产物明确标记 `SIMPLE` 时尝试文本路径；旧 JSON 的未知结构直接转视觉。PDF 表格 HTML 出现 rowspan/colspan、多张嵌套 table 或图形元素时转视觉；两种格式的空文本和网格解析失败也转视觉。视觉路径是否可实际执行仍由后续原文定位与渲染校验决定。

## 运行逻辑流程

1. 校验输入确为 `TABLE`；DOCX 先读原始 OOXML 结构标记，未证实为简单表格即转视觉。
2. PDF 检查 HTML 跨行跨列、图形元素和嵌套表；命中任一信号即转视觉。
3. 其余表格尝试现有 `TenderTableGridParser`；文本为空或网格无法解析时转视觉，解析成功才沿用文本参数提取。

# 招标 PDF 表格视觉路由：无文本表保留

## 设计方案

MinerU 识别到的 `table` 即使没有可用 `table_body`/OCR 文本，也在 DocumentIR 中保留 `TABLE` 块、原始页码、bbox 和 JSON Pointer；是否具备有效裁剪框由后续视觉渲染器判断。该行为允许图片型参数表进入视觉路径，避免在归一化阶段永久丢失位置。

## 运行逻辑流程

1. MinerU content list 中每个 `table` 继续生成稳定块 ID；表题仍作为独立前置文本块处理。
2. 表格文字为空时仍保存表格块，保留 bbox 和原始 content list 指针。
3. 视觉路由对空文本表格直接选择视觉；缺失或非法 bbox 时报告受限复核原因，不猜测页面区域。

# 招标复杂表格视觉路由：PDF 图像生成

## 设计方案

PDF 复杂表格从原始 PDF 物理页与 MinerU bbox 直接裁剪 PNG，不依赖已解析文本网格。DOCX 隔离转换后的 PDF 使用独立整页渲染器，输出每个临时 PDF 页；图像元数据同时保存原表格块 ID、渲染页序号及可选原文物理页号。DOCX 的原文物理页号永远为空。两个渲染器都限制每张 PNG 的大小并显式关闭 PDF/位图对象。

## 运行逻辑流程

1. PDF 路径从 `LocatedDocumentBlock` 核验原文页号和 0–1000 归一化 bbox，按配置 DPI 裁剪并返回 PNG。
2. DOCX 路径读取转换后的仅表格 PDF，逐页渲染完整 PNG，保留同一个原始 OOXML 表格块 ID，临时页号只作为图像顺序使用。
3. 无效页号、无效 bbox、损坏 PDF 或超过单图字节上限直接抛出受限异常，不发送不完整图片。

# 招标复杂表格视觉路由：格式统一准备器

## 设计方案

`BidTableVisualImagePreparer` 是 Worker 注入的格式适配边界，输入原始文档流、章节内表格块和文件格式，统一输出包含原始表格块 ID 的 PNG 序列。PDF 直接调用原页 bbox 裁剪；DOCX 先通过 OOXML 精确定位并隔离原表格，再受限转换为 PDF 并逐页渲染。全部同步解析、转换和渲染在线程中运行，不占用异步事件循环。

## 运行逻辑流程

1. 应用层按需打开 MinIO 原文流并把表格块交给准备器。
2. PDF 分支将原表格所在物理页及 bbox 裁成单张图；DOCX 分支读取原 DOCX、隔离目标表、转换临时 PDF、逐页生成图片。
3. 返回的图片只携带原始块 ID、临时渲染页序号及可用时的原 PDF 物理页号；任何定位或转换失败均抛出异常供调用层分类，不返回部分图片。

# 招标复杂表格视觉路由：设备参数输出契约

## 设计方案

视觉模型参数输出由设备数组和每台设备的原子事实构成。每条事实必须是 `KEY_VALUE` 或 `STATEMENT` 的唯一合法形态，携带原表格块 ID、临时渲染页序号和一段逐字可见的证据文本。程序按 Unicode NFKC 和空白折叠仅做包含校验，要求参数键、值或陈述均出现于证据文本；最终保存的文字保持模型返回的原样。空数组表达证据不足，不伪造通过或失败。

## 运行逻辑流程

1. 反序列化模型 JSON 并拒绝额外字段、空名称、非法参数形态和越界页号。
2. 核验每条事实的键值或陈述逐字包含于同条可见证据，拒绝同一响应内重复设备。
3. 调用层再校验块 ID 与页号属于实际发送的图片白名单，随后才能生成原始文档来源引用；无可信参数时进入人工复核。

# 招标复杂表格视觉路由：视觉参数模型适配

## 设计方案

现有视觉模型设备名识别保持原契约，新增直接从已渲染表格图片提取各设备参数的内部方法。请求只携带原图 PNG、原始表格块 ID、渲染页序号和可用时的已确认设备名；表格全文不再以扁平 JSON 代替图像。输出按配置张数分批，批内每条事实必须引用本批图片的块 ID 与页号；同一设备跨批按规范名合并。网络超时和可重试状态继续使用原有显式超时及有界指数退避。

## 运行逻辑流程

1. 视觉适配器验证非空图片列表和可选已知设备名，按图片批次构建包含受限元数据与 base64 PNG 的请求。
2. 解析严格 JSON 的设备/事实结构，核验模型返回的设备名与已知归属一致，事实引用属于实际发送的图片白名单。
3. 跨批合并同名设备的原子事实并交给应用层建立原文来源引用；无设备或无事实保留业务未知，由应用层安排复核。

# 招标复杂表格视觉路由：设备库编排与事实落库

## 设计方案

设备库处理器在附表、标题区间和表格兜底三条互斥路径内调用同一视觉表格处理方法。复杂表格直接从原文准备图片并请求视觉参数输出，不先强制把它转为可解析网格；简单表格保留原有文本逻辑。视觉事实转换为现有 `AtomicFactOutput` 与 `TenderSourceReference`，沿用设备聚合、去重、同键异值冲突和事务化最终写入。没有可靠图片来源或模型没有确定事实时留下受限人工复核原因，视觉调用技术异常归入 VISION 失败阶段。

## 运行逻辑流程

1. 应用层加载选定章节和 DocumentIR，按现有候选优先级选择附表、标题区间或表格兜底路径，逐张表调用视觉路由规则。
2. 对复杂表格按需从 MinIO 打开原文并在独立准备器中生成 PNG；DOCX 先精确定位并隔离转换，PDF 直接裁剪原页。
3. 模型输出逐台设备的事实后，程序复核设备归属及每条事实引用的块 ID/图像页白名单，构建原文块路径和可用时的 PDF 物理页证据，再并入现有设备聚合。
4. 简单表格继续原有网格识别与文本参数提取；兜底路径按原文顺序交错处理复杂表和普通表，最终由原有整批事务完成去重、冲突标记及持久化。

# 招标复杂表格视觉路由：Worker 配置和装配

## 设计方案

招标设备库 Worker 将视觉图像准备器与视觉模型同时注入处理器。PDF 设备名旧视觉路径与复杂表格新视觉路径复用同一个原页裁剪器；DOCX 新路径使用独立整页 PDF 渲染器和 LibreOffice 转换器。LibreOffice 可执行文件、转换超时和输出字节上限由环境配置，默认可执行名为 `soffice`，部署机需手动安装并提供可访问路径。未新增 Python 包或数据库表。

## 运行逻辑流程

1. Worker 构建时校验既有 LLM/视觉连接配置，并实例化 MinIO 读取、PDF 裁剪、DOCX 隔离转换和视觉模型适配器。
2. 每个领取的设备库任务把相同图像准备器和视觉模型传给应用处理器；复杂表格按文档格式选择 PDF 原页裁剪或 DOCX 临时转换。
3. 转换器缺失、超时或无有效 PDF 时由调用层记录受限失败阶段；成功后表格参数仍使用现有租约、generation 和最终原子发布机制。

# 招标复杂表格视觉路由：DOCX 转换故障边界

## 设计方案

DOCX 原表路径缺失、旧 JSON 与原文不一致属于证据不可定位，进入人工复核；LibreOffice 启动失败、超时、非零退出、没有 PDF 或输出损坏属于技术失败，使用应用端口定义的 `DocxTableConversionError` 传递，设备库任务记录稳定 `VISION/DOCX_TABLE_CONVERSION_FAILED`。应用层只依赖端口异常，不依赖基础设施模块。转换进程原始 stdout/stderr、原文和密钥不进入日志或错误响应。

## 运行逻辑流程

1. 转换器执行失败时抛出 `DocxTableConversionError` 并清理临时目录。
2. 应用层先捕获该技术异常并转换为受限 VISION 阶段错误；其他来源定位 ValueError 保持业务复核。
3. Worker 以现有 owner/generation 栅栏写入任务失败状态，允许明确重试而不会发布部分视觉事实。

# 招标复杂表格视觉路由：附件归属与 PDF 渲染故障边界

## 设计方案

附件标题后首张复杂表格由原有附表优先级选中，并把标题已确认的唯一设备名作为视觉提取归属提示；复杂表格不进入文本网格参数路径。视觉 PDF 原件损坏、隔离 DOCX PDF 损坏、渲染失败和图像超限统一用 `TableVisualRenderError` 表达技术失败；原文表格页号或 bbox 缺失、无效仍用普通 `ValueError` 表达来源不可定位，保留人工复核。应用层只依赖端口异常类型。

## 运行逻辑流程

1. 附表候选定位其下方首张表，复杂表格送视觉图像准备器一次；独立附件标题确定设备时携带设备名，模型返回事实并入现有设备聚合。
2. PDF 渲染器打开原件或隔离后的临时 PDF，逐页生成受限 PNG；文件或渲染过程异常抛出 `TableVisualRenderError`，来源位置校验异常保持 `ValueError`。
3. 应用层将技术渲染错误转换为 `VISION/TABLE_VISUAL_RENDER_FAILED`；来源位置无法证实时只记录 `TABLE_VISUAL_SOURCE_UNRESOLVED` 供人工复核，不发布未经定位的事实。

# 招标复杂表格视觉路由：解析和提示词版本

## 设计方案

DOCX 解析器版本从 1.1 升至 1.2，表示新 DocumentIR 会保存无可见文字的表格以及 `table_layout` 结构判定；新产物写入独立的 `docx-ooxml-1.2` 对象目录，旧 1.1 JSON 仍按可选字段契约读取，复杂度未知时走视觉表格路径。视觉参数提取新增独立审计提示词版本 `table_parameter_vision=1.0`，随现有设备库提取结果持久化，不改数据库结构或 HTTP 契约。

## 运行逻辑流程

1. 新上传 DOCX 经解析器生成包含表格结构判定的 DocumentIR，并用 1.2 版本路径存储；既有 1.1 对象保持原位置和原内容。
2. 设备库处理读取任一版本 JSON；旧表缺少结构判定时视为未知并使用视觉定位，新的简单表格继续文字网格路径。
3. 任务完成或进入复核时在原有 `prompt_versions` 字段同时保存视觉参数提示词版本，便于区分历史提取契约。
