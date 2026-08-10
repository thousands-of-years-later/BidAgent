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


class InvalidProductScopeReviewError(Exception):
    """人工审核请求不符合当前分析状态。"""
