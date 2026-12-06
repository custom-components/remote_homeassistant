"""quality_scale.yaml: every rule of the tier it claims is done or exempt, with a reason."""
from pathlib import Path

import yaml

TIERS = {
    "bronze": 20,  # rules, in the order of the file: Bronze, then Silver, Gold, Platinum
    "silver": 30,
    "gold": 51,
    "platinum": 54,
}


def test_rules_of_the_tier_reached_are_met():
    path = Path(__file__).parents[1] / "custom_components" / "remote_homeassistant" / "quality_scale.yaml"
    scale = yaml.safe_load(path.read_text())
    rules = list(scale["rules"].items())
    assert len(rules) == TIERS["platinum"]

    for name, rule in rules[: TIERS[scale["tier"]]]:
        status = rule if isinstance(rule, str) else rule["status"]
        assert status in ("done", "exempt"), f"{name} is {status}, below the {scale['tier']} tier"
        if status == "exempt":
            assert rule["comment"], f"{name} is exempt without a reason"
