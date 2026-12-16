from pathlib import Path

import pytest
from pydantic import ValidationError

from solvexa_leadgen.config import Settings
from solvexa_leadgen.models import TargetConfig, load_targets


def test_settings_are_safe_by_default() -> None:
    settings = Settings(_env_file=None)

    assert settings.mock_apis is True
    assert settings.dry_run is True
    assert settings.daily_cap_days_1_14 == 25
    assert settings.daily_cap_days_15_21 == 35
    assert settings.daily_cap_day_22_onward == 45
    assert settings.business_address == ""


def test_daily_cap_cannot_exceed_hard_limit() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, daily_cap_day_22_onward=51)


def test_delay_range_must_be_ordered() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, min_delay_seconds=181, max_delay_seconds=180)


def test_load_targets_from_yaml(tmp_path: Path) -> None:
    target_file = tmp_path / "targets.yaml"
    target_file.write_text(
        """
niche: real estate
country: US
cities: ["Austin, TX"]
search_terms: [brokerage]
titles: [Owner]
employee_range: [5, 100]
daily_lead_limit: 100
""",
        encoding="utf-8",
    )

    targets = load_targets(target_file)

    assert isinstance(targets, TargetConfig)
    assert targets.niche == "real estate"
    assert targets.cities == ["Austin, TX"]
    assert targets.employee_range == (5, 100)
    assert targets.daily_lead_limit == 100


def test_target_employee_range_must_have_two_values() -> None:
    with pytest.raises(ValidationError):
        TargetConfig(niche="real estate", employee_range=(5, 10, 20))
