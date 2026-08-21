from __future__ import annotations

from app.shared.config import Settings


BASE_SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost/bid_agent",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test-access-key",
    "MINIO_SECRET_KEY": "test-secret-key",
}


def test_official_mineru_configuration_uses_safe_defaults_and_secret_token() -> None:
    settings = Settings(
        _env_file=None,
        **BASE_SETTINGS,
        MINERU_API_TOKEN="private-mineru-token",
    )

    assert settings.mineru_base_url == "https://mineru.net/api/v4"
    assert settings.mineru_model_version == "pipeline"
    assert settings.mineru_language == "ch"
    assert settings.mineru_is_ocr is False
    assert settings.mineru_enable_formula is True
    assert settings.mineru_enable_table is True
    assert settings.mineru_api_token is not None
    assert settings.mineru_api_token.get_secret_value() == "private-mineru-token"
    assert "private-mineru-token" not in repr(settings)


def test_mineru_token_can_be_absent_until_a_pdf_worker_is_built() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    assert settings.mineru_api_token is None
