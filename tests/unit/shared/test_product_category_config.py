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


def test_product_category_defaults_preserve_confirmed_weights_and_thresholds() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)
    assert sum(
        (
            settings.product_category_function_weight,
            settings.product_category_purpose_weight,
            settings.product_category_scenario_weight,
            settings.product_category_audience_weight,
            settings.product_category_technology_weight,
        ),
        Decimal("0"),
    ) == Decimal("1")
    assert settings.product_category_score_threshold == Decimal("0.6")
    assert settings.product_category_ambiguity_margin == Decimal("0.05")


@pytest.mark.parametrize(
    "overrides",
    (
        {"PRODUCT_CATEGORY_FUNCTION_WEIGHT": "0.31"},
        {
            "PRODUCT_CATEGORY_RAG_RETRIEVAL_TOP_K": 4,
            "PRODUCT_CATEGORY_RAG_RERANK_TOP_N": 5,
        },
        {
            "PRODUCT_CATEGORY_WORKER_LEASE_SECONDS": 30,
            "PRODUCT_CATEGORY_WORKER_HEARTBEAT_SECONDS": 30,
        },
    ),
)
def test_product_category_configuration_rejects_invalid_combinations(overrides) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE_SETTINGS, **overrides)
