from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product_document_scope import ProductScopeAnalysisModel
from app.infrastructure.db.models.product_model_scope import ProductModelScopeAnalysisModel
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.infrastructure.db.repositories.product_model_scope_analysis_repository import (
    SqlAlchemyProductModelScopeAnalysisRepository,
)
from app.shared.config import get_settings


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_model_scope_task_is_idempotent_claimed_once_and_retryable() -> None:
    asyncio.run(_exercise_repository())


async def _exercise_repository() -> None:
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    document_id = uuid4()
    parent_id = None
    child_id = None
    now = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    OriDocumentModel(
                        id=document_id,
                        file_name=f"model-scope-{document_id}.pdf",
                        file_format="PDF",
                        file_hash=uuid4().hex * 2,
                        version=1,
                        upload_date=now,
                        page_count=None,
                        object_key=f"ori-documents/{document_id}.pdf",
                    )
                )
        async with session_factory() as session:
            parent_repository = SqlAlchemyProductScopeAnalysisRepository(session)
            parent = await parent_repository.create_or_get(document_id)
            parent_id = parent.id
        async with session_factory() as session:
            repository = SqlAlchemyProductModelScopeAnalysisRepository(session)
            first = await repository.create_or_get(parent_id, ("M1", "M2"))
            second = await repository.create_or_get(parent_id, ("M1", "M2"))
            child_id = first.id
            assert second.id == first.id

        async def claim(worker_id: str) -> object:
            async with session_factory() as session:
                repository = SqlAlchemyProductModelScopeAnalysisRepository(session)
                return await repository.claim_next(
                    worker_id,
                    now + timedelta(minutes=10),
                )

        claims = await asyncio.gather(claim("model-worker-1"), claim("model-worker-2"))
        claimed = next(item for item in claims if item is not None)
        assert sum(item is not None for item in claims) == 1

        async with session_factory() as session:
            repository = SqlAlchemyProductModelScopeAnalysisRepository(session)
            await repository.mark_failed(claimed.id, "TimeoutError")
            retried = await repository.retry_failed(claimed.id)
            assert retried.status.value == "QUEUED"
    finally:
        async with session_factory() as session:
            async with session.begin():
                if child_id is not None:
                    await session.execute(
                        delete(ProductModelScopeAnalysisModel).where(
                            ProductModelScopeAnalysisModel.id == child_id
                        )
                    )
                if parent_id is not None:
                    await session.execute(
                        delete(ProductScopeAnalysisModel).where(
                            ProductScopeAnalysisModel.id == parent_id
                        )
                    )
                await session.execute(
                    delete(OriDocumentModel).where(OriDocumentModel.id == document_id)
                )
        await engine.dispose()
