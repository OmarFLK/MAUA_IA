from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    baro_base_url: str = "https://ia.maua.br/api/v1"
    baro_api_key: str = ""
    baro_model: str = "google/gemma-3-27b"
    baro_supports_thinking: bool = False
    baro_timeout_seconds: float = 120.0
    jev_scope_enabled: bool = False
    jev_api_key: str = Field(default="", repr=False)
    jev_model: str = "jev-1.14.0"
    jev_timeout_seconds: float = Field(default=2.0, ge=0.1, le=10)
    jev_scope_min_probability: float = Field(default=0.8, ge=0.5, le=1)
    cache_enabled: bool = False
    redis_url: str = Field(default="", repr=False)
    cache_prefix: str = Field(default="maua:production", pattern=r"^[a-zA-Z0-9:_-]{1,80}$")
    cache_timeout_ms: int = Field(default=250, ge=10, le=2000)
    cache_max_bytes: int = Field(default=524288, ge=1024, le=2097152)
    rag_backend: str = Field(default="local", pattern=r"^(local|pgvector)$")
    embedding_model_path: str = "models/semob-multilingual"
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: str = ""
    database_auto_create: bool = False
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_max_overflow: int = Field(default=10, ge=0, le=100)
    database_pool_timeout_seconds: float = Field(default=30.0, ge=1, le=300)
    database_pool_recycle_seconds: int = Field(default=1800, ge=60, le=86_400)
    jwt_secret: str = Field(min_length=32)
    jwt_expire_minutes: int = 480
    seed_test_users: bool = False
    seed_test_password: str = ""
    semob_database_path: str = "data/database/semob.duckdb"
    semob_rag_path: str = "data/database/rag.sqlite"
    semob_memory_retention_days: int = Field(default=14, ge=1)
    app_environment: str = "production"
    # Only a digest is stored by the provider; the raw key belongs to SEMOB.
    semob_integration_key_sha256: str = Field(default="", pattern=r"^$|^[a-f0-9]{64}$")

    @field_validator('semob_memory_retention_days')
    @classmethod
    def cap_history_retention(cls, value: int) -> int:
        # Older deployments may still have the former 30-day environment value.
        return min(value, 14)

    @property
    def configured(self) -> bool:
        return bool(self.baro_api_key.strip() and self.baro_base_url.strip())

    @property
    def database_configured(self) -> bool:
        return bool(self.database_url.strip())

    @property
    def sqlalchemy_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url.removeprefix("postgres://")
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url.removeprefix("postgresql://")
        if url.startswith("postgresql+asyncpg://"):
            parts = urlsplit(url)
            query = []
            for key, value in parse_qsl(parts.query, keep_blank_values=True):
                if key == "channel_binding":
                    # libpq supports this option, but asyncpg does not expose it.
                    continue
                query.append(("ssl" if key == "sslmode" else key, value))
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
        return url

    @property
    def base_url(self) -> str:
        return self.baro_base_url.rstrip("/")

    @property
    def origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def semob_database_file(self) -> Path:
        return Path(self.semob_database_path).resolve()

    @property
    def semob_rag_file(self) -> Path:
        return Path(self.semob_rag_path).resolve()

    @property
    def development(self) -> bool:
        return self.app_environment.casefold() == "development"


settings = Settings()
