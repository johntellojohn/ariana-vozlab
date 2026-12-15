"""Bootstrap server settings read strictly from minimal environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Server-level bootstrap configuration; operational keys live in /admin."""

    app_name: str = "Ariana VozLab"
    app_env: str = "production"
    port: int = 3003
    host_port: int = 249
    workers: int = 1
    data_dir: Path = Path("./data")
    config_master_key: str = ""
    admin_bootstrap_user: str = "admin"
    admin_bootstrap_password: str = "admin12345"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached bootstrap settings instance."""
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
