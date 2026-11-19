from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class DatabaseSettings(BaseSettings):
    # values come from environment variables or the .env file in the project root
    # hide_input_in_errors keeps a bad SECRET_KEY out of the startup error
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: str = "sqlite:///./tasks.db"


class Settings(DatabaseSettings):
    # kept apart so migrations can run without a secret key
    secret_key: str
    # only HMAC algorithms, a wrong value stops the app at startup
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = 30

    @field_validator("secret_key")
    @classmethod
    def check_secret_key(cls, value: str) -> str:
        # no default on purpose, a weak key would make tokens easy to fake
        if value.startswith("change-me"):
            raise ValueError("SECRET_KEY is still the placeholder, set a real one")
        if len(value) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        return value


@lru_cache
def get_settings() -> Settings:
    # the key is checked the first time this is called, the app should call it at startup
    return Settings()
