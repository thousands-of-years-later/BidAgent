from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.shared.config import Settings


BASE_SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost/bid_agent",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test-access-key",
    "MINIO_SECRET_KEY": "test-secret-key",
}


def test_fact_batch_field_limit_defaults_to_thirty() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    assert settings.bid_device_fact_batch_max_fields == 30


@pytest.mark.parametrize("invalid_value", [0, -1])
def test_fact_batch_field_limit_must_be_positive(invalid_value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            **BASE_SETTINGS,
            BID_DEVICE_FACT_BATCH_MAX_FIELDS=invalid_value,
        )
