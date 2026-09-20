from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    ensure_bid_device_category_analysis_locked,
)


@pytest.mark.asyncio
async def test_ensure_analysis_creates_one_queued_task_for_a_new_device() -> None:
    session = Mock()
    session.scalar = AsyncMock(return_value=None)
    session.flush = AsyncMock()
    session.add = Mock()
    device_id = UUID(int=10)
    analysis_id = UUID(int=20)
    now = datetime(2026, 9, 3, tzinfo=UTC)

    model = await ensure_bid_device_category_analysis_locked(
        session,
        device_id,
        now,
        new_id=lambda: analysis_id,
    )

    assert model.id == analysis_id
    assert model.device_id == device_id
    assert model.status == "QUEUED"
    assert model.generation == 1
    session.add.assert_called_once_with(model)
    session.flush.assert_awaited_once()

