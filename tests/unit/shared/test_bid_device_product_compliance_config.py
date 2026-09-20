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


def test_product_compliance_defaults_bound_agent_and_worker() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    assert settings.product_compliance_agent_max_steps == 8
    assert settings.product_compliance_agent_max_searches == 2
    assert settings.product_compliance_retrieval_top_k == 8
    assert settings.product_compliance_worker_heartbeat_seconds < (
        settings.product_compliance_worker_lease_seconds
    )


@pytest.mark.parametrize(
    "overrides",
    (
        {
            "PRODUCT_COMPLIANCE_WORKER_LEASE_SECONDS": 30,
            "PRODUCT_COMPLIANCE_WORKER_HEARTBEAT_SECONDS": 30,
        },
        {"PRODUCT_COMPLIANCE_AGENT_MAX_SEARCHES": 9},
        {"MCP_UNITS_URL": "", "MCP_UNITS_TOKEN": "secret"},
    ),
)
def test_product_compliance_configuration_rejects_invalid_combinations(
    overrides,
) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE_SETTINGS, **overrides)
