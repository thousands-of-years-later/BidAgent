from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.product_category_classification_output_schemas import ProductCategoryDisambiguationOutput
from app.application.classify_product_category import ClassifyProductCategoryHandler
from app.domain.ori_document import DocumentFormat
from app.domain.product import (
    ProductData,
    ProductEmbeddingStatus,
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
)
from app.domain.product_category_classification import (
    CategoryAspectSimilarity,
    ProductCategoryClassificationStatus,
    ProductCategoryDecision,
)
from app.domain.product_profile import (
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    ProductProfileFeatureData,
    ProductProfileRetrievalEvidence,
    ProductProfileVectorType,
    build_product_profile_sources,
)
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import ProductModel, ProductSemanticTextModel
from app.infrastructure.db.models.product_category_classification import (
    ProductCategoryClassificationAnalysisModel,
    ProductCategoryClassificationRunModel,
)
from app.infrastructure.db.repositories.product_category_classification_repository import (
    SqlAlchemyProductCategoryClassificationRepository,
)
from app.infrastructure.db.repositories.product_profile_repository import SqlAlchemyProductProfileRepository
from app.infrastructure.db.repositories.product_repository import SqlAlchemyProductRepository
from app.shared.config import get_settings


RUN_INTEGRATION_TESTS_VARIABLE = "RUN_INTEGRATION_TESTS"
WORKER_ID = "product-category-e2e-worker"


class FakeCategoryRetriever:
    async def load_product_profile_vectors(self, **kwargs):
        return {aspect: (0.1,) for aspect in ProductProfileAspect}

    async def retrieve_category_similarities(self, *, expected_vectors, **kwargs):
        category_ids = tuple(sorted({item.category_id for item in expected_vectors}, key=lambda value: value.int))
        names = {item.category_id: item.category_name for item in expected_vectors}
        return tuple(
            CategoryAspectSimilarity(
                category_id=category_id,
                category_name=names[category_id],
                aspect=aspect,
                cosine_similarity=(
                    Decimal("0.85") if index == 0 else Decimal("0.70") if index == 1 else Decimal("0.10")
                ),
            )
            for index, category_id in enumerate(category_ids)
            for aspect in ProductProfileAspect
        )


class UnusedSemanticRetriever:
    async def hybrid_retrieve(self, **kwargs):
        raise AssertionError("large score gap must not enter RAG")


class UnusedEmbedding:
    async def embed_texts(self, texts):
        raise AssertionError("large score gap must not request a RAG embedding")


class UnusedReranker:
    model_name = "unused"

    async def rerank(self, **kwargs):
        raise AssertionError("large score gap must not rerank")


class UnusedDisambiguator:
    model_name = "unused"

    async def disambiguate(self, **kwargs):
        return ProductCategoryDisambiguationOutput(decision="UNKNOWN", evidence_document_ids=[])


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv(RUN_INTEGRATION_TESTS_VARIABLE) != "1",
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_ready_product_is_claimed_scored_audited_and_assigned_atomically() -> None:
    asyncio.run(_exercise_direct_classification())


async def _exercise_direct_classification() -> None:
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
                        file_name=f"product-category-e2e-{document_id.hex}.pdf",
                        file_format=DocumentFormat.PDF.value,
                        file_hash="9" * 64,
                        version=1,
                        upload_date=timestamp,
                        page_count=1,
                        object_key=f"ori-documents/{document_id}.pdf",
                    )
                )
        async with session_factory() as session:
            products = await SqlAlchemyProductRepository(session).create_products_from_document(
                (
                    ProductData(
                        document_id=document_id,
                        name="七类直判集成测试产品",
                        model="CATEGORY-E2E-1",
                        source_object_key=f"product-scope/{document_id}/document.json",
                        source_hash="a" * 64,
                    ),
                )
            )
            product_id = products[0].id
            await SqlAlchemyProductRepository(session).replace_document_knowledge(
                document_id,
                (
                    ProductKnowledgeData(
                        product_id=product_id,
                        semantic_texts=(
                            ProductSemanticTextData(
                                sequence_no=1,
                                semantic_text="正文：持续采集并分析心电信号。",
                                source_refs=(ProductSourceReference(block_id="b1", source_pointer="/1"),),
                            ),
                        ),
                    ),
                ),
            )
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(ProductSemanticTextModel)
                    .where(ProductSemanticTextModel.product_id == product_id)
                    .values(embedding_status=ProductEmbeddingStatus.DONE.value, embedded_at=timestamp)
                )
                await session.execute(
                    update(ProductModel)
                    .where(ProductModel.id == product_id)
                    .values(embedding_status=ProductEmbeddingStatus.DONE.value)
                )
        lease_until = timestamp + timedelta(seconds=300)
        async with session_factory() as session:
            profile_repository = SqlAlchemyProductProfileRepository(session, now=lambda: timestamp)
            item = await profile_repository.claim_next("profile-for-category-e2e", lease_until)
            assert item is not None
            semantic = item.semantic_texts[0]
            features = tuple(
                ProductProfileFeatureData(
                    aspect=aspect,
                    content=f"{aspect.value}确定画像",
                    has_content=True,
                    evidence_document_ids=(semantic.es_document_id,),
                    retrieval_evidence=(
                        ProductProfileRetrievalEvidence(
                            document_id=semantic.es_document_id,
                            sequence_no=1,
                            source_hash=semantic.source_hash,
                            bm25_score=1.0,
                            vector_similarity=0.8,
                            rerank_score=0.9,
                        ),
                    ),
                )
                for aspect in ProductProfileAspect
            )
            await profile_repository.save_extracted_profile(
                item.profile.id,
                worker_id="profile-for-category-e2e",
                generation=item.profile.generation,
                source_fingerprint=item.source_fingerprint,
                features=features,
                extractor_model="test-extractor",
                rerank_model="test-reranker",
            )
        async with session_factory() as session:
            profile_repository = SqlAlchemyProductProfileRepository(session, now=lambda: timestamp)
            item = await profile_repository.claim_next("profile-for-category-e2e", lease_until)
            assert item is not None
            sources = build_product_profile_sources(item.profile.features)
            await profile_repository.save_embedding_metadata(
                item.profile.id,
                tuple(
                    ProductProfileEmbeddingMetadata(
                        vector_type=vector_type,
                        source_text=sources[vector_type],
                        generation=item.profile.generation,
                    )
                    for vector_type in ProductProfileVectorType
                ),
                worker_id="profile-for-category-e2e",
                generation=item.profile.generation,
                source_fingerprint=item.source_fingerprint,
            )
        async with session_factory() as session:
            repository = SqlAlchemyProductCategoryClassificationRepository(session, now=lambda: timestamp)
            work_item = await repository.claim_next(WORKER_ID, lease_until)
        assert work_item is not None
        expected_top_id = min({item.category_id for item in work_item.category_vectors}, key=lambda value: value.int)
        async with session_factory() as session:
            repository = SqlAlchemyProductCategoryClassificationRepository(session, now=lambda: timestamp)
            result = await ClassifyProductCategoryHandler(
                repository=repository,
                category_retriever=FakeCategoryRetriever(),
                semantic_retriever=UnusedSemanticRetriever(),
                embedding_client=UnusedEmbedding(),
                reranker=UnusedReranker(),
                disambiguator=UnusedDisambiguator(),
            ).handle(work_item, worker_id=WORKER_ID)
        assert result.status is ProductCategoryClassificationStatus.COMPLETED
        assert result.final_decision is ProductCategoryDecision.CATEGORY
        assert result.final_category_id == expected_top_id
        async with session_factory() as session:
            product = await session.get(ProductModel, product_id)
            analysis = await session.scalar(
                select(ProductCategoryClassificationAnalysisModel).where(
                    ProductCategoryClassificationAnalysisModel.product_id == product_id
                )
            )
            run = await session.scalar(
                select(ProductCategoryClassificationRunModel).where(
                    ProductCategoryClassificationRunModel.analysis_id == analysis.id
                )
            )
            assert product.category_id == expected_top_id
            assert analysis.run_count == 1
            assert run.top1_category_id == expected_top_id
    finally:
        async with session_factory() as session:
            async with session.begin():
                if product_id is not None:
                    await session.execute(delete(ProductModel).where(ProductModel.id == product_id))
                await session.execute(delete(OriDocumentModel).where(OriDocumentModel.id == document_id))
        await engine.dispose()
