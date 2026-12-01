from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: SecretStr = Field(min_length=1)
    jwt_secret_key: SecretStr = Field(min_length=32)
    admin_emails: str = ""
    admin_bootstrap_key: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
