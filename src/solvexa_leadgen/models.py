"""Validated configuration models shared by the application."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class TargetConfig(BaseModel):
    """Search parameters for a lead-generation run."""

    niche: str
    country: str = "US"
    cities: list[str] = Field(default_factory=list)
    search_terms: list[str] = Field(default_factory=list)
    titles: list[str] = Field(default_factory=list)
    employee_range: tuple[int, int] = (5, 100)
    daily_lead_limit: int = Field(default=100, ge=1)


def load_targets(path: Path | str) -> TargetConfig:
    """Load and validate target-market settings from a YAML file."""
    with Path(path).open("r", encoding="utf-8") as file:
        raw_config = yaml.safe_load(file)
    return TargetConfig.model_validate(raw_config)
