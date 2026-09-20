from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.infrastructure.parsing.docx_to_pdf_converter import LibreOfficeDocxToPdfConverter


DOCX_BYTES = b"isolated-docx"
PDF_BYTES = b"%PDF-1.7\nconverted"


def test_converter_returns_pdf_and_uses_bounded_headless_process(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def fake_run(args, *, timeout, capture_output, check, cwd):
        observed.update(args=args, timeout=timeout, capture_output=capture_output, cwd=cwd)
        output_dir = Path(args[args.index("--outdir") + 1])
        (output_dir / "table.pdf").write_bytes(PDF_BYTES)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = LibreOfficeDocxToPdfConverter(
        executable="C:/tools/soffice.exe", timeout_seconds=17
    ).convert(DOCX_BYTES)

    assert result == PDF_BYTES
    assert observed["timeout"] == 17
    assert observed["capture_output"] is True
    assert "--headless" in observed["args"]
    assert "--convert-to" in observed["args"]


def test_converter_rejects_timeout_without_returning_partial_pdf(monkeypatch) -> None:
    def fake_run(args, *, timeout, capture_output, check, cwd):
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ValueError, match="timed out"):
        LibreOfficeDocxToPdfConverter(executable="soffice", timeout_seconds=3).convert(
            DOCX_BYTES
        )


def test_converter_rejects_missing_pdf_output(monkeypatch) -> None:
    def fake_run(args, *, timeout, capture_output, check, cwd):
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(ValueError, match="PDF output"):
        LibreOfficeDocxToPdfConverter(executable="soffice").convert(DOCX_BYTES)
