# BidAgent：项目记忆

本文档记录当前已经达成一致的产品文档解析、招标文档解析和候选方案生成方案。后续设计以本文档为基线；如果业务规则变化，应修改本文档并保留变更记录。

## 1. 已确定的核心原则

1. 公司拥有几百个最小子产品；
2. 一份产品说明书可能覆盖多个具体型号
3. 公司每个子产品只属于一个产品线/分类标签；一个顶层招标产品可以涉及多个产品线。
4. 标签/产品线只负责缩小检索范围

## 3. 通用文档解析层
产品资料和招标文件仅接受 PDF（包括扫描 PDF）和 DOCX 上传，并解析为统一中间结构 `DocumentIR`：

### 3.1 文档元数据

每个源文档及其版本至少保存：

- 文档名称。
- 文件格式：PDF 或 DOCX。
- 文件hash和文档版本。
- 上传日期和失效日期。
- PDF 的物理页数；DOCX 在未渲染时保持为空，不得由 OOXML 节数量推断

文件hash用于内容去重和完整性校验；同一文档的不同版本必须分别保存，不能用新版本覆盖历史版本。

### 3.2 产品文档单产品/多型号判定

产品 PDF 或 DOCX 上传成功后必须幂等创建异步范围分析任务，上传接口不等待 MinerU 或 LLM。判定顺序固定为：

1. 使用上传文件名去除扩展名后的文本作为文档标题，先交给 LLM 判断。
2. 标题不能确定时按格式解析整个源文档：PDF 使用 MinerU 3.4.4，并保存原始 `middle.json`、`content_list.json` 和统一 `DocumentIR`；DOCX 使用本地 `python-docx` 包级校验与受限 OOXML/XML 解析，不调用 MinerU Office 后端，也不转换为 PDF。DOCX 仅保存 `DocumentIR`。
3. PDF 收集前 10 个物理页中的标题和 MinerU `index` 目录块；DOCX 将目录项和正文标题按文档顺序合并为结构候选，首次只提交第 1–10 个候选。LLM 只能从给定块 ID 中选择有效证据。
4. 标题证据使用该标题至下一个同级或更高级标题之间的正文；PDF 目录证据必须先建立唯一的“印刷页码到解析页码”映射；DOCX 自动目录优先通过内部超链接书签唯一定位正文标题。DOCX 经格式转换后若只剩静态目录，仅接受明确“目录”标记后的点线页码段落或表格行，并通过规范化标题的唯一匹配定位正文；缺失或冲突映射必须保留不确定状态，不得猜测。
5. 每个候选窗口先由 LLM 选出按优先级排序的最多 3 个候选；窗口候选不少于 3 个时必须选 3 个，不足时选择全部。候选与其对应标题、正文必须按该顺序逐个发送给 LLM 判断。每次发送的动态 user prompt 均受 `DEEPSEEK_MAX_INPUT_CHARACTERS` 限制，超出部分直接截断且不再拆分续发；任一候选正文返回合法且包含具体产品的 `SINGLE` 或 `MULTIPLE` 后，立即结束整个分析，不再发送后续候选或页面/结构窗口，也不合并后续证据。
6. PDF 前 10 页无法确定且文档超过 10 页时，使用完整前 20 页重新选择证据；DOCX 则仅增量提交第 11–20 个、第 21–30 个结构候选，每轮最多 10 个且不重复发送前一窗口。两者仍不能确定时均保留 `UNKNOWN`。
7. 仍不能确定时保留机器结论 `UNKNOWN`，进入 `NEEDS_HUMAN_REVIEW`，不得自动转为 `SINGLE` 或 `MULTIPLE`。

结果约束：

- `SINGLE` 必须保存且只能保存一个产品名称或型号。
- `MULTIPLE` 必须保存至少两个去重后的具体型号，每项 `model` 均不能为空。
- MinerU/LLM 超时、网络错误或响应契约错误属于任务 `FAILED`，不是业务 `UNKNOWN`。
- 人工判断不会覆盖机器步骤和证据，只追加人工审核记录并生成最终结论。
- 每个统一内容块必须保留稳定块 ID、可用时的物理页码、bbox 和可追溯的源定位：PDF 为 MinerU JSON Pointer，DOCX 为 `word/document.xml` 的 OOXML 路径及书签。

### 3.3 异步一致性原则

- 原始文档元数据提交成功后，再幂等创建分析任务；如果任务创建失败，重复上传相同文件会复用原文档并补建任务。
- 分析任务以 PostgreSQL 唯一约束、`FOR UPDATE SKIP LOCKED` 和 Worker 租约保证并发安全；Worker 异常退出后可在租约过期后恢复。
- MinerU 和派生 JSON 先写对象存储，再提交数据库对象键。数据库失败最多产生无引用对象，不得产生指向不存在对象的数据库记录。
- MinerU 自身任务状态不作为系统持久状态；系统始终以 PostgreSQL 分析任务为准。

### 3.4 多型号逐块适用范围鉴别（实施记录）

- 2026-08-06：新增 `app.domain.product_model_scope` 领域契约。`normalized_model_key` 统一执行 NFKC、空白折叠和大小写归一；`ScopedDocumentBlock` 强制保存非空、去重的具体型号及原始块来源；`ScopedDocumentIR` 校验所有块型号均属于文档白名单；`ProductModelScopeAnalysis` 约束任务状态、结果对象键和错误码。验证命令：`.\.venv\Scripts\python.exe -m pytest tests/unit/domain/test_product_model_scope.py -v`，结果 `3 passed`。
- 2026-08-06：新增 `ConcreteModelMatcher`、`HeadingScopeStack`、`ModelScopeDocumentTransformer`。型号匹配执行 NFKC/空白/大小写归一并避免 `M1` 命中 `M10`；目录、图片和页码从派生产物删除；表格只做白名单文本匹配；公式和其他块继承标题；所有标题调用 LLM；正文按每轮最多 3 个 `TEXT/LIST` 块累计且不跨标题，最终拆块保存来源链。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/business/product_parsing/test_model_scope_classifier.py -v`，结果 `4 passed`。
- 2026-08-06：新增标题/正文严格 JSON Schema、中文 Prompt 及 `DeepSeekProductModelScopeAnalyzer`。适配器校验证据块、型号白名单和正文实际提及集合；`allow_need_more=false` 时拒绝继续索要下文；逐块鉴别 Prompt 超限直接失败而不截断；网络、JSON 和结构错误共享有限重试预算。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/agents/test_product_model_scope_output_schemas.py tests/unit/infrastructure/llm/test_deepseek_product_model_scope_analyzer.py -v`，结果 `8 passed`。
- 2026-08-06：新增 `RunProductModelScopeAnalysisHandler`、`RetryProductModelScopeAnalysisHandler`、`DownloadProductModelScopeResultHandler`。后续任务优先复用父分析的 DocumentIR；文件名直接判为多型号时补做解析并回填父分析产物；派生 JSON 保存成功后才完成任务。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/application/test_classify_product_model_scope.py -v`，结果 `3 passed`。
- 2026-08-06：新增 `MinioProductModelScopeArtifactStore` 和下载字节上限包装器。原始 DocumentIR 下载后严格 JSON/Pydantic 校验；派生产物按文档、版本和尝试次数写入独立对象键；超限下载在写临时流时立即失败。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/infrastructure/storage/test_product_model_scope_artifact_store.py -v`，结果 `2 passed`。
- 2026-08-06：新增 `product_document_model_scope_analyses` 迁移、SQLAlchemy 模型及 `SqlAlchemyProductModelScopeAnalysisRepository`，实现型号快照幂等创建、跳锁领取、租约、完成、失败和重试。父仓储的机器 `complete` 与人工 `save_human_review` 会在同一事务中为 `MULTIPLE` 结论创建后续任务。迁移 `20260806_05` 已应用到本地 PostgreSQL 并确认为唯一 head；独立临时数据库已完成 `upgrade head → downgrade 20260804_04 → upgrade head` 往返验证并删除；使用 `RUN_INTEGRATION_TESTS=1` 执行 `tests/integration/test_product_model_scope_repository.py tests/integration/test_product_scope_repository.py -v`，结果 `2 passed`。
- 2026-08-06：新增独立 `ProductModelScopeWorker` 及构建入口，复用现有 PDF/DOCX 解析器、DeepSeek 配置和 MinIO，使用独立轮询/租约/心跳配置；业务失败只保存异常类型，日志不记录异常消息。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/infrastructure/tasks/test_product_model_scope_worker.py -v`，结果 `2 passed`。
- 2026-08-06：现有范围查询新增 `model_scope_status/error_code/analysis_version/result_available`；新增派生 JSON 流式下载和失败后续任务重试接口，均已进入 FastAPI OpenAPI/Scalar。下载使用受限临时流、固定分块并在响应结束关闭。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/api/test_product_model_scope.py tests/api/test_product_document_scope.py -v`，结果 `7 passed`。
- 2026-08-06：新增真实 `DeepSeekProductModelScopeAnalyzer` 配合内存 DocumentIR 的端到端测试，覆盖物理页、多级标题、表格、跨段 `NEED_MORE` 和结构页场景，结果 `2 passed`。最终执行 `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider`，共收集 `126` 项，结果 `121 passed, 5 skipped`；跳过项均为需要显式集成环境开关的既有测试。

### 3.5 类别画像知识库（实施记录，2026-08-07 最新设计覆盖以下历史记录）

- 2026-08-07：最终类别画像只保留四张 PostgreSQL 表，并且每张表只保存人工维护的最新数据。`product_categories` 使用唯一 `name` 作为人工标识，删除 `code`、`aliases`、`core_concept`、`source_type` 和 `profile_version`；`product_category_features` 只接受 PURPOSE、SCENARIO、TARGET_OBJECT、FUNCTION、TECHNOLOGY 五类语义特征，删除分类规则、`normalized_feature` 和 `sort_order`；`product_category_boundaries` 删除相似原因与双向决策规则。
- 2026-08-07：`product_category_embeddings` 仅保存 Elasticsearch 向量生成元数据：类别、向量类型、源文本、SHA-256、模型、维度和时间戳。PostgreSQL 不启用或查询 pgvector，不保存 `embedding`、`profile_version`、`text_type`；`(category_id, vector_type)` 是 Elasticsearch 文档的稳定业务键。`pgvector` 运行依赖及 wheel 已移除。
- 2026-08-07：`SqlAlchemyCategoryProfileRepository` 提供 `create`、`get_by_id`、`get_by_name`、`update`、`save_boundary`、`get_boundary`、`replace_embedding_metadata` 和 `mark_embedding_failed`。更新整体覆盖最新画像并标记 DIRTY；六类元数据校验源文本后原子 upsert 并标记 READY；向量检索由 Elasticsearch 负责。验证：领域测试 `10 passed`、真实 PostgreSQL 集成测试 `1 passed`、迁移已完成 `downgrade 20260806_05 -> upgrade head` 且 `alembic check` 无漂移。

- 2026-08-06：新增 `app.domain.category_profile` 领域契约。`normalize_category_text`、`normalize_category_term`、`normalize_category_code` 负责 NFKC、空白、大小写和业务编码规范化；`CategoryProfileData` 校验层级、ACTIVE 身份与 PURPOSE/SCENARIO/FUNCTION/TECHNOLOGY 完整性；`CategoryFeature` 校验语义特征、正负规则和硬排除的权重边界；`CategoryBoundaryData` 将类别对及双向字段规范到固定 UUID 顺序；`build_category_embedding_sources` 只从身份和正向语义画像生成 IDENTITY/PURPOSE/FUNCTION/TECHNOLOGY/SCENARIO/FULL_PROFILE 六类确定性文本，排除关键词、示例、边界和负向规则；`validate_complete_embedding_set` 拒绝缺失、重复、非 1024 维、非有限值和零向量。验证命令：`.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/domain/test_category_profile.py -v`，结果 `10 passed`。
- 2026-08-06：新增 `product_categories`、`product_category_features`、`product_category_boundaries`、`product_category_embeddings` 四表迁移及 SQLAlchemy 模型，数据库启用 pgvector，类别别名/关键词使用 `TEXT[]`、示例使用受领域模型约束的 JSONB、边界双向数组保存在单行、向量固定为 `qwen3.7-text-embedding` 的 `VECTOR(1024)`；没有新增 terms、boundary_items 或 examples 独立表。`pgvector==0.5.0` 已锁定并将 wheel 手动保存到 `wheelhouse`。迁移 `20260806_06` 已应用到本地 PostgreSQL，`alembic check` 无漂移，并完成 `upgrade head → downgrade 20260806_05 → upgrade head` 往返验证。
- 2026-08-06：新增 `SqlAlchemyCategoryProfileRepository`。`create`、`get_by_id`、`get_by_code`、`update` 维护类别与特征整体事务和 `profile_version` 乐观锁；`save_boundary`、`get_boundary` 维护唯一规范类别对；`replace_embeddings` 在核对画像版本及确定性输入文本后原子替换六向量；`mark_embedding_failed` 只允许当前版本记录失败；`find_similar` 仅在 ACTIVE、READY、同画像版本、同模型和同维度范围内执行精确余弦检索。真实 PostgreSQL 验证命令：`$env:RUN_INTEGRATION_TESTS='1'; .\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/integration/test_category_profile_repository.py -v`，结果 `1 passed`；全量测试收集 `137` 项，结果 `131 passed, 6 skipped`。
