from __future__ import annotations

import hashlib
import zipfile
from dataclasses import dataclass
from pathlib import PurePath

from starlette.datastructures import UploadFile

from app.domain.ori_document import DocumentFormat
from app.shared.constants import (
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    DOCX_REQUIRED_ARCHIVE_MEMBERS,
    MAX_FILE_NAME_LENGTH,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
    PDF_SIGNATURE,
)
from app.shared.exceptions import FileTooLargeError, InvalidDocumentError


@dataclass(frozen=True, slots=True)
class ValidatedDocumentUpload:
    """通过接入边界校验且已完成流式摘要计算的上传快照。"""

    file_name: str
    file_format: DocumentFormat
    file_hash: str
    content_length: int


class DocumentUploadValidator:
    """集中执行产品文档与投标输入文档共用的安全校验。"""

    def __init__(self, max_upload_size_bytes: int, upload_chunk_size_bytes: int) -> None:
        self._max_upload_size_bytes = max_upload_size_bytes
        self._upload_chunk_size_bytes = upload_chunk_size_bytes

    async def inspect(self, upload_file: UploadFile) -> ValidatedDocumentUpload:
        """校验元数据和文件内容，完成后把流复位以供对象存储读取。"""
        file_name, file_format = self._validate_upload_metadata(upload_file)
        file_hash, content_length = await self._hash_and_validate_document(
            upload_file,
            file_format,
        )
        return ValidatedDocumentUpload(
            file_name=file_name,
            file_format=file_format,
            file_hash=file_hash,
            content_length=content_length,
        )

    @classmethod
    def _validate_upload_metadata(
        cls,
        upload_file: UploadFile,
    ) -> tuple[str, DocumentFormat]:
        if upload_file.filename is None:
            raise InvalidDocumentError("Missing document file name")

        # 浏览器可能提交本地路径；这里只保留基名，阻止路径穿越进入元数据。
        file_name = PurePath(upload_file.filename.replace("\\", "/")).name
        if not file_name or len(file_name) > MAX_FILE_NAME_LENGTH:
            raise InvalidDocumentError("Invalid document file name")

        file_format = cls._file_format_for_name(file_name)
        expected_media_type = cls._media_type_for_format(file_format)
        if upload_file.content_type != expected_media_type:
            raise InvalidDocumentError("Invalid document media type")
        return file_name, file_format

    async def _hash_and_validate_document(
        self,
        upload_file: UploadFile,
        file_format: DocumentFormat,
    ) -> tuple[str, int]:
        digest = hashlib.sha256()
        content_length = 0
        signature = bytearray()

        await upload_file.seek(0)
        while chunk := await upload_file.read(self._upload_chunk_size_bytes):
            content_length += len(chunk)
            if content_length > self._max_upload_size_bytes:
                raise FileTooLargeError("Document exceeds the configured size limit")
            digest.update(chunk)
            if len(signature) < len(PDF_SIGNATURE):
                signature.extend(chunk[: len(PDF_SIGNATURE) - len(signature)])

        if content_length == 0:
            raise InvalidDocumentError("Document is empty")
        if file_format is DocumentFormat.PDF and bytes(signature) != PDF_SIGNATURE:
            raise InvalidDocumentError("PDF signature is invalid")
        if file_format is DocumentFormat.DOCX:
            self._validate_docx_container(upload_file)

        # 哈希与容器校验会移动游标；对象存储必须从文件开头重新流式读取。
        await upload_file.seek(0)
        return digest.hexdigest(), content_length

    @staticmethod
    def _file_format_for_name(file_name: str) -> DocumentFormat:
        suffix = PurePath(file_name).suffix.lower()
        if suffix == PDF_FILE_EXTENSION:
            return DocumentFormat.PDF
        if suffix == DOCX_FILE_EXTENSION:
            return DocumentFormat.DOCX
        raise InvalidDocumentError("Only PDF and DOCX files are accepted")

    @staticmethod
    def _media_type_for_format(file_format: DocumentFormat) -> str:
        if file_format is DocumentFormat.PDF:
            return PDF_MEDIA_TYPE
        if file_format is DocumentFormat.DOCX:
            return DOCX_MEDIA_TYPE
        raise InvalidDocumentError("Unsupported document format")

    @staticmethod
    def _validate_docx_container(upload_file: UploadFile) -> None:
        """只读取 ZIP 目录并核对 OOXML 必需成员，不解压不可信内容。"""
        try:
            with zipfile.ZipFile(upload_file.file) as archive:
                archive_members = frozenset(archive.namelist())
        except (OSError, zipfile.BadZipFile) as error:
            raise InvalidDocumentError("DOCX container is invalid") from error

        if not DOCX_REQUIRED_ARCHIVE_MEMBERS.issubset(archive_members):
            raise InvalidDocumentError("DOCX required parts are missing")
