from __future__ import annotations

from app.domain.document_ir import DocumentBlockType
from app.infrastructure.parsing.mineru_document_ir_normalizer import (
    MinerUDocumentIRNormalizer,
)


def test_normalize_preserves_titles_index_and_raw_json_mapping() -> None:
    content_list = [
        {
            "type": "text",
            "text": "ECG-1000 产品说明书",
            "text_level": 1,
            "bbox": [10, 20, 900, 80],
            "page_idx": 0,
        },
        {
            "type": "text",
            "text": "适用型号 ECG-1000A、ECG-1000B。",
            "bbox": [10, 100, 900, 160],
            "page_idx": 0,
        },
        {
            "type": "page_number",
            "text": "1",
            "bbox": [450, 950, 550, 990],
            "page_idx": 0,
        },
        {
            "type": "text",
            "text": "技术参数",
            "text_level": 2,
            "bbox": [10, 20, 900, 80],
            "page_idx": 1,
        },
    ]
    middle_json = {
        "_backend": "pipeline",
        "_version_name": "3.4.4",
        "pdf_info": [
            {
                "page_idx": 0,
                "para_blocks": [
                    {
                        "type": "index",
                        "bbox": [20, 200, 900, 500],
                        "lines": [
                            {
                                "spans": [
                                    {
                                        "type": "text",
                                        "content": "ECG-1000A ........ 12",
                                    }
                                ]
                            }
                        ],
                    }
                ],
            },
            {"page_idx": 1, "para_blocks": []},
        ],
    }

    document = MinerUDocumentIRNormalizer().normalize(
        document_id="doc-1",
        content_list=content_list,
        middle_json=middle_json,
        parser_version="official-api-v4",
        parser_backend="pipeline",
    )

    assert document.schema_version == "2.0"
    assert document.page_count == 2
    assert document.parser_name == "MinerU"
    assert document.parser_version == "official-api-v4"
    assert document.parser_backend == "pipeline"
    assert document.pages[0].printed_page_label == "1"
    assert [block.type for block in document.pages[0].blocks] == [
        DocumentBlockType.TITLE,
        DocumentBlockType.TEXT,
        DocumentBlockType.PAGE_NUMBER,
        DocumentBlockType.INDEX,
    ]
    title = document.pages[0].blocks[0]
    index = document.pages[0].blocks[-1]
    assert title.id == "p0001-cl0000"
    assert title.level == 1
    assert title.source.source_pointer == "/0"
    assert index.text == "ECG-1000A ........ 12"
    assert index.source.source_pointer == "/pdf_info/0/para_blocks/0"


def test_normalize_keeps_image_only_table_with_bbox_for_visual_rendering() -> None:
    document = MinerUDocumentIRNormalizer().normalize(
        document_id="doc-1",
        content_list=[
            {"type": "table", "table_body": "", "bbox": [10, 20, 900, 800], "page_idx": 0}
        ],
        middle_json={"pdf_info": [{"page_idx": 0, "para_blocks": []}]},
        parser_version="official-api-v4",
        parser_backend="pipeline",
    )

    assert len(document.pages[0].blocks) == 1
    table = document.pages[0].blocks[0]
    assert table.type is DocumentBlockType.TABLE
    assert table.text == ""
    assert table.bbox == (10.0, 20.0, 900.0, 800.0)


def test_normalize_rejects_content_with_page_outside_middle_json() -> None:
    content_list = [{"type": "text", "text": "orphan", "page_idx": 1}]
    middle_json = {
        "_backend": "pipeline",
        "_version_name": "3.4.4",
        "pdf_info": [{"page_idx": 0, "para_blocks": []}],
    }

    try:
        MinerUDocumentIRNormalizer().normalize(
            document_id="doc-1",
            content_list=content_list,
            middle_json=middle_json,
            parser_version="official-api-v4",
            parser_backend="pipeline",
        )
    except ValueError as error:
        assert "page" in str(error).lower()
    else:
        raise AssertionError("out-of-range page must be rejected")


def test_normalize_finds_nested_index_block_and_preserves_nested_pointer() -> None:
    middle_json = {
        "_backend": "pipeline",
        "_version_name": "3.4.4",
        "pdf_info": [
            {
                "page_idx": 0,
                "para_blocks": [
                    {
                        "type": "list",
                        "blocks": [
                            {
                                "type": "index",
                                "lines": [
                                    {
                                        "spans": [
                                            {"type": "text", "content": "ECG-A ... 8"}
                                        ]
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }

    document = MinerUDocumentIRNormalizer().normalize(
        document_id="doc-1",
        content_list=[],
        middle_json=middle_json,
        parser_version="official-api-v4",
        parser_backend="pipeline",
    )

    index = document.pages[0].blocks[0]
    assert index.type is DocumentBlockType.INDEX
    assert index.text == "ECG-A ... 8"
    assert index.source.source_pointer == "/pdf_info/0/para_blocks/0/blocks/0"


def test_normalize_accepts_office_backend_pages_for_docx() -> None:
    document = MinerUDocumentIRNormalizer().normalize(
        document_id="docx-1",
        content_list=[
            {
                "type": "text",
                "text": "ECG 产品说明书",
                "text_level": 1,
                "page_idx": 0,
            }
        ],
        middle_json={
            "_backend": "office",
            "_version_name": "3.4.4",
            "pdf_info": [{"page_idx": 0, "para_blocks": []}],
        },
        parser_version="official-api-v4",
        parser_backend="office",
    )

    assert document.document_id == "docx-1"
    assert document.parser_backend == "office"
    assert document.page_count == 1
    assert document.pages[0].blocks[0].type is DocumentBlockType.TITLE


def test_normalize_preserves_pdf_table_caption_before_the_table() -> None:
    """PDF 的附表标题通常位于 table_caption，必须先于表格进入阅读顺序。"""
    document = MinerUDocumentIRNormalizer().normalize(
        document_id="pdf-1",
        content_list=[
            {
                "type": "table",
                "table_caption": ["附表一：全自动化学发光免疫分析仪"],
                "table_body": (
                    "<table><tr><th>参数性质</th><th>序号</th>"
                    "<th>具体技术参数</th></tr><tr><td></td><td>1</td>"
                    "<td>检测速度≥500测试/小时</td></tr></table>"
                ),
                "page_idx": 0,
            }
        ],
        middle_json={
            "_backend": "pipeline",
            "_version_name": "3.4.4",
            "pdf_info": [{"page_idx": 0, "para_blocks": []}],
        },
        parser_version="official-api-v4",
        parser_backend="pipeline",
    )

    caption, table = document.pages[0].blocks
    assert caption.type is DocumentBlockType.TEXT
    assert caption.text == "附表一：全自动化学发光免疫分析仪"
    assert caption.source.source_pointer == "/0/table_caption/0"
    assert table.type is DocumentBlockType.TABLE
    assert table.source.source_pointer == "/0"
