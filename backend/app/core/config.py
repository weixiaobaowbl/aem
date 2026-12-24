from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AEM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "AEM"
    debug: bool = True
    api_key: str = "aem-dev-api-key"
    encryption_key: str = "8w4S1l4F0zQ2x9K6nP3rV7yB5mC2jH8dT1qW4eR6uY0="

    mysql_dsn: str = "mysql+aiomysql://aem:aem_password@192.168.126.128:3308/aem?charset=utf8mb4"
    redis_url: str = "redis://192.168.126.128:6380/0"

    sandbox_ttl_seconds: int = 3600
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
