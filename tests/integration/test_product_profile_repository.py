from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_MODEL,
)
from app.domain.ori_document import DocumentFormat
from app.domain.product import (
    ProductData,
    ProductEmbeddingStatus,
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
)
from app.domain.product_profile import (
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    ProductProfileFeatureData,
    ProductProfileRetrievalEvidence,
    ProductProfileStatus,
    ProductProfileVectorType,
    build_product_profile_sources,
)
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import ProductModel, ProductSemanticTextModel
from app.infrastructure.db.models.product_profile import (
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)
from app.infrastructure.db.repositories.product_profile_repository import (
    SqlAlchemyProductProfileRepository,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.shared.config import get_settings
from app.shared.exceptions import ProductProfilePersistenceConflictError


RUN_INTEGRATION_TESTS_VARIABLE = "RUN_INTEGRATION_TESTS"
TEST_WORKER_ID = "product-profile-integration-worker"
TEST_LEASE_SECONDS = 120
TEST_PRODUCT_SOURCE_HASH = "1" * 64
TEST_DOCUMENT_FILE_HASH = "2" * 64


def _integration_tests_enabled() -> bool:
    return os.getenv(RUN_INTEGRATION_TESTS_VARIABLE) == "1"


@pytest.mark.integration
@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_product_profile_repository_completes_extraction_and_vector_state_machine() -> None:
    asyncio.run(_exercise_product_profile_repository())


async def _exercise_product_profile_repository() -> None:
    """覆盖真实事务、租约、五项证据和六条向量元数据的完整状态转换。"""
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    document_id = uuid4()
    product_id: UUID | None = None
    timestamp = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    OriDocumentModel(
                        id=document_id,
                        file_name=f"product-profile-{document_id.hex}.pdf",
                        file_format=DocumentFormat.PDF.value,
                        file_hash=TEST_DOCUMENT_FILE_HASH,
                        version=1,
                        upload_date=timestamp,
                        page_count=1,
                        object_key=f"ori-documents/{document_id}.pdf",
                    )
                )

        async with session_factory() as session:
            product_repository = SqlAlchemyProductRepository(session)
            products = await product_repository.create_products_from_document(
                (
                    ProductData(
                        document_id=document_id,
                        name="多参数监护仪",
                        model="PROFILE-E2E-1",
                        source_object_key=(
                            f"product-scope/{document_id}/document_ir-v2.0.json"
                        ),
                        source_hash=TEST_PRODUCT_SOURCE_HASH,
                        status="NOT_DONE",
                    ),
                )
            )
            product = products[0]
            product_id = product.id
            await product_repository.replace_document_knowledge(
                document_id,
                (
                    ProductKnowledgeData(
                        product_id=product.id,
                        semantic_texts=(
                            ProductSemanticTextData(
                                sequence_no=1,
                                semantic_text="正文：支持连续心电、血氧与无创血压监测。",
                                source_refs=(
                                    ProductSourceReference(
                                        block_id="profile-e2e-block-1",
                                        source_pointer="/pages/0/blocks/1",
                                        physical_page_number=1,
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            )

        # 本用例从全文向量已经成功投影的边界开始，画像表由知识替换事务自动补建并保持 DIRTY。
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(ProductSemanticTextModel)
                    .where(ProductSemanticTextModel.product_id == product_id)
                    .values(
                        embedding_status=ProductEmbeddingStatus.DONE.value,
                        embedded_at=timestamp,
                    )
                )
                await session.execute(
                    update(ProductModel)
                    .where(ProductModel.id == product_id)
                    .values(embedding_status=ProductEmbeddingStatus.DONE.value)
                )

        lease_until = timestamp + timedelta(seconds=TEST_LEASE_SECONDS)
        async with session_factory() as session:
            repository = SqlAlchemyProductProfileRepository(
                session,
                now=lambda: timestamp,
            )
            extraction_item = await repository.claim_next(
                TEST_WORKER_ID,
                lease_until,
            )
            assert extraction_item is not None
            assert extraction_item.profile.status is ProductProfileStatus.DIRTY
            semantic = extraction_item.semantic_texts[0]
            features = tuple(
                ProductProfileFeatureData(
                    aspect=aspect,
                    content=f"{aspect.value}画像内容",
                    has_content=True,
                    evidence_document_ids=(semantic.es_document_id,),
                    retrieval_evidence=(
                        ProductProfileRetrievalEvidence(
                            document_id=semantic.es_document_id,
                            sequence_no=semantic.sequence_no,
                            source_hash=semantic.source_hash,
                            bm25_score=1.0,
                            vector_similarity=0.8,
                            rerank_score=0.9,
                        ),
                    ),
                )
                for aspect in ProductProfileAspect
            )
            invalid_document_id = f"product-semantic:{uuid4()}:1"
            invalid_features = tuple(
                feature.model_copy(
                    update={
                        "evidence_document_ids": (invalid_document_id,),
                        "retrieval_evidence": (
                            feature.retrieval_evidence[0].model_copy(
                                update={"document_id": invalid_document_id}
                            ),
                        ),
                    }
                )
                for feature in features
            )
            with pytest.raises(ProductProfilePersistenceConflictError):
                await repository.save_extracted_profile(
                    extraction_item.profile.id,
                    worker_id=TEST_WORKER_ID,
                    generation=extraction_item.profile.generation,
                    source_fingerprint=extraction_item.source_fingerprint,
                    features=invalid_features,
                    extractor_model="deepseek-profile-integration",
                    rerank_model="rerank-profile-integration",
                )
            vector_dirty = await repository.save_extracted_profile(
                extraction_item.profile.id,
                worker_id=TEST_WORKER_ID,
                generation=extraction_item.profile.generation,
                source_fingerprint=extraction_item.source_fingerprint,
                features=features,
                extractor_model="deepseek-profile-integration",
                rerank_model="rerank-profile-integration",
            )
            assert vector_dirty.status is ProductProfileStatus.VECTOR_DIRTY
            assert len(vector_dirty.features) == len(ProductProfileAspect)

        async with session_factory() as session:
            repository = SqlAlchemyProductProfileRepository(
                session,
                now=lambda: timestamp,
            )
            vector_item = await repository.claim_next(TEST_WORKER_ID, lease_until)
            assert vector_item is not None
            assert vector_item.profile.status is ProductProfileStatus.VECTOR_DIRTY
            sources = build_product_profile_sources(vector_item.profile.features)
            metadata = tuple(
                ProductProfileEmbeddingMetadata(
                    vector_type=vector_type,
                    source_text=sources[vector_type],
                    generation=vector_item.profile.generation,
                )
                for vector_type in ProductProfileVectorType
            )
            ready = await repository.save_embedding_metadata(
                vector_item.profile.id,
                metadata,
                worker_id=TEST_WORKER_ID,
                generation=vector_item.profile.generation,
                source_fingerprint=vector_item.source_fingerprint,
            )
            assert ready.status is ProductProfileStatus.READY
            assert ready.embedded_at is not None

        async with session_factory() as session:
            profile = await session.scalar(
                select(ProductProfileModel).where(
                    ProductProfileModel.product_id == product_id
                )
            )
            assert profile is not None
            assert profile.status == ProductProfileStatus.READY.value
            feature_count = await session.scalar(
                select(func.count(ProductProfileFeatureModel.id)).where(
                    ProductProfileFeatureModel.profile_id == profile.id
                )
            )
            embedding_count = await session.scalar(
                select(func.count(ProductProfileEmbeddingModel.id)).where(
                    ProductProfileEmbeddingModel.profile_id == profile.id
                )
            )
            assert feature_count == len(ProductProfileAspect)
            assert embedding_count == len(ProductProfileVectorType)
            assert not hasattr(ProductProfileEmbeddingModel, "embedding")
            assert all(
                item.embedding_model == CATEGORY_EMBEDDING_MODEL
                and item.embedding_dimension == CATEGORY_EMBEDDING_DIMENSION
                for item in vector_item.semantic_texts
            )
    finally:
        async with session_factory() as session:
            async with session.begin():
                if product_id is not None:
                    await session.execute(
                        delete(ProductModel).where(ProductModel.id == product_id)
                    )
                await session.execute(
                    delete(OriDocumentModel).where(OriDocumentModel.id == document_id)
                )
        await engine.dispose()
