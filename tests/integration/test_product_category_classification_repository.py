from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.domain.ori_document import DocumentFormat
from app.domain.product import ProductData
from app.domain.product_category_classification import ProductCategoryClassificationStatus
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import ProductModel
from app.infrastructure.db.models.product_category_classification import ProductCategoryClassificationAnalysisModel
from app.infrastructure.db.repositories.product_repository import SqlAlchemyProductRepository
from app.shared.config import get_settings


RUN_INTEGRATION_TESTS_VARIABLE = "RUN_INTEGRATION_TESTS"


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv(RUN_INTEGRATION_TESTS_VARIABLE) != "1",
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_new_product_creates_unique_queued_category_task_in_same_transaction() -> None:
    asyncio.run(_exercise_new_product_task())


async def _exercise_new_product_task() -> None:
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    document_id = uuid4()
    timestamp = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                stale_document_ids = tuple(
                    (
                        await session.scalars(
                            select(OriDocumentModel.id).where(
                                OriDocumentModel.file_name.like(
                                    "category-classification-%.pdf"
                                )
                            )
                        )
                    ).all()
                )
                if stale_document_ids:
                    await session.execute(
                        delete(ProductModel).where(
                            ProductModel.document_id.in_(stale_document_ids)
                        )
                    )
                    await session.execute(
                        delete(OriDocumentModel).where(
                            OriDocumentModel.id.in_(stale_document_ids)
                        )
                    )
                session.add(
                    OriDocumentModel(
                        id=document_id,
                        file_name=f"category-classification-{document_id.hex}.pdf",
                        file_format=DocumentFormat.PDF.value,
                        file_hash="7" * 64,
                        version=1,
                        upload_date=timestamp,
                        page_count=1,
                        object_key=f"ori-documents/{document_id}.pdf",
                    )
                )
        async with session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            first = await repository.create_products_from_document(
                (
                    ProductData(
                        document_id=document_id,
                        name="分类事务测试产品",
                        model="CATEGORY-TX-1",
                        source_object_key=f"product-scope/{document_id}/document.json",
                        source_hash="8" * 64,
                    ),
                )
            )
            second = await repository.create_products_from_document(
                (
                    ProductData(
                        document_id=document_id,
                        name="分类事务测试产品",
                        model="CATEGORY-TX-1",
                        source_object_key=f"product-scope/{document_id}/document.json",
                        source_hash="8" * 64,
                    ),
                )
            )
            assert first[0].id == second[0].id
        async with session_factory() as session:
            analyses = tuple(
                (
                    await session.scalars(
                        select(ProductCategoryClassificationAnalysisModel).where(
                            ProductCategoryClassificationAnalysisModel.product_id == first[0].id
                        )
                    )
                ).all()
            )
            assert len(analyses) == 1
            assert analyses[0].status == ProductCategoryClassificationStatus.QUEUED.value
    finally:
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    delete(ProductModel).where(ProductModel.document_id == document_id)
                )
                await session.execute(delete(OriDocumentModel).where(OriDocumentModel.id == document_id))
        await engine.dispose()
