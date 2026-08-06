from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.product_scope_output_schemas import ProductExtractionOutput
from app.domain.product_document_scope import (
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product_document_scope import (
    ProductScopeAnalysisModel,
    ProductScopeAnalysisStepModel,
    ProductScopeHumanReviewModel,
)
from app.infrastructure.db.models.product_model_scope import (
    ProductModelScopeAnalysisModel,
)
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.shared.config import get_settings
from app.shared.exceptions import ProductScopeAnalysisConflictError


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
pytestmark = pytest.mark.integration


def _integration_tests_enabled() -> bool:
    return os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) == "1"


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with local PostgreSQL configuration.",
)
def test_analysis_is_idempotent_claimed_once_and_human_review_is_optimistic() -> None:
    asyncio.run(_exercise_repository())


async def _exercise_repository() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    document_id = uuid4()
    analysis_id = None
    now = datetime.now(UTC)
    try:
        async with session_factory() as session:
            async with session.begin():
                session.add(
                    OriDocumentModel(
                        id=document_id,
                        file_name=f"repository-{document_id}.pdf",
                        file_format="PDF",
                        file_hash=uuid4().hex * 2,
                        version=1,
                        upload_date=now,
                        page_count=None,
                        object_key=f"ori-documents/{document_id}.pdf",
                    )
                )

        async with session_factory() as session:
            repository = SqlAlchemyProductScopeAnalysisRepository(session)
            first = await repository.create_or_get(document_id)
            second = await repository.create_or_get(document_id)
            analysis_id = first.id
            assert second.id == first.id

        async def claim(worker_id: str) -> object:
            async with session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                return await repository.claim_next(
                    worker_id,
                    now + timedelta(minutes=10),
                )

        claims = await asyncio.gather(claim("worker-1"), claim("worker-2"))
        assert sum(claimed is not None for claimed in claims) == 1

        async with session_factory() as session:
            repository = SqlAlchemyProductScopeAnalysisRepository(session)
            waiting = await repository.require_human_review(analysis_id)
            assert waiting.status is ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW
            output = ProductExtractionOutput(
                decision=ProductScopeDecision.MULTIPLE,
                products=[{"model": "ECG-A"}, {"model": "ECG-B"}],
                evidence_block_ids=[],
                reason="人工判断",
            )
            reviewed = await repository.save_human_review(
                analysis_id,
                waiting.version,
                output,
            )
            assert reviewed.final_decision is ProductScopeDecision.MULTIPLE
            with pytest.raises(ProductScopeAnalysisConflictError):
                await repository.save_human_review(
                    analysis_id,
                    waiting.version,
                    output,
                )
        async with session_factory() as session:
            model_scope = await session.scalar(
                select(ProductModelScopeAnalysisModel).where(
                    ProductModelScopeAnalysisModel.product_scope_analysis_id
                    == analysis_id
                )
            )
            assert model_scope is not None
            assert model_scope.status == "QUEUED"
            assert model_scope.models == ["ECG-A", "ECG-B"]
    finally:
        async with session_factory() as session:
            async with session.begin():
                if analysis_id is not None:
                    await session.execute(
                        delete(ProductModelScopeAnalysisModel).where(
                            ProductModelScopeAnalysisModel.product_scope_analysis_id
                            == analysis_id
                        )
                    )
                    await session.execute(
                        delete(ProductScopeHumanReviewModel).where(
                            ProductScopeHumanReviewModel.analysis_id == analysis_id
                        )
                    )
                    await session.execute(
                        delete(ProductScopeAnalysisStepModel).where(
                            ProductScopeAnalysisStepModel.analysis_id == analysis_id
                        )
                    )
                    await session.execute(
                        delete(ProductScopeAnalysisModel).where(
                            ProductScopeAnalysisModel.id == analysis_id
                        )
                    )
                await session.execute(
                    delete(OriDocumentModel).where(OriDocumentModel.id == document_id)
                )
        await engine.dispose()
