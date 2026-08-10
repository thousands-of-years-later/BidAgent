from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.domain.category_profile import CategoryEmbeddingStatus, CategoryStatus
from app.domain.ori_document import DocumentFormat
from app.domain.product import (
    ProductData,
    ProductEmbeddingStatus,
    ProductFactStatus,
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductSpecificationData,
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
from app.shared.config import get_settings
from app.shared.exceptions import InvalidProductError, ProductPersistenceConflictError


SHA256_ZERO = "0" * 64
SHA256_ONE = "1" * 64


def _integration_tests_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS") == "1"


def _product_data(
    category_id: UUID,
    document_id: UUID,
    *,
    name: str = "心电图机",
    model: str | None = None,
) -> ProductData:
    return ProductData(
        category_id=category_id,
        document_id=document_id,
        name=name,
        model=model,
        source_object_key=f"product-scope/{document_id}/document_ir-v2.0.json",
        source_hash=SHA256_ZERO,
        status="ACTIVE",
    )


def _source(block_id: str) -> ProductSourceReference:
    return ProductSourceReference(
        block_id=block_id,
        source_pointer=f"/pages/1/blocks/{block_id}",
        physical_page_number=1,
    )


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_product_repository_persists_document_products_semantics_and_kv() -> None:
    asyncio.run(_exercise_repository())


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_product_repository_atomically_replaces_all_document_knowledge() -> None:
    asyncio.run(_exercise_atomic_document_knowledge())


async def _exercise_atomic_document_knowledge() -> None:
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    root_id = uuid4()
    category_id = uuid4()
    document_id = uuid4()
    product_ids: list[UUID] = []
    timestamp = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                session.add_all(
                    [
                        ProductCategoryModel(
                            id=root_id,
                            name=f"一级类别-知识-{root_id.hex}",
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
                            name=f"二级类别-知识-{category_id.hex}",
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
                            file_name=f"knowledge-{document_id.hex}.pdf",
                            file_format=DocumentFormat.PDF.value,
                            file_hash=SHA256_ONE,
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
                (
                    _product_data(category_id, document_id, model="M1"),
                    _product_data(category_id, document_id, model="M2"),
                )
            )
            product_ids.extend(product.id for product in products)

        knowledge = tuple(
            ProductKnowledgeData(
                product_id=product.id,
                semantic_texts=(
                    ProductSemanticTextData(
                        sequence_no=1,
                        semantic_text=f"标题路径：概述\n正文：\n{product.model}",
                        source_refs=(_source(f"body-{product.model}"),),
                    ),
                ),
                specifications=(
                    ProductSpecificationData(
                        spec_name="采样率",
                        value_text="1000" if product.model == "M1" else "500",
                        source_refs=(_source(f"spec-{product.model}"),),
                    ),
                ),
            )
            for product in products
        )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            saved = await repository.replace_document_knowledge(
                document_id,
                knowledge,
            )
            assert saved == knowledge

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            for product in products:
                semantics = await repository.get_semantic_texts(product.id)
                specifications = await repository.get_specifications(product.id)
                assert [item.sequence_no for item in semantics] == [1]
                assert len(specifications) == 1

        # 相同输入可幂等重放；随后故意改变一个产品的序号集合，整批必须回滚。
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            await repository.replace_document_knowledge(document_id, knowledge)

        conflicting = (
            knowledge[0].model_copy(
                update={
                    "semantic_texts": (
                        knowledge[0].semantic_texts[0],
                        ProductSemanticTextData(
                            sequence_no=2,
                            semantic_text="标题路径：新增\n正文：\n新增块",
                            source_refs=(_source("new-block"),),
                        ),
                    )
                }
            ),
            knowledge[1].model_copy(
                update={
                    "specifications": (
                        ProductSpecificationData(
                            spec_name="采样率",
                            value_text="被回滚",
                            source_refs=(_source("rollback-spec"),),
                        ),
                    )
                }
            ),
        )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            with pytest.raises(ProductPersistenceConflictError):
                await repository.replace_document_knowledge(
                    document_id,
                    conflicting,
                )

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            unchanged = await repository.get_specifications(products[1].id)
            assert unchanged[0].value_text == "500"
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
                # 即使业务断言在 product_ids 填充前中断，也必须按不可变文档边界清理。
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


async def _exercise_repository() -> None:
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    root_id = uuid4()
    category_id = uuid4()
    document_id = uuid4()
    created_product_ids: list[UUID] = []
    timestamp = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                session.add_all(
                    [
                        ProductCategoryModel(
                            id=root_id,
                            name=f"一级类别-{root_id.hex}",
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
                            name=f"二级类别-{category_id.hex}",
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
                            file_name=f"product-{document_id.hex}.pdf",
                            file_format=DocumentFormat.PDF.value,
                            file_hash=SHA256_ONE,
                            version=1,
                            upload_date=timestamp,
                            page_count=2,
                            object_key=f"ori-documents/{document_id}.pdf",
                        ),
                    ]
                )

        product_data = _product_data(category_id, document_id)
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            products = await repository.create_products_from_document((product_data,))
            created_product_ids.extend(product.id for product in products)
            assert len(products) == 1
            assert products[0].model is None
            assert products[0].embedding_status is ProductEmbeddingStatus.DIRTY

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            repeated = await repository.create_products_from_document((product_data,))
            assert repeated[0].id == created_product_ids[0]
            listed = await repository.list_by_document(document_id)
            assert [item.id for item in listed] == created_product_ids

        conflicting_product = product_data.model_copy(
            update={"source_hash": SHA256_ONE}
        )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            with pytest.raises(ProductPersistenceConflictError):
                await repository.create_products_from_document((conflicting_product,))

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            with pytest.raises(InvalidProductError):
                await repository.create_products_from_document(
                    (_product_data(root_id, document_id, name="错误层级产品"),)
                )

        semantic_items = (
            ProductSemanticTextData(
                sequence_no=1,
                semantic_text="产品概述",
                source_refs=(_source("block-4"),),
            ),
            ProductSemanticTextData(
                sequence_no=2,
                semantic_text="支持十二导联同步采集",
                source_refs=(_source("block-19"),),
            ),
        )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            saved_semantics = await repository.replace_semantic_texts(
                created_product_ids[0], semantic_items
            )
            assert [item.sequence_no for item in saved_semantics] == [1, 2]
            loaded_semantics = await repository.get_semantic_texts(
                created_product_ids[0]
            )
            assert [item.sequence_no for item in loaded_semantics] == [1, 2]

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            with pytest.raises(ProductPersistenceConflictError):
                await repository.replace_semantic_texts(
                    created_product_ids[0],
                    (semantic_items[0],),
                )

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            product = await repository.mark_embedding_ready(
                created_product_ids[0],
                sequence_no=1,
                source_hash=semantic_items[0].source_hash,
            )
            assert product.embedding_status is ProductEmbeddingStatus.DIRTY
            product = await repository.mark_embedding_ready(
                created_product_ids[0],
                sequence_no=2,
                source_hash=semantic_items[1].source_hash,
            )
            assert product.embedding_status is ProductEmbeddingStatus.READY

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            failed = await repository.mark_embedding_failed(
                created_product_ids[0],
                sequence_no=2,
                error_code="ElasticsearchTimeoutError",
            )
            assert failed.embedding_status is ProductEmbeddingStatus.FAILED
            recovered = await repository.mark_embedding_ready(
                created_product_ids[0],
                sequence_no=2,
                source_hash=semantic_items[1].source_hash,
            )
            assert recovered.embedding_status is ProductEmbeddingStatus.READY

        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            with pytest.raises(ProductPersistenceConflictError):
                await repository.mark_embedding_ready(
                    created_product_ids[0],
                    sequence_no=2,
                    source_hash=SHA256_ONE,
                )

        specifications = (
            ProductSpecificationData(
                spec_name="防护等级",
                value_text="IPX1",
                fact_status=ProductFactStatus.CONFLICT,
                source_refs=(_source("table-a"),),
            ),
            ProductSpecificationData(
                spec_name="防护等级",
                value_text="IPX2",
                fact_status=ProductFactStatus.CONFLICT,
                source_refs=(_source("table-b"),),
            ),
        )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            saved_specs = await repository.replace_specifications(
                created_product_ids[0], specifications
            )
            assert [item.value_text for item in saved_specs] == ["IPX1", "IPX2"]
            loaded_specs = await repository.get_specifications(created_product_ids[0])
            assert {item.value_text for item in loaded_specs} == {"IPX1", "IPX2"}
    finally:
        async with session_factory() as session:
            async with session.begin():
                if created_product_ids:
                    await session.execute(
                        delete(ProductSemanticTextModel).where(
                            ProductSemanticTextModel.product_id.in_(created_product_ids)
                        )
                    )
                    await session.execute(
                        delete(ProductSpecificationModel).where(
                            ProductSpecificationModel.product_id.in_(created_product_ids)
                        )
                    )
                    await session.execute(
                        delete(ProductModel).where(
                            ProductModel.id.in_(created_product_ids)
                        )
                    )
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
