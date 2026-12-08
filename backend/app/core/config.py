"""Typed configuration from environment variables (12-factor). See .env.example.

What belongs here versus on the organisation row (D-103): this file holds *deployment*
concerns - where the database is, which model provider to call, how large an upload the
platform will ever accept. Anything a customer should be able to change about how leave
works lives on their ``organizations`` row instead, because one deployment serves many
customers and they do not agree on policy.

Where both have a say, the platform value is a ceiling, never an override: an organisation
may set a 2 MB upload limit under a 5 MB platform limit, but not a 50 MB one.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Headroom"
    environment: Literal["local", "test", "production"] = "local"
    log_level: str = "INFO"
    log_json: bool = False

    database_url: str = "postgresql+psycopg://headroom:headroom@localhost:5432/headroom"
    # Pool sized to the database plan: a managed session pooler typically allows ~15 clients
    # per database on an entry-tier plan, shared by every app instance + the checkpointer.
    db_pool_size: int = 4
    db_max_overflow: int = 4
    db_pool_timeout_s: float = 10.0  # bursts queue for a connection instead of failing

    jwt_secret: str = Field(default="dev-only-change-me-please-32bytes!!", min_length=32)
    jwt_ttl_minutes: int = 8 * 60
    cors_origins: list[str] = ["http://localhost:5173"]  # SPA is same-origin in prod

    # Platform ceilings. An organisation configures its own limits under these.
    max_upload_mb: int = 5
    max_documents_ceiling: int = 20
    max_span_days_ceiling: int = 365

    # Whether anyone may create an organisation through the public endpoint. A private
    # deployment turns this off and provisions tenants out of band.
    allow_public_signup: bool = True

    # Demo mode exposes one-click sign-ins *and their passwords* on the login page. It must
    # stay off anywhere real data lives; the endpoint refuses to serve unless this is true.
    demo_mode: bool = False
    seed_demo_data: bool = False

    serve_frontend_dir: str | None = None  # path to built SPA (set in Docker)

    # Default timezone for a newly created organisation. Each org then owns its own.
    default_timezone: str = "UTC"

    # AI: provider-agnostic. "fake" = deterministic, offline, no key needed.
    llm_provider: Literal["groq", "openai_compat", "fake"] = "fake"
    llm_model: str = "openai/gpt-oss-120b"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_temperature: float = 0.0
    llm_timeout_s: float = 30.0
    agent_max_steps: int = 8

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, v: str) -> str:
        # Managed hosts hand out postgres:// URLs; SQLAlchemy needs the driver suffix.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix) :]
        return v

    @property
    def psycopg_dsn(self) -> str:
        """Plain libpq DSN for the LangGraph Postgres checkpointer."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://")

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
