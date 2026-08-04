from __future__ import annotations


class DocumentUploadError(Exception):
    """面向调用方的产品文档上传失败基类。"""


class InvalidPdfError(DocumentUploadError):
    """上传内容不是有效 PDF 时抛出。"""


class FileTooLargeError(DocumentUploadError):
    """上传文件超过配置的大小限制时抛出。"""


class ObjectStorageUnavailableError(DocumentUploadError):
    """MinIO 无法完成存储操作时抛出。"""


class PersistenceError(DocumentUploadError):
    """元数据无法持久化时抛出。"""
