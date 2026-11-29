from __future__ import annotations

import re
from pathlib import Path

import pytest

from fleet_telemetry.config import Settings

REPO_ROOT = Path(__file__).parents[2]


def test_env_example_documents_every_setting() -> None:
    """Test that ``.env.example`` defines every application setting."""
    example_keys = {
        line.split("=", 1)[0].strip()
        for line in (REPO_ROOT / ".env.example").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }
    settings_keys = {name.upper() for name in Settings.model_fields}
    assert settings_keys <= example_keys, f"missing from .env.example: {sorted(settings_keys - example_keys)}"


def _env_example_keys() -> set[str]:
    """Read the variable names defined in ``.env.example``.

    Returns:
        The variable names, ignoring comments and blank lines.
    """
    return {
        line.split("=", 1)[0].strip()
        for line in (REPO_ROOT / ".env.example").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }


@pytest.mark.parametrize("compose_file", ["docker-compose.yml", "compose.ops.yml"])
def test_env_example_defines_every_compose_variable(compose_file: str) -> None:
    """Test that a compose file has no inline defaults and every variable it requires is in ``.env.example``.

    Args:
        compose_file: Compose file under ``docker/``.
    """
    compose = "\n".join(
        line for line in (REPO_ROOT / "docker" / compose_file).read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    assert ":-" not in compose, "compose must not carry inline defaults; put values in .env"
    referenced = set(re.findall(r"\$\{([A-Z0-9_]+):?\?\}", compose))
    assert referenced, f"expected ${{VAR:?}} references in {compose_file}"
    missing = referenced - _env_example_keys()
    assert not missing, f"{compose_file} needs these in .env.example: {sorted(missing)}"


def test_env_example_parses_and_secrets_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that ``.env.example`` loads, ``${VAR}`` references expand and secrets are masked in ``repr``."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(_env_file=REPO_ROOT / ".env.example")
    assert settings.hsl_mqtt_topic == "/hfp/v2/journey/ongoing/vp/#"
    assert settings.aws_endpoint_url == "http://localhost:4566"
    assert settings.sqs_dlq_url == "http://localhost:4566/000000000000/fleet-telemetry-dlq"
    assert settings.ingest_api_url == "http://localhost:8000"
    assert "fleet_local_dev" not in repr(settings)
    assert settings.clickhouse_password.get_secret_value() == "fleet_local_dev"


def test_process_env_overrides_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Test that process environment variables take precedence over the ``.env`` file."""
    env_file = tmp_path / ".env"
    env_file.write_text("LOG_LEVEL=DEBUG\nCLICKHOUSE_HOST=from-file\n")
    monkeypatch.setenv("CLICKHOUSE_HOST", "from-env")
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    settings = Settings(_env_file=env_file)
    assert settings.clickhouse_host == "from-env"
    assert settings.log_level == "DEBUG"


def test_aws_client_uses_static_keys_only_when_both_are_set() -> None:
    """Test that static AWS keys are used only when both the key id and the secret are set."""
    local = Settings(aws_endpoint_url="http://localhost:4566", aws_access_key_id="test", aws_secret_access_key="test")
    kwargs = local._aws_kwargs()
    assert kwargs["endpoint_url"] == "http://localhost:4566"
    assert kwargs["aws_access_key_id"] == "test" and kwargs["aws_secret_access_key"] == "test"

    real_aws = Settings(aws_access_key_id="AKIA-only-half")
    assert "aws_access_key_id" not in real_aws._aws_kwargs()

    client = local.aws_client("s3")
    assert client.meta.endpoint_url == "http://localhost:4566"
    assert client.meta.region_name == "eu-west-1"
