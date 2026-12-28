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
    public_base_url: str = "https://sigcenter.ddns.net:249"
    workers: int = 1
    data_dir: Path = Path("./data")
    config_master_key: str = ""
    admin_bootstrap_user: str = "admin"
    admin_bootstrap_password: str = "admin12345"
    ariana_oauth_client_id: str = "eva_crm"
    ariana_oauth_client_secret: str = "ariana_eva_oauth_change_me_2026"
    ariana_sso_secret: str = "ariana_eva_sso_change_me_2026"
    ariana_oauth_allowed_redirects: str = (
        "https://sigcrm.pro/integraciones-cuentas/callback/*,"
        "https://*.sigcrm.pro/integraciones-cuentas/callback/*,"
        "http://localhost*/integraciones-cuentas/callback/*,"
        "http://127.0.0.1*/integraciones-cuentas/callback/*,"
        "http://*.test/integraciones-cuentas/callback/*"
    )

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
