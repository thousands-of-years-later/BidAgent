from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.shared.config import Settings


BASE_SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost/bid_agent",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test-access-key",
    "MINIO_SECRET_KEY": "test-secret-key",
}


def test_bid_device_category_defaults_preserve_sparse_scoring_policy() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    assert sum(
        (
            settings.bid_device_category_function_weight,
            settings.bid_device_category_purpose_weight,
            settings.bid_device_category_scenario_weight,
            settings.bid_device_category_audience_weight,
            settings.bid_device_category_technology_weight,
        ),
        Decimal("0"),
    ) == Decimal("1")
    assert settings.bid_device_category_score_threshold == Decimal("0.6")
    assert settings.bid_device_category_ambiguity_margin == Decimal("0.05")
    assert settings.bid_device_category_max_output_tokens == 4096


@pytest.mark.parametrize(
    "overrides",
    (
        {"BID_DEVICE_CATEGORY_FUNCTION_WEIGHT": "0.31"},
        {
            "BID_DEVICE_CATEGORY_WORKER_LEASE_SECONDS": 30,
            "BID_DEVICE_CATEGORY_WORKER_HEARTBEAT_SECONDS": 30,
        },
    ),
)
def test_bid_device_category_configuration_rejects_invalid_combinations(
    overrides,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE_SETTINGS, **overrides)
