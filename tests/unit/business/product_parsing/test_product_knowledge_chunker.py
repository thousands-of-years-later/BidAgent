from __future__ import annotations

from uuid import UUID, uuid4

from app.business.product_parsing.product_knowledge_chunker import (
    ProductKnowledgeChunker,
)
from app.domain.document_ir import (
    DocumentBlockSource,
    DocumentBlockType,
    DocumentPaginationKind,
)
from app.domain.product_model_scope import (
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
    ScopedDocumentIR,
    ScopedDocumentPage,
)


MODELS = ("M1", "M2")


class CharacterTokenCounter:
    def count(self, text: str) -> int:
        return len(text)


def _block(
    block_id: str,
    block_type: DocumentBlockType,
    text: str,
    *,
    models: tuple[str, ...] = MODELS,
    level: int | None = None,
) -> ScopedDocumentBlock:
    return ScopedDocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        level=level,
        applicable_models=models,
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


def _document(*blocks: ScopedDocumentBlock) -> ScopedDocumentIR:
    return ScopedDocumentIR(
        source_document_ir_schema_version="2.0",
        document_id=str(uuid4()),
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pagination_kind=DocumentPaginationKind.PHYSICAL,
        models=MODELS,
        pages=(
            ScopedDocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=blocks,
            ),
        ),
    )


def _knowledge_by_id(result: tuple, mapping: dict[str, UUID]) -> dict[str, object]:
    reverse = {product_id: model for model, product_id in mapping.items()}
    return {reverse[item.product_id]: item for item in result}


def test_chunker_preserves_arbitrary_title_boundaries_paths_and_model_order() -> None:
    document = _document(
        _block("title-1", DocumentBlockType.TITLE, "产品概述", level=1),
        _block("general", DocumentBlockType.TEXT, "通用说明"),
        _block("title-2", DocumentBlockType.TITLE, "技术参数", level=2),
        _block("m1", DocumentBlockType.TEXT, "M1 专属说明", models=("M1",)),
        _block("title-3", DocumentBlockType.TITLE, "安全", level=1),
        _block("safe", DocumentBlockType.TEXT, "安全说明"),
    )
    product_ids = {model: uuid4() for model in MODELS}
    chunks = ProductKnowledgeChunker(
        CharacterTokenCounter(),
        min_tokens=0,
        max_tokens=10_000,
    ).build(document, product_ids)
    by_model = _knowledge_by_id(chunks, product_ids)

    assert [item.sequence_no for item in by_model["M1"].semantic_texts] == [1, 2, 3]
    assert by_model["M1"].semantic_texts[1].semantic_text == (
        "标题路径：产品概述 > 技术参数\n正文：\nM1 专属说明"
    )
    assert [item.semantic_text for item in by_model["M2"].semantic_texts] == [
        "标题路径：产品概述\n正文：\n通用说明",
        "标题路径：安全\n正文：\n安全说明",
    ]


def test_chunker_merges_short_units_and_repeats_labels() -> None:
    document = _document(
        _block("title-a", DocumentBlockType.TITLE, "甲", level=1),
        _block("body-a", DocumentBlockType.TEXT, "短文甲"),
        _block("title-b", DocumentBlockType.TITLE, "乙", level=1),
        _block("body-b", DocumentBlockType.TEXT, "短文乙"),
    )
    product_ids = {model: uuid4() for model in MODELS}
    result = ProductKnowledgeChunker(
        CharacterTokenCounter(),
        min_tokens=100,
        max_tokens=600,
    ).build(document, product_ids)

    semantic = result[0].semantic_texts
    assert len(semantic) == 1
    assert semantic[0].semantic_text == (
        "标题路径：甲\n正文：\n短文甲\n\n标题路径：乙\n正文：\n短文乙"
    )


def test_chunker_recursively_splits_at_sentence_boundary_and_keeps_long_sentence() -> None:
    splittable_body = "第一句内容较长。第二句内容也较长。第三句内容继续增长。第四句完成。"
    document = _document(
        _block("title", DocumentBlockType.TITLE, "长内容", level=1),
        _block("body", DocumentBlockType.TEXT, splittable_body),
    )
    product_ids = {model: uuid4() for model in MODELS}
    result = ProductKnowledgeChunker(
        CharacterTokenCounter(),
        min_tokens=10,
        max_tokens=45,
    ).build(document, product_ids)

    parts = [item.semantic_text for item in result[0].semantic_texts]
    assert len(parts) > 1
    assert all(text.startswith("标题路径：长内容\n正文：\n") for text in parts)
    reconstructed = "".join(text.split("正文：\n", 1)[1] for text in parts)
    assert reconstructed == splittable_body
    assert all(len(text) <= 45 for text in parts)

    indivisible = _document(
        _block("title-one", DocumentBlockType.TITLE, "长句", level=1),
        _block("body-one", DocumentBlockType.TEXT, "没有任何句界" * 20),
    )
    oversized = ProductKnowledgeChunker(
        CharacterTokenCounter(),
        min_tokens=10,
        max_tokens=45,
    ).build(indivisible, product_ids)
    assert len(oversized[0].semantic_texts) == 1
    assert len(oversized[0].semantic_texts[0].semantic_text) > 45
