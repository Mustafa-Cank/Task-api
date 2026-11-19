import pytest
from pydantic import ValidationError

from app.config import DatabaseSettings, Settings, get_settings


def test_short_secret_key_is_rejected():
    with pytest.raises(ValidationError, match="at least 32"):
        Settings(_env_file=None, secret_key="too-short")


def test_placeholder_secret_key_is_rejected():
    with pytest.raises(ValidationError, match="placeholder"):
        Settings(_env_file=None, secret_key="change-me-to-a-long-random-string")


def test_good_secret_key_is_accepted():
    key = "a" * 32
    assert Settings(_env_file=None, secret_key=key).secret_key == key


def test_get_settings_rejects_bad_key(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "short")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        # drop anything cached here so other tests read the real key again
        get_settings.cache_clear()


def test_database_settings_do_not_need_secret_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    assert DatabaseSettings(_env_file=None).database_url.startswith("sqlite")


def test_unknown_jwt_algorithm_is_rejected():
    with pytest.raises(ValidationError, match="jwt_algorithm"):
        Settings(_env_file=None, secret_key="a" * 32, jwt_algorithm="none")


def test_other_hmac_algorithm_is_accepted():
    settings = Settings(_env_file=None, secret_key="a" * 32, jwt_algorithm="HS512")
    assert settings.jwt_algorithm == "HS512"


def test_bad_secret_key_is_not_shown_in_the_error(monkeypatch):
    key = "short-private-key-1234"
    with pytest.raises(ValidationError) as info:
        Settings(_env_file=None, secret_key=key)
    assert key not in str(info.value)

    # the same when it comes from the environment at startup
    monkeypatch.setenv("SECRET_KEY", "change-me-private-value-5678")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError) as info:
            get_settings()
        assert "private-value-5678" not in str(info.value)
    finally:
        get_settings.cache_clear()
