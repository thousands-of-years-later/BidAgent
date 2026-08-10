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
    # 单元测试必须与开发机真实 .env 隔离，尤其不能读取已配置的远程密钥。
    return Settings(_env_file=None, **BASE_SETTINGS, **overrides)


def test_embedding_configuration_accepts_aliyun_compatible_endpoint() -> None:
    settings = _settings(
        EMBEDDING_BASE_URL=(
            "https://workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        ),
        EMBEDDING_API_KEY="test-embedding-key",
    )

    assert str(settings.embedding_base_url).rstrip("/").endswith("compatible-mode/v1")
    assert settings.embedding_api_key is not None
    assert settings.embedding_api_key.get_secret_value() == "test-embedding-key"
    assert "test-embedding-key" not in repr(settings)
    assert settings.embedding_model == "text-embedding-v4"
    assert settings.embedding_dimension == 1024
    assert settings.embedding_batch_size == 10


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        (
            {"EMBEDDING_BASE_URL": "not-a-url", "EMBEDDING_API_KEY": "key"},
            "EMBEDDING_BASE_URL",
        ),
        (
            {
                "EMBEDDING_BASE_URL": (
                    "https://workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
                )
            },
            "EMBEDDING_API_KEY",
        ),
        ({"EMBEDDING_API_KEY": "key"}, "EMBEDDING_BASE_URL"),
        (
            {
                "EMBEDDING_BASE_URL": (
                    "https://workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
                ),
                "EMBEDDING_API_KEY": "key",
                "EMBEDDING_DIMENSION": 1000,
            },
            "EMBEDDING_DIMENSION",
        ),
        (
            {
                "EMBEDDING_BASE_URL": (
                    "https://workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
                ),
                "EMBEDDING_API_KEY": "key",
                "EMBEDDING_MODEL": "another-model",
            },
            "EMBEDDING_MODEL",
        ),
    ],
)
def test_embedding_configuration_rejects_incomplete_or_invalid_values(
    overrides: dict[str, object],
    expected_message: str,
) -> None:
    with pytest.raises(ValidationError, match=expected_message):
        _settings(**overrides)


def test_embedding_configuration_can_be_entirely_absent() -> None:
    settings = _settings()

    assert settings.embedding_base_url is None
    assert settings.embedding_api_key is None
