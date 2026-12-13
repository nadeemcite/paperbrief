"""Typed settings read from the environment and an optional `.env` file.

Secrets are `SecretStr`, so they never appear in `repr()` or logs by accident.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

REQUIRED_DB_NAME = "paperbrief"
GOOGLE_CALLBACK_PATH = "/auth/google/callback"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_file() -> str:
    return os.environ.get("PAPERBRIEF_ENV_FILE", str(PROJECT_ROOT / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_file(), env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    # Model client (OpenAI SDK, Chat Completions format only).
    base_url: str = Field("https://ollama.com/v1", validation_alias="PAPERBRIEF_BASE_URL")
    api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("PAPERBRIEF_API_KEY", "OLLAMA_API_KEY")
    )
    model: str = Field("glm-5.4", validation_alias="PAPERBRIEF_MODEL")
    model_outline: str = Field("inkling-2-small", validation_alias="PAPERBRIEF_MODEL_OUTLINE")
    model_glossary: str = Field("inkling-2-small", validation_alias="PAPERBRIEF_MODEL_GLOSSARY")
    model_slides: str = Field("glm-5.4", validation_alias="PAPERBRIEF_MODEL_SLIDES")
    model_flashcards: str = Field("glm-5.4", validation_alias="PAPERBRIEF_MODEL_FLASHCARDS")
    model_quiz: str = Field("glm-5.4", validation_alias="PAPERBRIEF_MODEL_QUIZ")
    model_quiz_check: str = Field("inkling-2-small", validation_alias="PAPERBRIEF_MODEL_QUIZ_CHECK")
    model_translate: str = Field("gemma4:31b", validation_alias="PAPERBRIEF_MODEL_TRANSLATE")

    # Paper processing.
    max_tokens: int = Field(16000, validation_alias="PAPERBRIEF_MAX_TOKENS")  # reasoning models
    llm_timeout: float = Field(240.0, validation_alias="PAPERBRIEF_LLM_TIMEOUT")
    llm_concurrency: int = Field(2, validation_alias="PAPERBRIEF_LLM_CONCURRENCY")
    upload_dir: str = Field(
        str(PROJECT_ROOT / "var" / "uploads"), validation_alias="PAPERBRIEF_UPLOAD_DIR"
    )
    max_upload_mb: int = Field(20, validation_alias="PAPERBRIEF_MAX_UPLOAD_MB")
    max_pages: int = Field(60, validation_alias="PAPERBRIEF_MAX_PAGES")
    run_worker: bool = Field(False, validation_alias="PAPERBRIEF_RUN_WORKER")

    # Database: DATABASE_URL (tests) or the DB_* parts (deployed, direct TLS, verify-full).
    database_url: str | None = Field(None, validation_alias="DATABASE_URL")
    db_host: str | None = Field(None, validation_alias="DB_HOST")
    db_port: int = Field(25060, validation_alias="DB_PORT")
    db_name: str = Field(REQUIRED_DB_NAME, validation_alias="DB_NAME")
    db_user: str | None = Field(None, validation_alias="DB_USER")
    db_password: SecretStr | None = Field(None, validation_alias="DB_PASSWORD")
    db_sslmode: str = Field("verify-full", validation_alias="DB_SSLMODE")
    db_sslrootcert: str | None = Field(None, validation_alias="DB_SSLROOTCERT")
    db_schema: str = Field("paperbrief", validation_alias="DB_SCHEMA")

    # Web, auth, limits.
    secret_key: SecretStr = Field(SecretStr(""), validation_alias="PAPERBRIEF_SECRET_KEY")
    public_url: str = Field(
        "https://paperbrief.devnadeem.com", validation_alias="PAPERBRIEF_PUBLIC_URL"
    )
    google_client_id: str | None = Field(None, validation_alias="GOOGLE_CLIENT_ID")
    google_client_secret: SecretStr | None = Field(None, validation_alias="GOOGLE_CLIENT_SECRET")
    admin_emails: str = Field("", validation_alias="PAPERBRIEF_ADMIN_EMAILS")
    daily_limit: int = Field(2, validation_alias="PAPERBRIEF_DAILY_LIMIT")
    day_tz: str = Field("Asia/Bangkok", validation_alias="PAPERBRIEF_DAY_TZ")
    # Where copyright and takedown requests go. Set TAKEDOWN_EMAIL to change it. This default is
    # the only place the address is written down; pages and tests read it from settings.
    takedown_email: str = Field("paperbrief@devnadeem.com", validation_alias="TAKEDOWN_EMAIL")
    dev_login: bool = Field(False, validation_alias="PAPERBRIEF_DEV_LOGIN")
    cookie_secure: bool = Field(True, validation_alias="PAPERBRIEF_COOKIE_SECURE")
    status_file: str = Field(
        str(PROJECT_ROOT / "var" / "status.json"), validation_alias="PAPERBRIEF_STATUS_FILE"
    )

    @field_validator("public_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("day_tz")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        ZoneInfo(v)  # raises if unknown
        return v

    @property
    def admin_email_set(self) -> frozenset[str]:
        return frozenset(e.strip().lower() for e in self.admin_emails.split(",") if e.strip())

    @property
    def google_redirect_uri(self) -> str:
        """The one fixed redirect URI. Never derived from the incoming request."""
        return self.public_url + GOOGLE_CALLBACK_PATH

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.day_tz)

    def sqlalchemy_url(self) -> URL:
        """Build the DB URL. Postgres is only ever allowed to point at the `paperbrief` database."""
        if self.database_url:
            url = make_url(self.database_url)
        else:
            if not (self.db_host and self.db_user and self.db_password):
                raise RuntimeError("database is not configured (run scripts/deploy_env.sh)")
            query = {"sslmode": self.db_sslmode, "connect_timeout": "8"}
            if self.db_sslrootcert:
                query["sslrootcert"] = self.db_sslrootcert
            if self.db_schema:
                query["options"] = f"-c search_path={self.db_schema},public"
            url = URL.create(
                "postgresql+psycopg",
                username=self.db_user,
                password=self.db_password.get_secret_value(),
                host=self.db_host,
                port=self.db_port,
                database=self.db_name,
                query=query,
            )
        if url.get_backend_name() == "postgresql" and url.database != REQUIRED_DB_NAME:
            raise RuntimeError(f"refusing to connect: database must be '{REQUIRED_DB_NAME}'")
        return url

    @property
    def is_postgres(self) -> bool:
        try:
            return self.sqlalchemy_url().get_backend_name() == "postgresql"
        except RuntimeError:
            return False


@lru_cache
def get_settings() -> Settings:
    return Settings()
