from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
import json
import os
from uuid import UUID, uuid4

import anyio
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.application.chunk_product_document import ChunkProductDocumentHandler
from app.business.product_parsing.product_knowledge_chunker import (
    ProductKnowledgeChunker,
)
from app.domain.category_profile import CategoryEmbeddingStatus, CategoryStatus
from app.domain.document_ir import (
    DocumentBlockSource,
    DocumentBlockType,
    DocumentPaginationKind,
)
from app.domain.ori_document import DocumentFormat
from app.domain.product import ProductData, ProductStatus
from app.domain.product_model_scope import (
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
    ScopedDocumentIR,
    ScopedDocumentPage,
)
from app.infrastructure.db.models.category_profile import ProductCategoryModel
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import (
    ProductModel,
    ProductSemanticTextModel,
    ProductSpecificationModel,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MinioProductModelScopeArtifactStore,
)
from app.infrastructure.tokenization.qwen3_token_counter import Qwen3TokenCounter
from app.shared.config import get_settings
from app.shared.constants import PRODUCT_CHUNK_TOKENIZER_SHA256


SHA256_ZERO = "0" * 64


def _integration_tests_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS") == "1"


def _source(block_id: str, index: int) -> tuple[ScopedBlockSourceReference, ...]:
    return (
        ScopedBlockSourceReference(
            block_id=block_id,
            source=DocumentBlockSource(
                artifact="content_list.json",
                source_pointer=f"/{index}",
                mineru_page_idx=0,
            ),
        ),
    )


def _scoped_document(document_id: UUID) -> ScopedDocumentIR:
    return ScopedDocumentIR(
        source_document_ir_schema_version="2.0",
        document_id=str(document_id),
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pagination_kind=DocumentPaginationKind.PHYSICAL,
        models=("M1", "M2"),
        pages=(
            ScopedDocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    ScopedDocumentBlock(
                        id="title-overview",
                        type=DocumentBlockType.TITLE,
                        text="产品概述",
                        level=1,
                        applicable_models=("M1", "M2"),
                        source_blocks=_source("title-overview", 0),
                    ),
                    ScopedDocumentBlock(
                        id="general-body",
                        type=DocumentBlockType.TEXT,
                        text="通用安全说明。",
                        applicable_models=("M1", "M2"),
                        source_blocks=_source("general-body", 1),
                    ),
                    ScopedDocumentBlock(
                        id="title-parameters",
                        type=DocumentBlockType.TITLE,
                        text="技术参数",
                        level=2,
                        applicable_models=("M1", "M2"),
                        source_blocks=_source("title-parameters", 2),
                    ),
                    ScopedDocumentBlock(
                        id="parameter-table",
                        type=DocumentBlockType.TABLE,
                        text=(
                            "项目 | 数值\n"
                            "M1 采样率 | 1000 Hz\n"
                            "M2 采样率 | 500 Hz\n"
                            "防护等级 | IPX1"
                        ),
                        applicable_models=("M1", "M2"),
                        source_blocks=_source("parameter-table", 3),
                    ),
                ),
            ),
        ),
    )


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated PostgreSQL and MinIO.",
)
def test_scoped_minio_json_is_chunked_into_isolated_product_knowledge() -> None:
    asyncio.run(_exercise_end_to_end_chunking())


async def _exercise_end_to_end_chunking() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    storage = build_minio_object_storage(settings)
    document_id = uuid4()
    root_id = uuid4()
    category_id = uuid4()
    product_ids: list[UUID] = []
    object_key = f"integration/product-chunking/{document_id}.json"
    object_uploaded = False
    timestamp = datetime.now(UTC)
    try:
        scoped = _scoped_document(document_id)
        payload = scoped.model_dump(mode="json")
        raw = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        source_hash = hashlib.sha256(raw).hexdigest()
        await storage.put_json(object_key, payload)
        object_uploaded = True

        async with session_factory() as session:
            async with session.begin():
                session.add_all(
                    [
                        ProductCategoryModel(
                            id=root_id,
                            name=f"一级类别-分块-{root_id.hex}",
                            parent_id=None,
                            category_level=1,
                            definition="一级类别定义",
                            keywords=[],
                            search_boost_terms=[],
                            examples={},
                            status=CategoryStatus.ACTIVE.value,
                            embedding_status=CategoryEmbeddingStatus.DIRTY.value,
                            created_at=timestamp,
                            updated_at=timestamp,
                        ),
                        ProductCategoryModel(
                            id=category_id,
                            name=f"二级类别-分块-{category_id.hex}",
                            parent_id=root_id,
                            category_level=2,
                            definition="二级类别定义",
                            keywords=[],
                            search_boost_terms=[],
                            examples={},
                            status=CategoryStatus.ACTIVE.value,
                            embedding_status=CategoryEmbeddingStatus.DIRTY.value,
                            created_at=timestamp,
                            updated_at=timestamp,
                        ),
                        OriDocumentModel(
                            id=document_id,
                            file_name=f"chunking-{document_id.hex}.pdf",
                            file_format=DocumentFormat.PDF.value,
                            file_hash=SHA256_ZERO,
                            version=1,
                            upload_date=timestamp,
                            page_count=1,
                            object_key=f"ori-documents/{document_id}.pdf",
                        ),
                    ]
                )

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            products = await repository.create_products_from_document(
                tuple(
                    ProductData(
                        category_id=category_id,
                        document_id=document_id,
                        name="心电图机",
                        model=model,
                        source_object_key=object_key,
                        source_hash=source_hash,
                        status=ProductStatus.ACTIVE,
                    )
                    for model in ("M1", "M2")
                )
            )
            product_ids.extend(product.id for product in products)

        artifact_store = MinioProductModelScopeArtifactStore(storage=storage)
        chunker = ProductKnowledgeChunker(
            Qwen3TokenCounter(
                tokenizer_path=settings.product_chunk_tokenizer_path,
                expected_sha256=PRODUCT_CHUNK_TOKENIZER_SHA256,
            )
        )
        async with session_factory() as session:
            result = await ChunkProductDocumentHandler(
                SqlAlchemyProductRepository(session),
                artifact_store,
                chunker,
            ).execute(document_id)
        assert result.product_count == 2

        knowledge_by_model: dict[str, tuple[str, list[tuple[str, str | None]]]] = {}
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            for product in products:
                semantics = await repository.get_semantic_texts(product.id)
                specifications = await repository.get_specifications(product.id)
                knowledge_by_model[product.model or ""] = (
                    "\n".join(item.semantic_text for item in semantics),
                    [(item.spec_name, item.value_text) for item in specifications],
                )

        m1_text, m1_specs = knowledge_by_model["M1"]
        m2_text, m2_specs = knowledge_by_model["M2"]
        assert "M1 采样率 | 1000 Hz" in m1_text
        assert "M2 采样率 | 500 Hz" not in m1_text
        assert "M2 采样率 | 500 Hz" in m2_text
        assert "M1 采样率 | 1000 Hz" not in m2_text
        assert "防护等级 | IPX1" in m1_text and "防护等级 | IPX1" in m2_text
        assert set(m1_specs) == {("采样率", "1000 Hz"), ("防护等级", "IPX1")}
        assert set(m2_specs) == {("采样率", "500 Hz"), ("防护等级", "IPX1")}

        # 同一不可变 MinIO 对象重复执行必须复用产品内序号集合并保持结果稳定。
        async with session_factory() as session:
            repeated = await ChunkProductDocumentHandler(
                SqlAlchemyProductRepository(session),
                artifact_store,
                chunker,
            ).execute(document_id)
        assert repeated == result
    finally:
        async with session_factory() as session:
            async with session.begin():
                if product_ids:
                    await session.execute(
                        delete(ProductSemanticTextModel).where(
                            ProductSemanticTextModel.product_id.in_(product_ids)
                        )
                    )
                    await session.execute(
                        delete(ProductSpecificationModel).where(
                            ProductSpecificationModel.product_id.in_(product_ids)
                        )
                    )
                    await session.execute(
                        delete(ProductModel).where(ProductModel.id.in_(product_ids))
                    )
                await session.execute(
                    delete(OriDocumentModel).where(OriDocumentModel.id == document_id)
                )
                await session.execute(
                    delete(ProductCategoryModel).where(
                        ProductCategoryModel.id.in_((category_id, root_id))
                    )
                )
        await engine.dispose()
        if object_uploaded:
            await anyio.to_thread.run_sync(
                storage._client.remove_object,  # type: ignore[attr-defined]
                settings.minio_bucket_name,
                object_key,
            )
