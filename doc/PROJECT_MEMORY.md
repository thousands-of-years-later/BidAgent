# BidAgent 项目记忆

更新时间：2026-08-07

本文档是当前仓库已经实现并达成一致的长期设计基线。后续修改业务规则、公共契约、数据库结构、对象键或异步流程时，必须同步更新本文档。本文档只把代码和迁移中已经存在的能力标记为“已实现”；未来设想必须明确标记为“未实现”。

## 1. 当前实现边界

当前仓库已经形成三个相互衔接的纵向能力：

1. 产品 PDF/DOCX 上传、版本管理和单产品/多型号范围判定。
2. 对最终结论为 MULTIPLE 的文档执行逐块型号适用范围鉴别，生成不可变派生 JSON。
3. 人工维护产品类别画像、语义特征、易混淆边界和 Elasticsearch 向量元数据。

当前没有在本仓库内完成招标文件解析、最终产品匹配报告或类别画像管理 HTTP 接口。此类能力后续实现时仍须遵守本文档中的 UNKNOWN、证据链、事务一致性和 OpenAPI 约束。

## 2. 核心业务原则

1. 公司拥有数百个最小子产品；每个子产品只属于一个产品线或分类标签。
2. 一份产品说明书可能覆盖多个具体型号；标签和产品线只用于缩小检索范围，不能代替具体型号事实。
3. 产品范围结论只有 SINGLE、MULTIPLE、UNKNOWN。缺少证据或证据冲突时必须保留 UNKNOWN，不能猜测为通过或失败。
4. MinerU、LLM、MinIO、数据库或响应契约异常属于任务 FAILED，不属于业务 UNKNOWN。
5. MULTIPLE 的第一阶段产品型号列表是第二阶段不可扩充的完整白名单。
6. 原始 DocumentIR v2.0 永不被逐块鉴别结果覆盖；第二阶段只生成独立派生产物。
7. 所有结论必须保留来源块、分析步骤或对象键，保证能够回溯到原始文档。
8. 日志、错误码和数据库失败记录不得包含密钥、Prompt、上游原始响应或敏感文档正文。

## 3. 架构与依赖方向

### 3.1 分层职责

- app/api：FastAPI HTTP 契约、状态码和流式响应，不执行耗时解析。
- app/application：用例编排和事务边界，只依赖领域模型与端口。
- app/domain：状态、值对象、不可变结果契约和确定性校验。
- app/business：文档证据选择、标题作用域、型号匹配和派生转换规则。
- app/infrastructure/db：PostgreSQL 模型、仓储、跳锁领取和租约。
- app/infrastructure/parsing：PDF MinerU 与 DOCX OOXML 解析适配。
- app/infrastructure/llm：DeepSeek JSON Output、超时、有限退避和业务校验。
- app/infrastructure/storage：MinIO 原文与 JSON 产物的流式存取。
- app/infrastructure/tasks：两个独立 Worker 的组合根和轮询生命周期。

依赖方向固定为 API/Worker → Application → Domain/Ports；Infrastructure 实现 Ports。业务层不得反向依赖 FastAPI、SQLAlchemy、MinIO 或 DeepSeek SDK 细节。

### 3.2 外部资源职责

- PostgreSQL：保存文档元数据、任务状态、结论、证据审计、人工审核、类别画像和向量元数据。
- MinIO：保存原始 PDF/DOCX、MinerU JSON、DocumentIR 和逐块型号范围派生 JSON。
- MinerU 3.4.4：仅解析 PDF；DOCX 不调用 MinerU Office 后端。
- DeepSeek：执行第一阶段范围判断和第二阶段正文范围判断；标题型号由程序确定性匹配提取，不调用 LLM。
- Elasticsearch：保存和检索类别向量值；PostgreSQL 不保存向量列，也不执行向量距离查询。

## 4. 核心领域契约

### 4.1 原始文档与 DocumentIR

- OriDocument 保存文档 ID、文件名、格式、SHA-256、内部版本、上传时间、页数和源对象键。
- 当前只接受 PDF 与 DOCX。
- PDF 保存真实物理页数；未渲染 DOCX 的 page_count 保持为空，不根据 OOXML 节数伪造页数。
- DocumentIR 当前 schema_version 为 2.0。
- DocumentIR 块保留稳定 block_id、块类型、文本、标题级别、可用时的页码和 bbox，以及 PDF JSON Pointer 或 DOCX OOXML 路径/书签来源。

### 4.2 第一阶段产品范围

- ProductScopeDecision：SINGLE、MULTIPLE、UNKNOWN。
- ProductScopeAnalysisStatus：QUEUED、TITLE_ANALYZING、PARSING、页面/结构窗口分析状态、NEEDS_HUMAN_REVIEW、COMPLETED、FAILED。
- ProductScopeAnalysisStage：DOCUMENT_TITLE、前 10/20 页、前 10/20/30 个结构单元、HUMAN_REVIEW。
- SINGLE 必须且只能包含一个产品身份。
- MULTIPLE 必须包含至少两个去重后的具体型号。
- UNKNOWN 完成机器流程后进入 NEEDS_HUMAN_REVIEW。

### 4.3 第二阶段逐块型号范围

- ProductModelScopeAnalysisStatus：QUEUED、ANALYZING、COMPLETED、FAILED。
- ScopedDocumentIR 保存型号白名单、原始 DocumentIR 版本、页面映射和派生块。
- ScopedDocumentBlock 的 applicable_models 必须非空、去重并全部属于白名单。
- source_block_ids 和来源引用记录跨段聚合、拆分和替换的证据链。
- 标题型号由程序用与正文相同的确定性匹配提取：命中白名单型号就声明该范围，未命中则继承父级；标题不再调用 LLM。
- 正文 LLM 输出只能是 NEED_MORE 或 COMPLETE；COMPLETE 再分为 INHERITED 和 MODEL_FACT 片段。

### 4.4 类别画像

- CategoryStatus：DRAFT、ACTIVE、INACTIVE。
- CategoryEmbeddingStatus：DIRTY、READY、FAILED。
- CategoryFeatureType：PURPOSE、SCENARIO、TARGET_OBJECT、FUNCTION、TECHNOLOGY。
- CategoryVectorType：IDENTITY、PURPOSE、FUNCTION、TECHNOLOGY、SCENARIO、FULL_PROFILE。
- BoundaryStatus：DRAFT、ACTIVE、INACTIVE。
- 类别文本统一执行 NFKC 与空白折叠；比较和数组去重使用大小写无关键。

## 5. 端到端流程一：上传与单/多型号判定

### 5.1 上传

1. POST /api/v1/products/documents 接收 PDF 或 DOCX。
2. 校验扩展名、媒体类型、文件签名、上传大小；DOCX 额外校验 ZIP 必需成员且不解压不可信内容。
3. 流式计算 SHA-256 并按哈希对象键写入 MinIO。
4. PostgreSQL 事务与 advisory lock 保证同一文件名的版本分配安全。
5. 相同文件名和相同内容的重试复用已有版本；内容变化时版本递增。
6. 文档元数据成功后幂等创建唯一的 product_document_scope_analyses 任务。
7. API 立即返回，不等待 MinerU 或 LLM。

### 5.2 ProductScopeWorker

1. 使用 FOR UPDATE SKIP LOCKED 领取 QUEUED 或租约已过期的任务。
2. 首先把去除扩展名的文件名作为文档标题发送给 LLM。
3. 标题得到合法 SINGLE 或 MULTIPLE 后立即完成父任务；标题直接得到 MULTIPLE 时可以暂时没有 DocumentIR。
4. 标题无法确定时进入全文解析：
   - PDF 使用 MinerU 3.4.4，保存 middle.json、content_list.json 和 DocumentIR v2.0。
   - DOCX 使用本地受限 OOXML 解析，保存 DocumentIR v2.0，不调用 MinerU。
5. PDF 首先分析前 10 个物理页的标题和目录候选，仍未知时分析完整前 20 页。
6. DOCX 按文档顺序合并目录项和正文标题，增量分析第 1–10、11–20、21–30 个结构候选，不重复发送前一窗口。
7. 每个候选窗口由 LLM 选出最多 3 个优先候选；候选不少于 3 个时必须选满 3 个。
8. 候选对应的标题和正文按优先级逐个判断；首次得到合法且含具体产品的 SINGLE/MULTIPLE 后立即停止。
9. 仍无确定结论时保存 UNKNOWN 并进入 NEEDS_HUMAN_REVIEW。
10. 每次 LLM 阶段把候选块 ID、阶段、结构化输出和结论写入 product_document_analysis_steps。

### 5.3 人工审核与重试

- 人工审核只允许处理 NEEDS_HUMAN_REVIEW，使用 analysis_version 做乐观并发控制。
- 人工审核不覆盖机器步骤和机器结论，而是追加 product_document_human_reviews，并更新最终结论。
- 第一阶段重试只允许 FAILED，父任务重新排队并增加尝试次数。
- 机器完成或人工审核得到 MULTIPLE 时，父结论更新与第二阶段任务创建在同一 PostgreSQL 事务内完成。

## 6. 端到端流程二：MULTIPLE 文档逐块型号范围

### 6.1 任务创建与输入

1. 每个父分析最多有一个 product_document_model_scope_analyses 任务，父分析 ID 受唯一约束保护。
2. models 保存第一阶段 products.model 的去重快照，至少两个型号。
3. ProductModelScopeWorker 使用独立轮询、租约和心跳领取任务。
4. 父分析已有 DocumentIR 时直接复用。
5. 文件名阶段直接判定 MULTIPLE 且没有 DocumentIR 时，第二阶段补做 PDF/DOCX 全文解析并回填父分析的解析对象键和页数。

### 6.2 确定性块规则

| 原块类型 | 派生行为 |
|---|---|
| INDEX | 删除，不进入派生 JSON |
| TITLE | 不发送 LLM；用与正文相同的确定性匹配提取标题中的白名单型号，命中则覆盖父范围，否则继承；无父标题时适用全部白名单 |
| TEXT、LIST | 未命中型号时继承标题范围；命中白名单型号时进入正文 LLM 流程 |
| TABLE | 不发送 LLM；命中哪些白名单型号就属于哪些型号，否则继承标题范围 |
| EQUATION、OTHER | 不发送 LLM，直接继承标题范围 |
| IMAGE、PAGE_NUMBER | 删除，不进入派生 JSON |

标题栈按 level 维护，缺失级别按一级处理。子标题显式型号优先于父标题；无标题正文、列表、表格、公式和其他块适用全部白名单型号。

型号匹配统一执行 NFKC、大小写和空白规范化，并使用边界规则避免 M1 误命中 M10。第二阶段不得把文档中出现但不在白名单内的文本扩充为新型号。

### 6.3 正文 NEED_MORE 循环

1. 首次只发送触发 TEXT/LIST 块、当前标题范围、继承型号和完整白名单。
2. LLM 返回 NEED_MORE 时，每轮累计追加后续最多 3 个 TEXT/LIST 块。
3. 不能跨越下一个任意级别标题；表格、公式、图片等既不发送，也不计入 3 个正文块。
4. 当前标题正文全部发送后，最终请求设置 allow_need_more=false；再次返回 NEED_MORE 视为契约错误。
5. Prompt 超过配置上限时任务直接失败，不截断后继续产生不完整事实。
6. COMPLETE 至少包含一个非空片段。
7. INHERITED 片段由程序强制赋予当前标题型号范围。
8. MODEL_FACT 型号必须在白名单内，且必须实际出现在本轮累计输入。
9. 触发块和所有作为下文发送的块一起消费，由派生片段替换；后续遍历不得重复处理。
10. 派生块放在触发块所在页和位置；跨页来源保留在 source_block_ids，空页面仍保留物理页映射。

### 6.4 产物、完成与重试

- 派生 JSON 先写 MinIO，再把 result_object_key 和 COMPLETED 提交到 PostgreSQL。
- 数据库提交失败最多留下无引用对象，不能留下指向不存在对象的数据库记录。
- 第二阶段失败不改变父级已确认的 MULTIPLE 结论。
- 第二阶段重试只允许 FAILED；attempt_count 增加，并写入新的 attempt 路径。
- 下载使用受限 SpooledTemporaryFile、明确最大字节数和固定分块，响应结束后关闭流。

## 7. 端到端流程三：类别画像知识库

### 7.1 维护边界

- 类别画像由人工在客户交付前预置。
- PostgreSQL 四张类别表只保存当前最新内容，不保存画像版本、特征版本或历史向量。
- 更新类别使用完整画像替换；成功写入主体与特征后 embedding_status 变为 DIRTY。
- ACTIVE 类别必须有非空定义，并至少具备 PURPOSE、SCENARIO、FUNCTION、TECHNOLOGY 四类特征；TARGET_OBJECT 可选。
- 当前已实现领域契约、PostgreSQL 模型、迁移和仓储，尚未提供类别管理 HTTP API。

### 7.2 类别边界

- 一对易混淆类别只保存一条边界记录。
- category_a_id 与 category_b_id 按 UUID 固定升序保存，并受唯一约束保护。
- 边界保存关键差异、共同特征及两侧独有特征。
- 规则证据、边界证据或向量证据冲突时，上层分类必须保留 UNKNOWN。

### 7.3 Elasticsearch 向量一致性

- 每个类别固定维护 IDENTITY、PURPOSE、FUNCTION、TECHNOLOGY、SCENARIO、FULL_PROFILE 六类向量。
- 向量模型固定为 qwen3.7-text-embedding，维度固定为 1024。
- IDENTITY 来源为类别名称与定义。
- PURPOSE、FUNCTION、TECHNOLOGY、SCENARIO 分别来源于对应语义特征。
- FULL_PROFILE 汇总身份、四类必需特征和可选 TARGET_OBJECT。
- keywords、search_boost_terms、examples 和类别边界不进入 embedding 源文本。
- 特征按归一化文本稳定排序，源文本使用 SHA-256 生成 source_hash。
- Elasticsearch 写入六类向量成功后，replace_embedding_metadata 锁定类别，校验六类元数据与当前画像一致，再在同一事务内 upsert 元数据并把类别设置为 READY。
- 任一校验或数据库写入失败时事务回滚；外部向量生成失败调用 mark_embedding_failed，把类别设置为 FAILED。
- PostgreSQL 不保存 embedding 值，不提供 find_similar；候选召回、ACTIVE/READY 过滤和相似度排序由 Elasticsearch 适配层负责。

## 8. PostgreSQL 业务表清单

当前共 9 张业务表。

### 8.1 ori_documents

用途：保存原始产品文档的每个内部版本。

关键字段：id、file_name、file_format、file_hash、version、upload_date、page_count、object_key。

约束：

- file_format 只允许 PDF、DOCX。
- version 大于等于 1。
- page_count 为空或非负。
- file_name 与 version 唯一。
- 当前表没有失效日期字段。

### 8.2 product_document_scope_analyses

用途：一份 ori_documents 对应的唯一第一阶段范围任务。

关键字段：document_id、status、machine_decision、final_decision、products、source_stage、page_count、三个解析对象键、error_code、version、attempt_count、lease_owner、lease_until、时间戳。

约束与关系：

- document_id 外键指向 ori_documents，删除策略 RESTRICT。
- document_id 唯一，保证一份文档只有一个父分析。
- 状态、结论和阶段受枚举 CHECK 约束。
- status 与 lease_until 建立领取索引。

### 8.3 product_document_analysis_steps

用途：保存第一阶段每次 LLM 证据步骤。

关键字段：analysis_id、stage、attempt_number、candidate_block_ids、decision、output_json、created_at。

约束与关系：

- analysis_id 外键指向 product_document_scope_analyses，删除策略 RESTRICT。
- analysis_id、stage、attempt_number 唯一。
- candidate_block_ids 只允许引用本次提供给 LLM 的候选证据。

### 8.4 product_document_human_reviews

用途：追加保存 UNKNOWN 的人工最终判定历史。

关键字段：analysis_id、decision、products、created_at。

约束与关系：

- analysis_id 外键指向 product_document_scope_analyses，删除策略 RESTRICT。
- decision 只允许 SINGLE 或 MULTIPLE。
- 人工记录不覆盖 product_document_analysis_steps。

### 8.5 product_document_model_scope_analyses

用途：保存最终 MULTIPLE 父分析的唯一第二阶段逐块型号范围任务。

关键字段：product_scope_analysis_id、status、models、result_object_key、error_code、version、attempt_count、lease_owner、lease_until、时间戳。

约束与关系：

- product_scope_analysis_id 外键指向 product_document_scope_analyses，删除策略 RESTRICT。
- product_scope_analysis_id 唯一。
- models JSON 数组至少两个元素。
- status 与 lease_until 建立领取索引。

### 8.6 product_categories

用途：保存人工维护的类别当前主体。

关键字段：id、name、parent_id、category_level、definition、keywords、search_boost_terms、examples、status、embedding_status、时间戳。

约束与关系：

- name 唯一。
- parent_id 自关联且不得等于自身，删除策略 RESTRICT。
- category_level 大于等于 1。
- ACTIVE 类别定义不能为空。
- examples 必须是 JSON 对象。

### 8.7 product_category_features

用途：保存类别当前语义特征。

关键字段：category_id、feature_type、feature_text、description、weight、时间戳。

约束与关系：

- category_id 外键指向 product_categories，删除策略 CASCADE。
- category_id、feature_type、feature_text 唯一。
- weight 为空或位于 (0, 1]。
- 领域层进一步拒绝 NFKC、空白和大小写归一后等价的重复特征。

### 8.8 product_category_boundaries

用途：保存一对易混淆类别的当前边界。

关键字段：category_a_id、category_b_id、key_difference、shared_features、category_a_features、category_b_features、status、时间戳。

约束与关系：

- 两个类别外键均指向 product_categories，删除策略 RESTRICT。
- category_a_id 必须小于 category_b_id。
- category_a_id 与 category_b_id 组合唯一。

### 8.9 product_category_embeddings

用途：保存 Elasticsearch 六类向量的生成元数据，不保存向量值。

关键字段：category_id、vector_type、source_text、source_hash、model_name、dimension、时间戳。

约束与关系：

- category_id 外键指向 product_categories，删除策略 CASCADE。
- category_id 与 vector_type 唯一，也是 Elasticsearch 文档的稳定业务键。
- model_name 固定为 qwen3.7-text-embedding。
- dimension 固定为 1024。
- source_hash 是 64 位 SHA-256 十六进制文本。

## 9. 对象存储契约

### 9.1 原始文档

路径：ori-documents/{sha256前2位}/{sha256}.pdf 或 .docx

相同字节内容共享稳定对象键；数据库仍按文件名和内部版本保存文档记录。

### 9.2 PDF 解析产物

- product-scope/{document_id}/mineru-{parser_version}/middle.json
- product-scope/{document_id}/mineru-{parser_version}/content_list.json
- product-scope/{document_id}/mineru-{parser_version}/document_ir-v2.0.json

### 9.3 DOCX 解析产物

- product-scope/{document_id}/docx-ooxml-1.1/document_ir-v2.0.json

### 9.4 逐块型号范围产物

- product-scope/{document_id}/model-scope-1.0/attempt-{attempt}/document_ir-model-scope-v1.0.json

每次重试使用新的 attempt 路径，不能覆盖原始 DocumentIR 或之前尝试的派生结果。

## 10. 事务、幂等、租约与补偿

1. 上传通过哈希对象键、文件名 advisory lock 和数据库唯一约束实现重试幂等。
2. 父任务和第二阶段任务均使用 FOR UPDATE SKIP LOCKED、lease_owner、lease_until 和心跳保证多 Worker 并发安全。
3. Worker 异常退出后，任务在租约过期后可被其他 Worker 重新领取。
4. 父级 MULTIPLE 结论与第二阶段任务创建必须在同一 PostgreSQL 事务提交。
5. 对象存储与数据库采用“先对象、后对象键”的顺序；数据库失败允许无引用对象，不允许悬空对象键。
6. 第一阶段和第二阶段只允许 FAILED 状态重试；重试增加 attempt_count，不改变已经确定的父级 MULTIPLE。
7. 人工审核使用版本号防止并发覆盖。
8. 错误记录只保存异常类型；上游响应和原文不进入 error_code 或日志。

## 11. HTTP 与 OpenAPI

当前业务接口：

- POST /api/v1/products/documents：上传 PDF/DOCX 并创建第一阶段任务。
- GET /api/v1/products/documents/{document_id}/scope-analysis：查询父分析及第二阶段兼容状态字段。
- PUT /api/v1/products/documents/{document_id}/scope-analysis/human-review：提交 UNKNOWN 的人工结论。
- POST /api/v1/products/documents/{document_id}/scope-analysis/retry：重试 FAILED 父任务。
- GET /api/v1/products/documents/{document_id}/model-scope-analysis/result：流式下载已完成的派生 JSON。
- POST /api/v1/products/documents/{document_id}/model-scope-analysis/retry：重试 FAILED 第二阶段任务。

第二阶段查询兼容字段包括 model_scope_status、model_scope_error_code、model_scope_analysis_version、model_scope_result_available。

Scalar 是唯一交互式 API 文档入口，路径为 /scalar。所有新增 HTTP 业务接口必须进入 FastAPI OpenAPI。

## 12. 部署与运行条件

- PostgreSQL、MinIO 是产品文档流程的基础依赖。
- PDF 全文解析需要 MinerU 3.4.4；DOCX 解析不需要 MinerU。
- ProductScopeWorker 和 ProductModelScopeWorker 必须独立启动。
- 两个需要 LLM 的 Worker 均需配置 DeepSeek 密钥。
- 类别向量完整流程需要 Elasticsearch 与 qwen3.7-text-embedding 服务；密钥和实际连接信息不得提交仓库。
- 产品知识分块固定使用本地 Qwen3-Embedding tokenizer；`tokenizers==0.23.1` 与 tokenizer JSON 均须离线准备并校验固定 SHA-256，运行时不得联网下载。
- 当前迁移链包含：
  - 20260802_01：原始产品文档。
  - 20260804_02：第一阶段范围分析、步骤和人工审核。
  - 20260804_03：允许 DOCX。
  - 20260804_04：DOCX 结构窗口阶段。
  - 20260806_05：第二阶段逐块型号范围任务。
  - 20260806_06：类别画像四表。
  - 20260808_07：产品、产品语义块和产品 KV 参数表。

## 13. 最近验证基线

以下是已经记录的最近一次真实验证，不代表本次纯文档重写重新运行了全部测试：

- 多型号逐块范围功能完成时：完整测试 121 passed、5 skipped；第二阶段真实适配器端到端测试 2 passed；PostgreSQL 仓储集成测试 2 passed。
- 迁移 20260806_05：独立临时数据库完成 upgrade head → downgrade 20260804_04 → upgrade head。
- 类别画像：领域测试 10 passed；真实 PostgreSQL 集成测试 1 passed。
- 类别画像完成后的仓库完整测试：131 passed、6 skipped。
- 迁移 20260806_06：已验证 downgrade 20260806_05 → upgrade head，且 alembic check 无漂移。
- 产品按型号分块完成后：默认完整测试 `166 passed、11 skipped`；真实 PostgreSQL 产品仓储与真实 MinIO 分块集成测试 `3 passed`；`alembic check` 无漂移。

跳过项由显式集成环境开关控制，不能把 skipped 解释为测试通过。后续功能完成后，应使用最新真实命令和结果替换本节基线。

## 14. 已知边界与后续约束

- 第一阶段遗漏的型号不会被第二阶段自动发现或扩充；这是已接受的白名单约束。
- DOCX 未渲染时没有可靠物理页映射。
- 类别画像目前没有管理 HTTP API，Elasticsearch 召回适配层也不属于当前 PostgreSQL 仓储职责。
- 当前类别表只保存最新状态；如未来需要版本审计，必须新增明确版本模型和迁移，不能复用 updated_at 冒充历史。
- 若未来接入招标文档解析、产品召回和匹配报告，任何证据冲突必须保留 UNKNOWN，并沿 DocumentIR、类别边界和模型事实保存完整证据链。

## 15. 变更记录

- 2026-08-06：完成产品文档第一阶段范围分析、第二阶段逐块型号适用范围及类别画像数据模型。
- 2026-08-07：按当前代码、迁移和持久化契约重写项目记忆，集中补全整体架构、三条流程、9 张业务表、对象键、一致性策略、接口和部署边界；本次只修改文档，不改变业务行为。
- 2026-08-07：新增真实 LLM 完整流水线 token 统计端到端测试 `tests/integration/test_product_model_scope_token_e2e.py`（「上传 → 产品数量判定 → 型号-内容判定」，token 只统计型号-内容判定阶段的标题/正文两类调用，产品数量判定阶段使用不统计的原始分析器，型号白名单来自真实判定结果；控制台输出逐块适用型号便于人工核对）。
- 2026-08-07：修复派生 JSON 无法往返校验的领域契约缺陷：`ScopedDocumentBlock.source_block_ids` 由 `@computed_field` 改为普通字段，校验必须与 `source_blocks` 顺序一致、未提供时自动派生；JSON 输出格式不变、旧产物兼容、schema_version 无需升级。新增 3 个往返/一致性单测，全量 `134 passed, 8 skipped`。
- 2026-08-07：修复标题型号判定失败不可自愈的问题。`ModelScopeDocumentTransformer._validate_heading_output` 原要求 LLM 返回的型号集合与确定性 matcher 在标题文本中的匹配集合完全相等，标题写法变体（如 `ECG1000` vs 白名单 `ECG-1000`）会导致整个任务 FAILED 且重试无效；现改为只校验 `evidence_block_id` 契约，型号白名单存在性校验由 `DeepSeekProductModelScopeAnalyzer` 适配器负责并触发有限重试，标题型号采用 canonicalize 映射回白名单原文。同时强化 `HEADING_SCOPE_SYSTEM_PROMPT`：EXPLICIT 时 models 必须从 all_models 原样选择、格式完全相同。新增变体标题单测，全量 `135 passed, 8 skipped`。
- 2026-08-07：正文型号判定改为「LLM 自行提取内容-型号」。不再把程序确定性匹配的 `mentioned_models` 发送给 LLM（删除 `classify_body_scope` 端口、适配器、prompt 构建、transformer 调用链中的该参数）；`MODEL_FACT` 的 models 由 LLM 从正文语义自行提取，适配器只校验输出型号存在于白名单（`all_models`）、白名单外触发有限重试，transformer 侧 `_body_output_blocks` 删除 mentioned 子集硬校验、保留 canonicalize 映射回白名单原文。`BODY_SCOPE_SYSTEM_PROMPT` 同步强化：models 必须从 all_models 原样选择、格式完全相同。正文触发条件不变（`matcher.find` 命中白名单型号才调用 LLM）。新增变体写法正文提取与白名单外拒绝单测，全量 `138 passed, 8 skipped`。
- 2026-08-07：LLM JSON 解析失败诊断输出。两个 DeepSeek 分析器（product scope / model scope）的 `_parse_json_response` 在响应体非法、契约非法、内容截断、内容为空、内容 JSON 非法五种失败路径均把 LLM 原始返回内容（`content` 或 `response.text`）以 `===` 分隔线打印到控制台，便于人工定位格式问题；重试语义与异常类型不变。全量 `138 passed, 8 skipped`。
- 2026-08-07：标题型号改为由程序确定性提取，不再调用 LLM。`ModelScopeDocumentTransformer._transform_title` 改用与正文相同的 `ConcreteModelMatcher.find` 提取标题中的白名单型号：命中即声明该范围（含变体写法不命中时回退继承父级），未命中继承；删除 `judge_heading_scope` 端口、DeepSeek 适配器方法、`HEADING_SCOPE_SYSTEM_PROMPT`/`build_heading_scope_user_prompt`、`HeadingScopeOutput`/`HeadingScopeDecision` 及 `_validate_heading_output`；e2e token 统计只含正文判定调用。
- 2026-08-09：完成按型号白名单读取 MinIO 派生 JSON、标题路径分块、100/600 token 合并切分、表格行级型号隔离、正文/表格 KV 提取及整文档原子落库；无新增 HTTP 接口或数据库结构。

## 16. 产品知识持久化整体设计与运行流程

### 16.1 整体设计

产品知识只使用原始文档版本作为版本边界，不创建独立产品内容版本。关系固定为 `ori_documents 1:N products`、`product_categories 1:N products`、`products 1:N product_semantic_texts` 和 `products 1:N product_specifications`。

`products` 保存 `id`、固定为 2 的 `category_level`、`category_id`、`document_id`、产品名称、可空具体型号、实际使用的 MinIO 派生 JSON 对象键及其 SHA-256、人工状态、向量聚合状态和时间戳。`document_id` 直接关联 `ori_documents.id`，产品版本统一读取对应原始文档的 `version`；不保存分析任务 ID、扩展 metadata、来源 schema 版本、型号归一键、厂商、品牌、别名或独立内容版本。类别表增加 `(id, category_level)` 唯一约束，产品通过组合外键和 `category_level = 2` 检查在 PostgreSQL 层保证只能属于第二级类别。同一文档版本内，无型号产品按 `(document_id, name)` 唯一，有型号产品按 `(document_id, name, model)` 唯一；不同原始文档版本允许出现相同产品。

`product_semantic_texts` 不区分语义类型，每行保存一个产品语义块、语义文本 SHA-256、非空来源证据数组、`sequence_no`、固定的 embedding 模型与维度、确定性 ES 文档 ID、向量状态、受限错误码和时间戳。`sequence_no` 是合并与切分完成后在单个产品内从 1 开始的连续顺序，`(product_id, sequence_no)` 唯一。实际向量只保存在 Elasticsearch，PostgreSQL 不保存向量列。

`product_specifications` 每行保存一个 KV 参数：`spec_name` 是键，`value_text` 或 `value_json` 是值，另存 `fact_status`、非空来源证据数组和时间戳。不保存参数组、归一键、原始值、数值专列、单位或排序号。同一产品的同名参数不设唯一约束；来源给出不同值时分别保存记录并标记 `CONFLICT`，不得静默覆盖或推断为确定值。

### 16.2 详细程序运行流程

1. 上游完成产品数量判定；多型号文档继续完成逐块型号范围处理。产品持久化不重复保存分析任务 ID，而是通过 `document_id` 沿既有唯一关系查询分析记录。
2. 单产品使用对应 DocumentIR，多型号产品使用型号范围派生 JSON；上游计算实际 MinIO 对象字节的 SHA-256，并把对象键和摘要随同该文档版本识别出的全部产品一次提交。
3. 仓储拒绝空产品批次、重复产品身份，以及混合多个文档版本、对象键或来源摘要的批次；事务内锁定原始文档和涉及的类别，要求文档存在且所有类别均为 ACTIVE 的 level=2 类别。
4. 产品批量插入使用 PostgreSQL 部分唯一索引和 `ON CONFLICT DO NOTHING` 处理并发重放；冲突后逐字段核对类别、文档、名称、型号、对象键、摘要和状态，完全相同则返回原记录，否则整体回滚并报告持久化冲突。单产品没有具体型号时合法保存 `model = NULL`。
5. 文档处理器将产品适用的正文和表格语义内容转为统一语义块。每个块必须携带产品内连续 `sequence_no` 和至少一个来源引用；来源引用保存稳定块 ID、JSON Pointer 或 OOXML 路径、可用时的物理页码及表格行列位置。
6. 语义块首次保存时按产品内序号写入，ES 文档 ID 固定为 `product-semantic:{product_id}:{sequence_no}`，语义行和产品聚合向量状态均为 `DIRTY`。已经创建语义集合后不得改变序号集合，避免缺少 ES 删除 outbox 时产生孤儿向量；相同序号的文本变化使用相同 ES 文档 ID 覆盖，并重新标记 `DIRTY`。
7. 文档表格处理结果按一个 KV 一行整体替换到 `product_specifications`。标量可写 `value_text`，数组、范围或对象可写 `value_json`；两者至少一个存在。所有参数必须携带来源证据，同名冲突值以多行和 `CONFLICT` 状态共同保留。
8. ES Worker 使用语义行中固定的模型、维度、语义文本和确定性文档 ID 幂等写入向量。成功回写必须携带 `product_id`、产品内 `sequence_no` 和本次输入文本 SHA-256；仓储锁定产品和语义行，摘要与当前文本不一致时拒绝过期回写。
9. 单个语义块成功后标记为 `READY`；只有该产品全部语义块均为 `READY`，产品聚合状态才进入 `READY`。任一块失败时只保存受限异常类型，将该块和产品标记为 `FAILED`；重试成功可使用同一 ES 文档 ID 和摘要幂等恢复。
10. 产品检索只使用人工状态为 `ACTIVE`、聚合向量状态为 `READY` 且语义行状态为 `READY` 的记录。PostgreSQL 是产品身份、语义原文、KV 参数、证据链和状态的事实源；ES 成功而数据库提交失败时重复覆盖同一 ES 文档，数据库未进入 READY 的数据不得作为有效召回结果。

## 17. 按型号白名单进行文档分块与 KV 提取

### 17.1 整体设计

`ChunkProductDocumentHandler` 是已有 products 之后的同步应用用例，不新增 HTTP 接口、任务表或 Worker。它按 `document_id` 查询全部产品，只允许这些产品与 `ScopedDocumentIR.models` 规范化后一一对应，并要求全部产品共享同一个 MinIO 对象键和对象字节 SHA-256。`MinioProductModelScopeArtifactStore.load_scoped_document` 在受限下载后计算实际对象摘要，再执行 JSON 与 Pydantic 契约校验；摘要、文档 ID 或白名单任一不一致时不写数据库。

`ProductKnowledgeChunker` 按 `pages[].blocks` 原序遍历。任意 `TITLE` 都结束上一正文区间，标题 level 只维护 `父标题 > 子标题` 路径；正文包括 TEXT、LIST、TABLE、EQUATION 和 OTHER。最终块固定渲染为“标题路径/正文”，多个短标题单元合并时重复完整标签。普通块按 `applicable_models` 路由；所有来源引用按原文顺序去重并保留标题、正文和表格单元格证据。

token 计数固定使用本地 Qwen3-Embedding tokenizer 且 `add_special_tokens=False`，标签、路径、换行和正文全部计数。当前块不超过 100 token 时尝试吸收下一标题单元；合并超过 600 token 时，从下一正文中间字符所在完整句的起点切分，该句归后段，并递归处理仍超限的部分。拆出的每段重复标题路径。无可用句界的单个长句或标题路径自身超限时允许超过 600 token，其余最终块均不得超限。

### 17.2 表格和参数规则

表格支持简单矩形 HTML 和管线分隔文本，确定性识别两列 K/V、型号位于列头、型号位于行首三种结构。K 中包含具体型号的两列表格行只进入对应产品；列头或行首型号表只保留当前产品的列或行；K 中无型号的通用行复制给白名单全部产品。无法确定结构的表格仍按块原文进入其 `applicable_models`，但不猜测 KV。

普通可见文本逐行匹配单个 `K:V` 或 `K：V`，只按首个冒号切分并排除纯时间和裸 URL scheme。表格参数保存键和值单元格的零基行列证据，普通文本参数保存块级证据。规范化后同键同值合并为一条 CONFIRMED 并合并证据；同键异值分别保存并全部标记 CONFLICT。参数被提取后仍保留在语义正文中。

### 17.3 原子落库流程

1. 应用层在数据库事务外读取、验签和分块，任一型号没有可用语义块则整体失败。
2. 每个产品的最终块按结果顺序连续编号 1..N；来源摘要由最终 `semantic_text` 自动计算。
3. `replace_document_knowledge` 按稳定产品 ID 顺序锁定该文档全部产品，在单个 PostgreSQL 事务内保存全部语义块并整体替换参数。
4. 首次语义块和产品向量状态均为 DIRTY；相同序号文本变化复用 ES 文档 ID 并重新置 DIRTY。
5. 已存在语义块后序号集合不可改变；任何产品冲突或数据库异常都会回滚同一文档其他产品已经执行的修改。
6. 相同不可变 MinIO 对象可重复执行，结果内容、产品内序号和 ES 文档 ID 保持确定性。
