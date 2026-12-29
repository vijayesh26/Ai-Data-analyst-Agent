"""Application configuration loaded from environment variables / .env file."""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_PATTERNS = (
    "change_me",
    "changeme",
    "placeholder",
    "your_secret",
    "your-secret",
    "secret_key_here",
    "replace_me",
    "example",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App
    app_name: str = "AI Data Analyst Agent"
    app_env: str = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Security — JWT_SECRET_KEY MUST be explicitly provided and non-placeholder
    jwt_secret_key: str = Field(..., min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # Initial admin / demo account (NEVER auto-promote the first random registrant)
    initial_admin_email: str = ""
    initial_admin_password: str = ""
    initial_admin_name: str = "Administrator"
    disable_public_registration: bool = False  # Set true for single-login college/public demos
    sync_reports_only: bool = False  # Set true on Cloud Run so reports finish inside the HTTP request

    # Reverse-proxy trust: X-Forwarded-For is honored ONLY when direct peer matches one of these IPs/CIDRs
    trusted_proxy_ips: str = ""

    # Database (PostgreSQL in prod/docker; SQLite default for zero-config local dev/tests)
    database_url: str = "sqlite:///./data/analyst.db"

    # Redis & background jobs
    redis_url: str = "redis://localhost:6379/0"
    job_queue_name: str = "analyst_jobs"
    use_redis_job_queue: bool = True  # Set false on single-disk hosts (e.g. Render) to run jobs in-process while keeping Redis for rate limiting
    job_fallback_inprocess: bool = True

    # Storage & upload validation
    storage_dir: str = "./storage"
    max_upload_size_mb: int = 50
    max_rows_preview: int = 500
    max_dataset_rows: int = 1_000_000
    allowed_upload_extensions: str = ".csv,.xlsx,.xls"

    # Rate limiting
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = 120
    rate_limit_auth_per_minute: int = 20
    rate_limit_agent_per_minute: int = 30

    # Isolated sandbox execution
    # Modes: container (dedicated HTTP sandbox container on internal network) | docker (ephemeral docker run --network=none) | subprocess | auto
    sandbox_mode: str = "auto"
    sandbox_service_url: str = ""
    sandbox_docker_image: str = "ai-analyst-sandbox:latest"
    sandbox_timeout_seconds: int = 15
    sandbox_memory_mb: int = 512
    sandbox_max_output_rows: int = 1000
    sandbox_max_output_bytes: int = 2_097_152

    # LLM Provider
    llm_provider: str = "local"  # local | openai | anthropic | ollama
    llm_temperature: float = 0.0
    llm_max_retries: int = 2
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-6"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        secret = value.strip()
        if not secret:
            raise ValueError("JWT_SECRET_KEY must be set and cannot be empty.")
        if len(secret) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long.")
        lower = secret.lower()
        for pat in _PLACEHOLDER_PATTERNS:
            if pat in lower:
                raise ValueError(
                    f"JWT_SECRET_KEY appears to use a placeholder value ('{pat}'). "
                    "Generate a strong random secret with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
                )
        return secret

    @field_validator("llm_provider")
    @classmethod
    def validate_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"local", "openai", "anthropic", "ollama"}:
            raise ValueError(f"Unsupported LLM_PROVIDER: {value}")
        return normalized

    @field_validator("sandbox_mode")
    @classmethod
    def validate_sandbox_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"auto", "container", "docker", "subprocess"}:
            raise ValueError(f"Unsupported SANDBOX_MODE: {value}")
        return normalized

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        url = value.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg2://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg2://" + url[len("postgresql://") :]
        return url

    @field_validator("initial_admin_email")
    @classmethod
    def normalize_admin_email(cls, value: str) -> str:
        return value.strip().lower()

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def upload_extensions(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_upload_extensions.split(",") if e.strip()}

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in self.trusted_proxy_ips.split(","):
            entry = raw.strip()
            if not entry:
                continue
            try:
                nets.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                continue
        return nets

    @property
    def effective_llm_provider(self) -> str:
        """Resolve provider, gracefully falling back to 'local' when API key is missing."""
        if self.llm_provider == "openai" and not self.openai_api_key:
            return "local"
        if self.llm_provider == "anthropic" and not self.anthropic_api_key:
            return "local"
        return self.llm_provider


@lru_cache
def get_settings() -> Settings:
    return Settings()
