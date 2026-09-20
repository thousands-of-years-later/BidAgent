from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from app.application.ports.bid_table_vision import DocxTableConversionError
from app.shared.constants import (
    DEFAULT_DOCX_TABLE_CONVERSION_TIMEOUT_SECONDS,
    DEFAULT_DOCX_TABLE_PDF_MAX_BYTES,
)


ISOLATED_DOCX_FILE_NAME = "table.docx"
CONVERTED_PDF_FILE_NAME = "table.pdf"
LIBREOFFICE_PDF_EXPORT_FILTER = "pdf:writer_pdf_Export"
PDF_SIGNATURE = b"%PDF-"


class LibreOfficeDocxToPdfConverter:
    """以独立用户配置和有限执行时间将隔离 DOCX 表格转换为 PDF。"""

    def __init__(
        self,
        *,
        executable: str,
        timeout_seconds: float = DEFAULT_DOCX_TABLE_CONVERSION_TIMEOUT_SECONDS,
        max_pdf_bytes: int = DEFAULT_DOCX_TABLE_PDF_MAX_BYTES,
    ) -> None:
        if not executable.strip() or timeout_seconds <= 0 or max_pdf_bytes <= 0:
            raise ValueError("DOCX conversion settings must be positive and non-blank")
        self._executable = executable
        self._timeout_seconds = timeout_seconds
        self._max_pdf_bytes = max_pdf_bytes

    def convert(self, isolated_docx: bytes) -> bytes:
        if not isolated_docx:
            raise ValueError("isolated DOCX must not be empty")
        with tempfile.TemporaryDirectory(prefix="bid-table-") as temporary_path:
            temporary_dir = Path(temporary_path)
            input_path = temporary_dir / ISOLATED_DOCX_FILE_NAME
            output_path = temporary_dir / CONVERTED_PDF_FILE_NAME
            profile_path = temporary_dir / "profile"
            profile_path.mkdir()
            input_path.write_bytes(isolated_docx)
            command = [
                self._executable,
                f"-env:UserInstallation={profile_path.as_uri()}",
                "--headless",
                "--convert-to",
                LIBREOFFICE_PDF_EXPORT_FILTER,
                "--outdir",
                str(temporary_dir),
                str(input_path),
            ]
            try:
                result = subprocess.run(
                    command,
                    timeout=self._timeout_seconds,
                    capture_output=True,
                    check=False,
                    cwd=temporary_dir,
                )
            except subprocess.TimeoutExpired as error:
                raise DocxTableConversionError("DOCX table conversion timed out") from error
            except OSError as error:
                raise DocxTableConversionError("DOCX table converter could not start") from error
            if result.returncode != 0 or not output_path.is_file():
                # LibreOffice 标准输出可能包含原始文档路径或内容，不写入异常及日志。
                raise DocxTableConversionError("DOCX table conversion produced no PDF output")
            if output_path.stat().st_size > self._max_pdf_bytes:
                raise DocxTableConversionError("converted table PDF exceeds configured size limit")
            content = output_path.read_bytes()
            if not content.startswith(PDF_SIGNATURE):
                raise DocxTableConversionError("converted table PDF has an invalid signature")
            return content
