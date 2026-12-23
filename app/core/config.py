from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, SecretStr
from typing import Literal


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Warehouse AI Backend"
    log_level: str = "INFO"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.8-flash"
    ai_timeout_seconds: float = Field(default=120, gt=0, le=600)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    ai_max_output_tokens: int = Field(default=8192, ge=1, le=65536)
    gemini_thinking_level: Literal['LOW', 'MEDIUM', 'HIGH'] | None = None
    max_image_size_mb: int = Field(default=10, ge=1, le=100)
    max_images_per_request: int = Field(default=5, ge=1, le=30)
    max_request_size_mb: int = Field(default=55, ge=1, le=200)
    max_image_dimension: int = Field(default=12000, ge=1, le=30000)
    max_total_pixels: int = Field(default=80_000_000, ge=1, le=300_000_000)
    processed_max_dimension: int = Field(default=4096, ge=256, le=12000)
    thumbnail_max_dimension: int = Field(default=512, ge=64, le=2048)
    image_jpeg_quality: int = Field(default=92, ge=1, le=100)
    job_max_concurrent: int = Field(default=2, ge=1, le=8)
    job_max_jobs: int = Field(default=20, ge=1, le=200)
    job_ttl_seconds: int = Field(default=900, ge=1, le=86400)
    job_rate_limit: int = Field(default=20, ge=1, le=1000)
    job_rate_window_seconds: int = Field(default=60, ge=1, le=86400)
    cors_origins: list[str] = [
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:5174", "http://127.0.0.1:5174",
        "http://localhost:8080", "http://127.0.0.1:8080",
        "https://localhost:8080", "https://127.0.0.1:8080",
    ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
