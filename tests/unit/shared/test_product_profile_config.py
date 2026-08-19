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


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **BASE_SETTINGS, **overrides)


def test_product_profile_configuration_accepts_balanced_thresholds_and_reranker() -> None:
    settings = _settings(
        RERANK_BASE_URL="https://rerank.example/v1",
        RERANK_API_KEY="rerank-private-value",
        RERANK_MODEL="gte-rerank-v2",
    )

    assert settings.product_profile_vector_min_similarity == 0.30
    assert settings.product_profile_rerank_min_score == 0.20
    assert settings.rerank_model == "gte-rerank-v2"
    assert settings.rerank_api_key is not None
    assert "rerank-private-value" not in repr(settings)


@pytest.mark.parametrize(
    "overrides",
    (
        {"RERANK_BASE_URL": "https://rerank.example/v1"},
        {"RERANK_API_KEY": "secret", "RERANK_MODEL": "model"},
        {"PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY": 1.1},
        {"PRODUCT_PROFILE_RERANK_MIN_SCORE": -0.1},
        {
            "PRODUCT_PROFILE_WORKER_LEASE_SECONDS": 30,
            "PRODUCT_PROFILE_WORKER_HEARTBEAT_SECONDS": 30,
        },
    ),
)
def test_product_profile_configuration_rejects_partial_or_invalid_values(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        _settings(**overrides)
