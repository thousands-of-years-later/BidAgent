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


def test_vision_configuration_uses_safe_defaults_and_secret_key() -> None:
    settings = Settings(
        _env_file=None,
        **BASE_SETTINGS,
        VISION_BASE_URL="https://vision.example/v1",
        VISION_API_KEY="vision-private-key",
        VISION_MODEL="vision-model",
    )

    assert settings.vision_base_url == "https://vision.example/v1"
    assert settings.vision_model == "vision-model"
    assert settings.vision_api_key is not None
    assert settings.vision_api_key.get_secret_value() == "vision-private-key"
    assert settings.vision_timeout_seconds == 60
    assert settings.vision_max_retries == 2
    assert settings.vision_retry_backoff_seconds == 0.5
    assert settings.vision_max_output_tokens == 2048
    assert settings.vision_max_images_per_request == 4
    assert settings.vision_max_image_bytes == 10 * 1024 * 1024
    assert settings.vision_render_dpi == 144
    assert "vision-private-key" not in repr(settings)


@pytest.mark.parametrize(
    "values",
    [
        {"VISION_BASE_URL": "https://vision.example/v1"},
        {"VISION_API_KEY": "key"},
        {"VISION_MODEL": "model"},
        {
            "VISION_BASE_URL": "https://vision.example/v1",
            "VISION_API_KEY": "key",
        },
    ],
)
def test_vision_connection_fields_must_be_configured_together(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="VISION_BASE_URL"):
        Settings(_env_file=None, **BASE_SETTINGS, **values)


def test_vision_connection_can_be_absent_until_worker_is_built() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    assert settings.vision_base_url is None
    assert settings.vision_api_key is None
    assert settings.vision_model is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("VISION_TIMEOUT_SECONDS", 0),
        ("VISION_MAX_IMAGES_PER_REQUEST", 0),
        ("VISION_MAX_IMAGE_BYTES", 0),
        ("VISION_RENDER_DPI", 0),
    ],
)
def test_vision_runtime_limits_must_be_positive(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            **BASE_SETTINGS,
            VISION_BASE_URL="https://vision.example/v1",
            VISION_API_KEY="key",
            VISION_MODEL="model",
            **{field: value},
        )


def test_blank_vision_api_key_is_rejected_without_exposing_it() -> None:
    with pytest.raises(ValidationError) as captured:
        Settings(
            _env_file=None,
            **BASE_SETTINGS,
            VISION_BASE_URL="https://vision.example/v1",
            VISION_API_KEY="   ",
            VISION_MODEL="model",
        )

    assert "VISION_API_KEY must not be blank" in str(captured.value)
