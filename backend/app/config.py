"""Environment-based configuration with validation.

All settings come from environment variables (prefix ``COLLABTEX_``) or a
``.env`` file. Startup fails fast with a readable error when a required value
is missing or invalid; there are no hardcoded credentials.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COLLABTEX_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = True

    # --- Core infrastructure -------------------------------------------------
    database_url: str = Field(..., description="postgresql+asyncpg://user:pass@host/db")
    redis_url: str = Field("redis://localhost:6379/0")
    secret_key: str = Field(..., min_length=32, description="JWT signing key (>=32 chars)")

    # Public origin of the web app (used for invitation links + Origin checks)
    public_url: str = "http://localhost:8080"
    allowed_origins: list[str] = Field(default_factory=list)

    # --- Auth ----------------------------------------------------------------
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 30
    cookie_secure: bool = False
    allow_registration: bool = True

    # --- Storage -------------------------------------------------------------
    storage_backend: Literal["s3", "local"] = "local"
    storage_local_path: str = "./data/storage"
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "collabtex"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None

    # --- Project limits (infrastructure protection, NOT quotas) -------------
    max_file_size_mb: int = 50
    max_project_size_mb: int = 500
    max_files_per_project: int = 5000
    max_zip_entries: int = 5000
    max_zip_uncompressed_mb: int = 1024
    max_zip_ratio: int = 200

    # --- Compilation --------------------------------------------------------
    # Resource controls per compile job. There is deliberately no per-user
    # count/day limit: throughput is bounded only by worker capacity.
    compile_timeout_seconds: int = 240
    compile_memory_mb: int = 2048
    compile_cpus: float = 2.0
    compile_disk_mb: int = 2048
    compile_max_output_mb: int = 512
    compile_pids_limit: int = 512
    worker_concurrency: int = 4
    compile_sandbox: Literal["docker", "local"] = "local"
    compile_docker_image: str = "collabtex-texlive:latest"
    # Optional OCI runtime for compile containers, e.g. "runsc" (gVisor) for a stronger boundary.
    compile_docker_runtime: str | None = None
    # Directory where job workspaces are created (inside the worker)
    compile_work_dir: str = "./data/compile"
    # Same directory as seen by the Docker host (for sibling containers)
    compile_host_work_dir: str | None = None
    # uid/gid used for the untrusted TeX process in the local sandbox
    compile_uid: int | None = None
    compile_gid: int | None = None
    auto_compile_debounce_ms: int = 2500
    compile_history_keep: int = 50

    # --- Collaboration ------------------------------------------------------
    collab_compact_after_updates: int = 500
    collab_flush_interval_seconds: float = 2.0
    version_snapshot_interval_seconds: int = 300

    # --- Rate limiting -------------------------------------------------------
    rate_limit_enabled: bool = True
    rate_limit_auth_per_minute: int = 20
    rate_limit_api_per_minute: int = 1200
    rate_limit_ws_connections_per_user: int = 50

    # --- GitHub ---------------------------------------------------------------
    github_api_url: str = "https://api.github.com"

    @field_validator("database_url")
    @classmethod
    def _db_url(cls, v: str) -> str:
        if not v.startswith("postgresql"):
            raise ValueError("database_url must be a PostgreSQL URL")
        if v.startswith("postgresql://"):
            v = "postgresql+asyncpg://" + v[len("postgresql://") :]
        return v

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        if self.storage_backend == "s3" and not (self.s3_access_key and self.s3_secret_key):
            raise ValueError("s3 storage requires COLLABTEX_S3_ACCESS_KEY and COLLABTEX_S3_SECRET_KEY")
        if self.env == "production":
            if "change-me" in self.secret_key:
                raise ValueError("Refusing to start in production with a placeholder secret key")
            if self.compile_sandbox == "local" and self.compile_uid is None:
                # TeX running as the worker's own uid could read the worker's
                # /proc/<pid>/environ (secrets). Require a dedicated uid.
                raise ValueError("compile_sandbox=local in production requires COLLABTEX_COMPILE_UID "
                                 "(a dedicated unprivileged user); prefer compile_sandbox=docker")
        if not self.allowed_origins:
            self.allowed_origins = [self.public_url.rstrip("/")]
        return self

    @property
    def max_file_size(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @property
    def max_project_size(self) -> int:
        return self.max_project_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
