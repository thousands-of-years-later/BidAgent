from __future__ import annotations


class DocumentUploadError(Exception):
    """面向调用方的产品文档上传失败基类。"""


class InvalidDocumentError(DocumentUploadError):
    """上传内容不属于受支持且结构有效的文档格式时抛出。"""


class InvalidPdfError(InvalidDocumentError):
    """兼容旧调用方的 PDF 校验异常；新代码应使用 InvalidDocumentError。"""


class FileTooLargeError(DocumentUploadError):
    """上传文件超过配置的大小限制时抛出。"""


class ObjectStorageUnavailableError(DocumentUploadError):
    """MinIO 无法完成存储操作时抛出。"""


class PersistenceError(DocumentUploadError):
    """元数据无法持久化时抛出。"""


class ProductScopeAnalysisConflictError(Exception):
    """分析状态或乐观锁版本已被其他请求修改。"""


class ProductModelScopeAnalysisConflictError(Exception):
    """逐块型号范围任务状态不允许当前操作。"""


class InvalidCategoryProfileError(Exception):
    """类别层级、父子关系或完整性不符合业务契约。"""


class InvalidProductError(Exception):
    """产品、语义文本或结构化参数不符合持久化业务契约。"""


class ProductPersistenceConflictError(Exception):
    """相同文档产品或 Elasticsearch 写回与当前数据库快照冲突。"""


class ProductProfilePersistenceConflictError(Exception):
    """画像任务租约、全文快照或 generation 已过期。"""


class ProductCategoryClassificationConflictError(Exception):
    """Product 分类任务租约、版本或输入快照已发生变化。"""


class InvalidProductCategoryReviewError(Exception):
    """人工类别复核的状态、版本或类别选择不符合当前契约。"""


class ProductCategoryClassificationNotFoundError(Exception):
    """指定 Product 不存在当前分类任务。"""


class BidDeviceCategoryClassificationConflictError(Exception):
    """设备类别任务租约、版本或输入快照已经变化。"""


class InvalidBidDeviceCategoryReviewError(Exception):
    """设备类别人工复核状态、版本或类别选择不符合当前契约。"""


class BidDeviceCategoryClassificationNotFoundError(Exception):
    """指定设备不存在当前类别判定任务。"""


class BidDeviceProductComplianceNotFoundError(Exception):
    """指定设备、产品或要求不存在匹配任务。"""


class BidDeviceProductComplianceConflictError(Exception):
    """匹配状态、租约、输入快照或乐观锁版本已变化。"""


class InvalidBidDeviceProductComplianceError(Exception):
    """设备尚未归类、没有要求或人工证据不符合匹配契约。"""


class InvalidProductScopeReviewError(Exception):
    """人工审核请求不符合当前分析状态。"""


class EmbeddingResponseError(Exception):
    """远程 Embedding 成功响应不满足数量、索引或向量维度契约。"""


class VectorIndexError(Exception):
    """Elasticsearch 向量投影失败基类。"""


class VectorIndexUnavailableError(VectorIndexError):
    """Elasticsearch 网络或可重试服务端错误耗尽重试。"""


class VectorIndexContractError(VectorIndexError):
    """已存在索引的映射与当前应用契约不兼容。"""


class VectorIndexResponseError(VectorIndexError):
    """Elasticsearch 响应结构无法与请求动作确定性对应。"""
