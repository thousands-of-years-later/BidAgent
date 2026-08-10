from __future__ import annotations

from app.business.product_parsing.product_specification_extractor import (
    ProductSpecificationExtractor,
)
from app.domain.document_ir import DocumentBlockSource, DocumentBlockType
from app.domain.product import ProductFactStatus
from app.domain.product_model_scope import (
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
)


MODELS = ("M1", "M2")


def _block(
    block_id: str,
    block_type: DocumentBlockType,
    text: str,
    applicable_models: tuple[str, ...] = MODELS,
) -> ScopedDocumentBlock:
    return ScopedDocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        applicable_models=applicable_models,
        source_blocks=(
            ScopedBlockSourceReference(
                block_id=block_id,
                source=DocumentBlockSource(
                    artifact="content_list.json",
                    source_pointer=f"/{block_id}",
                    mineru_page_idx=0,
                ),
            ),
        ),
    )


def test_two_column_table_routes_model_rows_and_copies_generic_rows() -> None:
    extraction = ProductSpecificationExtractor(MODELS).extract(
        _block(
            "table-1",
            DocumentBlockType.TABLE,
            "项目 | 数值\nM1 采样率 | 1000 Hz\nM2 采样率 | 500 Hz\n防护等级 | IPX1",
        ),
        physical_page_number=1,
    )

    assert extraction.text_by_model["M1"] == (
        "项目 | 数值\nM1 采样率 | 1000 Hz\n防护等级 | IPX1"
    )
    assert extraction.text_by_model["M2"] == (
        "项目 | 数值\nM2 采样率 | 500 Hz\n防护等级 | IPX1"
    )
    assert [item.spec_name for item in extraction.specifications_by_model["M1"]] == [
        "采样率",
        "防护等级",
    ]
    assert extraction.specifications_by_model["M1"][0].source_refs[0].table_row == 1


def test_model_columns_and_model_rows_never_leak_other_product_values() -> None:
    extractor = ProductSpecificationExtractor(MODELS)
    columns = extractor.extract(
        _block(
            "table-columns",
            DocumentBlockType.TABLE,
            "参数 | M1 | M2\n采样率 | 1000 | 500\n精度 | 高 | 中",
        ),
        physical_page_number=2,
    )
    rows = extractor.extract(
        _block(
            "table-rows",
            DocumentBlockType.TABLE,
            "型号 | 采样率 | 精度\nM1 | 1000 | 高\nM2 | 500 | 中",
        ),
        physical_page_number=2,
    )

    assert "M2" not in columns.text_by_model["M1"]
    assert "500" not in columns.text_by_model["M1"]
    assert [(item.spec_name, item.value_text) for item in columns.specifications_by_model["M1"]] == [
        ("采样率", "1000"),
        ("精度", "高"),
    ]
    assert "M2 | 500" not in rows.text_by_model["M1"]
    assert [(item.spec_name, item.value_text) for item in rows.specifications_by_model["M2"]] == [
        ("采样率", "500"),
        ("精度", "中"),
    ]


def test_html_model_column_table_is_normalized_and_routed() -> None:
    extraction = ProductSpecificationExtractor(MODELS).extract(
        _block(
            "html-table",
            DocumentBlockType.TABLE,
            (
                "<table><tr><th>参数</th><th>M1</th><th>M2</th></tr>"
                "<tr><td>采样率</td><td>1000</td><td>500</td></tr></table>"
            ),
        ),
        physical_page_number=4,
    )

    assert extraction.text_by_model["M1"] == "参数 | M1\n采样率 | 1000"
    assert extraction.text_by_model["M2"] == "参数 | M2\n采样率 | 500"
    assert extraction.specifications_by_model["M1"][0].source_refs[-1].table_column == 1


def test_inline_kv_is_line_anchored_and_conflicting_values_are_preserved() -> None:
    extractor = ProductSpecificationExtractor(MODELS)
    first = extractor.extract(
        _block(
            "text-1",
            DocumentBlockType.TEXT,
            "采样率：1000 Hz\n官网：https://example.com/a:b\n12:30\n自然语言包含 K:V 但不从行首开始。",
        ),
        physical_page_number=3,
    )
    second = extractor.extract(
        _block(
            "text-2",
            DocumentBlockType.TEXT,
            "采样率:500 Hz",
        ),
        physical_page_number=3,
    )
    resolved = extractor.resolve_conflicts(
        first.specifications_by_model["M1"]
        + second.specifications_by_model["M1"]
    )

    assert [(item.spec_name, item.value_text) for item in first.specifications_by_model["M1"]] == [
        ("采样率", "1000 Hz"),
        ("官网", "https://example.com/a:b"),
    ]
    assert [item.fact_status for item in resolved if item.spec_name == "采样率"] == [
        ProductFactStatus.CONFLICT,
        ProductFactStatus.CONFLICT,
    ]


def test_unsupported_table_keeps_semantic_text_without_inventing_kv() -> None:
    extraction = ProductSpecificationExtractor(MODELS).extract(
        _block(
            "table-unsupported",
            DocumentBlockType.TABLE,
            "不是可解析的表格内容",
            applicable_models=("M1",),
        ),
        physical_page_number=None,
    )

    assert extraction.text_by_model == {"M1": "不是可解析的表格内容"}
    assert extraction.specifications_by_model["M1"] == ()
    assert "M2" not in extraction.text_by_model
