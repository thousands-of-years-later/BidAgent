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
    CategorySemantic,
    CategorySemanticAspect,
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
from app.infrastructure.db.models.category_profile import (
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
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


def _active_semantics() -> tuple[CategorySemantic, ...]:
    return (
        CategorySemantic(aspect=CategorySemanticAspect.功能, content="1.采集：采集信号。"),
        CategorySemantic(aspect=CategorySemanticAspect.用途, content="1.监测：持续监测。"),
        CategorySemantic(aspect=CategorySemanticAspect.适用场景, content="1.ICU：重症监护。"),
        CategorySemantic(aspect=CategorySemanticAspect.适用对象, content="1.患者：受检人群。"),
        CategorySemantic(aspect=CategorySemanticAspect.核心技术, content="1.ECG：心电技术。"),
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
                # 模拟绕过领域层写入的损坏类别：五类人工语义完整，但缺少
                # 唯一作为综合向量来源的第六条综合画像。
                session.add(
                    ProductCategoryModel(
                        id=malformed_id,
                        name=f"不完整历史类别-{malformed_id}",
                        parent_id=None,
                        category_level=1,
                        definition="缺少语义特征",
                        keywords=[],
                        search_boost_terms=[],
                        status=CategoryStatus.DONE.value,
                        embedding_status=CategoryEmbeddingStatus.NOT_DONE.value,
                        created_at=MALFORMED_CATEGORY_TIME,
                        updated_at=MALFORMED_CATEGORY_TIME,
                    )
                )
                # 两个 ORM 模型没有声明 relationship，必须显式 flush 主表，
                # 让后续特征 INSERT 稳定满足外键而不依赖 flush 排序推断。
                await session.flush()
                session.add_all(
                    ProductCategoryFeatureModel(
                        id=uuid4(),
                        category_id=malformed_id,
                        aspect=semantic.aspect.value,
                        content=semantic.content,
                        created_at=MALFORMED_CATEGORY_TIME,
                        updated_at=MALFORMED_CATEGORY_TIME,
                    )
                    for semantic in _active_semantics()
                )
        async with sessions() as session:
            repository = SqlAlchemyCategoryProfileRepository(session, now=lambda: NOW)
            valid = await repository.create(
                CategoryProfileData(
                    name=f"坏记录之后的有效类别-{uuid4()}",
                    category_level=1,
                    definition="用于验证队列继续扫描",
                    status=CategoryStatus.DONE,
                    semantics=_active_semantics(),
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
            assert malformed.embedding_status == CategoryEmbeddingStatus.NOT_DONE.value
            assert malformed.embedding_error_code is not None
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
                    status=CategoryStatus.DONE,
                    semantics=_active_semantics(),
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
            assert len(claimed.sources) == 6
            assert claimed.sources[0].content == _active_semantics()[0].content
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
                            status="DONE",
                            embedding_status="NOT_DONE",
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
                            status="DONE",
                            embedding_status="NOT_DONE",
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
                            document_id=document_id,
                            name="心电图机",
                            model="M1",
                            source_object_key="product-scope/test.json",
                            source_hash=SHA256_ZERO,
                            status=ProductStatus.DONE,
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
            assert ready.embedding_status.value == "DONE"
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
