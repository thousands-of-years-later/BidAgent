from __future__ import annotations

from app.domain.document_ir import DocumentBlockSource


def test_block_source_accepts_legacy_json_pointer_artifacts() -> None:
    """已存储的 DocumentIR v1 仍可作为 v2 的输入读取。"""
    source = DocumentBlockSource.model_validate(
        {
            "artifact": "content_list.json",
            "json_pointer": "/0",
            "mineru_page_idx": 0,
        }
    )

    assert source.source_pointer == "/0"
    assert source.json_pointer == "/0"
