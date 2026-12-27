"""Application settings, loaded from environment variables (and an optional .env file)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Storage -----------------------------------------------------------------------------
    data_dir: Path = Field(
        default=Path("data"), description="Root for the DB, uploads and temp files."
    )
    database_url: str | None = Field(
        default=None, description="SQLAlchemy URL. Defaults to a SQLite file inside DATA_DIR."
    )

    # --- Queue -------------------------------------------------------------------------------
    redis_url: str = "redis://localhost:6379/0"
    queue_name: str = "transcriptions"
    job_timeout_seconds: int = Field(default=3600, gt=0)
    job_max_retries: int = Field(
        default=3, ge=0, description="Retries on top of the first attempt."
    )

    # --- Upload limits -----------------------------------------------------------------------
    max_upload_mb: int = Field(default=500, gt=0)
    max_media_duration_seconds: int = Field(default=3 * 3600, gt=0)

    # --- Transcription -----------------------------------------------------------------------
    whisper_model: str = Field(
        default="small", description="faster-whisper model size or HF repo id."
    )
    whisper_model_dir: Path | None = Field(default=None, description="Model cache directory.")
    whisper_language: str = Field(
        default="en",
        description="Default language when an upload does not pick one: ISO code or 'auto'.",
    )
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: int = Field(default=0, ge=0, description="0 lets the runtime decide.")
    ffmpeg_timeout_seconds: int = Field(default=600, gt=0)

    # --- HTTP / logging ----------------------------------------------------------------------
    cors_origins: str = Field(
        default="http://localhost:5173",
        description="Comma-separated allowed origins (only needed for the Vite dev server).",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = Field(default=False, description="Emit JSON log lines instead of text.")

    @property
    def resolved_database_url(self) -> str:
        return self.database_url or f"sqlite:///{(self.data_dir / 'app.db').resolve()}"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
