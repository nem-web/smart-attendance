import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.fixture(autouse=True)
def clear_api_keys(monkeypatch):
    monkeypatch.delenv("ML_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)


def test_missing_api_key():
    with pytest.raises(ValidationError, match="must be configured"):
        Settings(_env_file=None)


@pytest.mark.parametrize("key", ["", " ", "   "])
def test_blank_api_key(key):
    with pytest.raises(ValidationError, match="must be configured"):
        Settings(_env_file=None, ML_API_KEY=key)


@pytest.mark.parametrize("key", ["dev-ml-key", " dev-ml-key "])
def test_insecure_fallback_rejected(key):
    with pytest.raises(ValidationError, match="not allowed"):
        Settings(_env_file=None, ML_API_KEY=key)


def test_valid_api_key():
    key = "test-only-explicit-ml-key"
    config = Settings(_env_file=None, ML_API_KEY=key)

    assert config.ML_API_KEY == key
    assert config.API_KEY == key


def test_legacy_api_key():
    key = "test-only-legacy-key"
    config = Settings(_env_file=None, API_KEY=key)

    assert config.ML_API_KEY == key
    assert config.API_KEY == key


def test_primary_key_takes_precedence():
    config = Settings(
        _env_file=None,
        ML_API_KEY="test-primary-key",
        API_KEY="test-legacy-key",
    )

    assert config.ML_API_KEY == "test-primary-key"
    assert config.API_KEY == "test-primary-key"


def test_insecure_legacy_key_rejected():
    with pytest.raises(ValidationError, match="not allowed"):
        Settings(_env_file=None, API_KEY="dev-ml-key")
