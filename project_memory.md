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
