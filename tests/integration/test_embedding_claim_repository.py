from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.domain.category_profile import (
    CategoryEmbeddingStatus,
    CategoryFeature,
    CategoryFeatureType,
    CategoryProfileData,
    CategoryStatus,
)
from app.domain.ori_document import DocumentFormat
from app.domain.product import (
    ProductData,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductStatus,
)
from app.infrastructure.db.models.category_profile import ProductCategoryModel
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import ProductModel
from app.infrastructure.db.repositories.category_profile_repository import (
    SqlAlchemyCategoryProfileRepository,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.shared.config import get_settings
from app.shared.exceptions import ProductPersistenceConflictError


# 使用早于任何开发数据的确定性时间，确保共享集成库中本测试记录先被领取。
NOW = datetime(2000, 1, 1, tzinfo=UTC)
MALFORMED_CATEGORY_TIME = datetime(1999, 12, 31, tzinfo=UTC)
SHA256_ZERO = "0" * 64


def _enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS") == "1"


def _active_features() -> tuple[CategoryFeature, ...]:
    return (
        CategoryFeature(feature_type=CategoryFeatureType.PURPOSE, feature_text="监测"),
        CategoryFeature(feature_type=CategoryFeatureType.SCENARIO, feature_text="ICU"),
        CategoryFeature(feature_type=CategoryFeatureType.FUNCTION, feature_text="采集"),
        CategoryFeature(feature_type=CategoryFeatureType.TECHNOLOGY, feature_text="ECG"),
    )


@pytest.mark.skipif(not _enabled(), reason="requires migrated local PostgreSQL")
def test_category_embedding_claim_is_exclusive_and_releasable() -> None:
    asyncio.run(_exercise_category_claim())


@pytest.mark.skipif(not _enabled(), reason="requires migrated local PostgreSQL")
def test_malformed_active_category_is_failed_without_blocking_next_claim() -> None:
    asyncio.run(_exercise_malformed_category_claim())


async def _exercise_malformed_category_claim() -> None:
    engine = create_async_engine(get_settings().database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    malformed_id = uuid4()
    valid_id = None
    try:
        async with sessions() as session:
            async with session.begin():
                # 模拟迁移前绕过领域层写入的历史 ACTIVE 类别：主体存在，但没有任何必需语义特征。
                session.add(
                    ProductCategoryModel(
                        id=malformed_id,
                        name=f"不完整历史类别-{malformed_id}",
                        parent_id=None,
                        category_level=1,
                        definition="缺少语义特征",
                        keywords=[],
                        search_boost_terms=[],
                        examples={},
                        status=CategoryStatus.ACTIVE.value,
                        embedding_status=CategoryEmbeddingStatus.DIRTY.value,
                        created_at=MALFORMED_CATEGORY_TIME,
                        updated_at=MALFORMED_CATEGORY_TIME,
                    )
                )
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            valid = await repository.create(
                CategoryProfileData(
                    name=f"坏记录之后的有效类别-{uuid4()}",
                    category_level=1,
                    definition="用于验证队列继续扫描",
                    status=CategoryStatus.ACTIVE,
                    features=_active_features(),
                )
            )
            valid_id = valid.id
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            claimed = await repository.claim_next_embedding(
                "worker-after-malformed",
                NOW + timedelta(seconds=60),
            )
            assert claimed is not None
            assert claimed.category.id == valid_id
        async with sessions() as session:
            malformed = await session.get(ProductCategoryModel, malformed_id)
            assert malformed is not None
            assert malformed.embedding_status == CategoryEmbeddingStatus.FAILED.value
            assert malformed.embedding_lease_owner is None
            assert malformed.embedding_lease_until is None
    finally:
        target_ids = tuple(
            category_id
            for category_id in (malformed_id, valid_id)
            if category_id is not None
        )
        async with sessions() as session:
            async with session.begin():
                await session.execute(
                    delete(ProductCategoryModel).where(
                        ProductCategoryModel.id.in_(target_ids)
                    )
                )
        await engine.dispose()


async def _exercise_category_claim() -> None:
    engine = create_async_engine(get_settings().database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    category_id = None
    try:
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            category = await repository.create(
                CategoryProfileData(
                    name=f"租约类别-{uuid4()}",
                    category_level=1,
                    definition="租约测试",
                    status=CategoryStatus.ACTIVE,
                    features=_active_features(),
                )
            )
            category_id = category.id
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            claimed = await repository.claim_next_embedding(
                "worker-a", NOW + timedelta(seconds=60)
            )
            assert claimed is not None
            assert claimed.category.id == category_id
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            # 集成库可能还存在其他待向量化分类，因此不能用“全局无可领取任务”
            # 证明当前分类的排他性；错误 owner 无法释放当前租约即可验证该契约。
            assert (
                await repository.release_embedding_lease(
                    category_id,
                    "worker-b",
                    claimed.category.embedding_generation,
                )
                is False
            )
            assert await repository.release_embedding_lease(
                category_id,
                "worker-a",
                claimed.category.embedding_generation,
            )
    finally:
        if category_id is not None:
            async with sessions() as session:
                async with session.begin():
                    await session.execute(
                        delete(ProductCategoryModel).where(
                            ProductCategoryModel.id == category_id
                        )
                    )
        await engine.dispose()


@pytest.mark.skipif(not _enabled(), reason="requires migrated local PostgreSQL")
def test_product_claim_writeback_requires_owner_generation_and_hash() -> None:
    asyncio.run(_exercise_product_claim())


async def _exercise_product_claim() -> None:
    engine = create_async_engine(get_settings().database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    root_id = uuid4()
    category_id = uuid4()
    document_id = uuid4()
    try:
        async with sessions() as session:
            async with session.begin():
                session.add_all(
                    [
                        ProductCategoryModel(
                            id=root_id,
                            name=f"一级租约-{root_id}",
                            parent_id=None,
                            category_level=1,
                            definition="一级",
                            keywords=[],
                            search_boost_terms=[],
                            examples={},
                            status="ACTIVE",
                            embedding_status="DIRTY",
                            created_at=NOW,
                            updated_at=NOW,
                        ),
                        ProductCategoryModel(
                            id=category_id,
                            name=f"二级租约-{category_id}",
                            parent_id=root_id,
                            category_level=2,
                            definition="二级",
                            keywords=[],
                            search_boost_terms=[],
                            examples={},
                            status="ACTIVE",
                            embedding_status="DIRTY",
                            created_at=NOW,
                            updated_at=NOW,
                        ),
                        OriDocumentModel(
                            id=document_id,
                            file_name=f"embedding-claim-{document_id}.pdf",
                            file_format=DocumentFormat.PDF.value,
                            file_hash=SHA256_ZERO,
                            version=1,
                            upload_date=NOW,
                            page_count=1,
                            object_key=f"ori-documents/{document_id}.pdf",
                        ),
                    ]
                )
        async with sessions() as session:
            repository = SqlAlchemyProductRepository(session, now=lambda: NOW)
            product = (
                await repository.create_products_from_document(
                    (
                        ProductData(
                            category_id=category_id,
                            document_id=document_id,
                            name="心电图机",
                            model="M1",
                            source_object_key="product-scope/test.json",
                            source_hash=SHA256_ZERO,
                            status=ProductStatus.ACTIVE,
                        ),
                    )
                )
            )[0]
            semantic = (
                await repository.replace_semantic_texts(
                    product.id,
                    (
                        ProductSemanticTextData(
                            sequence_no=1,
                            semantic_text="采样率 1000Hz",
                            source_refs=(
                                ProductSourceReference(
                                    block_id="block-1",
                                    source_pointer="/pages/0/blocks/1",
                                    physical_page_number=1,
                                ),
                            ),
                        ),
                    ),
                )
            )[0]
        async with sessions() as session:
            repository = SqlAlchemyProductRepository(session, now=lambda: NOW)
            claimed = await repository.claim_embedding_batch(
                "worker-a",
                NOW + timedelta(seconds=60),
                limit=10,
            )
            assert len(claimed) == 1
            assert claimed[0].semantic_text.semantic_text == semantic.semantic_text
        async with sessions() as session:
            repository = SqlAlchemyProductRepository(session, now=lambda: NOW)
            with pytest.raises(ProductPersistenceConflictError):
                await repository.mark_embedding_ready(
                    product.id,
                    sequence_no=1,
                    source_hash=semantic.source_hash,
                    worker_id="worker-b",
                    generation=semantic.embedding_generation,
                )
        async with sessions() as session:
            repository = SqlAlchemyProductRepository(session, now=lambda: NOW)
            ready = await repository.mark_embedding_ready(
                product.id,
                sequence_no=1,
                source_hash=semantic.source_hash,
                worker_id="worker-a",
                generation=semantic.embedding_generation,
            )
            assert ready.embedding_status.value == "READY"
    finally:
        async with sessions() as session:
            async with session.begin():
                await session.execute(
                    delete(ProductModel).where(ProductModel.document_id == document_id)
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
