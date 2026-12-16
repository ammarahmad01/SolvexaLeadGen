"""Application settings loaded from environment variables and an optional .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings. Safe local defaults keep development non-sending."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    database_path: Path = Path("data/solvexa.db")
    log_dir: Path = Path("logs")
    mock_apis: bool = True
    dry_run: bool = True

    sender_email: str = "info.solvexa@gmail.com"
    sender_name: str = "Solvexa"
    business_address: str = ""
    gmail_credentials_path: Path = Path("secrets/credentials.json")
    gmail_token_path: Path = Path("secrets/token.json")
    review_password: SecretStr | None = None
    alert_email: str | None = None

    google_places_api_key: SecretStr | None = None
    apollo_api_key: SecretStr | None = None
    hunter_api_key: SecretStr | None = None
    zerobounce_api_key: SecretStr | None = None
    pagespeed_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str | None = None

    daily_cap_days_1_14: int = Field(default=25, ge=1, le=50)
    daily_cap_days_15_21: int = Field(default=35, ge=1, le=50)
    daily_cap_day_22_onward: int = Field(default=45, ge=1, le=50)
    max_per_run: int = Field(default=15, ge=1, le=50)
    min_delay_seconds: int = Field(default=60, ge=0)
    max_delay_seconds: int = Field(default=180, ge=0)
    send_start_hour: int = Field(default=9, ge=0, le=23)
    send_end_hour: int = Field(default=16, ge=1, le=24)
    bounce_pause_rate: float = Field(default=0.05, gt=0, le=1)

    @model_validator(mode="after")
    def validate_send_settings(self) -> "Settings":
        """Reject contradictory or unsafe send settings."""
        if self.min_delay_seconds > self.max_delay_seconds:
            raise ValueError("MIN_DELAY_SECONDS cannot exceed MAX_DELAY_SECONDS")
        if self.send_start_hour >= self.send_end_hour:
            raise ValueError("SEND_START_HOUR must be earlier than SEND_END_HOUR")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached settings for the current process."""
    return Settings()
