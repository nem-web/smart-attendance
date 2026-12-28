from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "service_name",
    ["smart-attendance-ml", "smart-attendance-backend"],
)
def test_render_requires_ml_api_key(service_name):
    blueprint = yaml.safe_load(
        (REPO_ROOT / "render.yaml").read_text()
    )

    service = next(
        service for service in blueprint["services"]
        if service["name"] == service_name
    )

    keys = [
        env for env in service["envVars"]
        if env["key"] == "ML_API_KEY"
    ]

    assert len(keys) == 1
    assert keys[0]["sync"] is False
    assert "value" not in keys[0]


def test_env_example_contains_no_secret():
    env_file = REPO_ROOT / "server/ml-service/.env.example"

    assert "ML_API_KEY=" in env_file.read_text().splitlines()