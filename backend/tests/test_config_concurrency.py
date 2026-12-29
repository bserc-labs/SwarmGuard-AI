"""Startup checks for the two consumers of the per-worker connection pool."""

import pytest
from pydantic import ValidationError

from config import Settings


@pytest.fixture
def limits():
    return dict(
        _env_file=None,
        _secrets_dir=None,
        SECRET_KEY="a" * 48,
        DRONE_API_KEY="b" * 48,
        DATABASE_URL="postgresql://user:example-long-password@localhost/db",
        UVICORN_WORKERS=1,
        DB_POOL_SIZE=6,
        DB_MAX_OVERFLOW=0,
        DB_POOL_RESERVE=4,
        HTTP_MAX_IN_FLIGHT=1,
        BACKGROUND_THREADS=1,
    )


def test_one_request_and_one_thread_can_exactly_fill_the_remaining_pool(limits):
    settings = Settings(**limits)
    assert settings.HTTP_MAX_IN_FLIGHT == settings.BACKGROUND_THREADS == 1


@pytest.mark.parametrize("field", ["HTTP_MAX_IN_FLIGHT", "BACKGROUND_THREADS"])
@pytest.mark.parametrize("value", [0, -1])
def test_nonpositive_concurrency_is_rejected_even_with_spare_capacity(limits, field, value):
    limits[field] = value
    with pytest.raises(ValidationError, match="must each be at least 1"):
        Settings(**limits)
