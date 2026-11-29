from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Runtime configuration shared across the bridge, Lambdas, lakehouse CLIs and Airflow tasks."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = Field(default="local")
    log_level: LogLevel = Field(default="INFO")

    aws_region: str = Field(default="eu-west-1")
    aws_endpoint_url: str | None = Field(default=None)
    aws_access_key_id: str | None = Field(default=None)
    aws_secret_access_key: SecretStr | None = Field(default=None)
    kinesis_stream_name: str = Field(default="fleet-telemetry-stream")
    dynamodb_table_name: str = Field(default="fleet_device_twin")
    s3_lakehouse_bucket: str = Field(default="fleet-telemetry-lakehouse")
    sqs_dlq_url: str | None = Field(default=None)

    ingest_api_url: str = Field(default="http://localhost:8000")

    hsl_mqtt_host: str = Field(default="mqtt.hsl.fi")
    hsl_mqtt_port: int = Field(default=8883)
    hsl_mqtt_topic: str = Field(default="/hfp/v2/journey/ongoing/vp/#")

    clickhouse_host: str = Field(default="localhost")
    clickhouse_port: int = Field(default=8123)
    clickhouse_user: str = Field(default="fleet_admin")
    clickhouse_password: SecretStr = Field(default=SecretStr("fleet_local_dev"))
    clickhouse_database: str = Field(default="fleet_analytics_dev")
    clickhouse_s3_endpoint: str | None = Field(default=None)
    clickhouse_s3_access_key: str | None = Field(default=None)
    clickhouse_s3_secret_key: SecretStr | None = Field(default=None)

    local_lakehouse_dir: Path = Field(default=Path("data/lakehouse"))

    def _aws_kwargs(self) -> dict[str, Any]:
        """Build the keyword arguments shared by every boto3 client.

        Static keys are passed only when both the key id and the secret are set; otherwise boto3
        falls back to its default credential chain.

        Returns:
            ``region_name``, ``endpoint_url`` and, if both are set, the static access keys.
        """
        kwargs: dict[str, Any] = {"region_name": self.aws_region, "endpoint_url": self.aws_endpoint_url}
        secret = self.aws_secret_access_key.get_secret_value() if self.aws_secret_access_key else ""
        if self.aws_access_key_id and secret:
            kwargs["aws_access_key_id"] = self.aws_access_key_id
            kwargs["aws_secret_access_key"] = secret
        return kwargs

    def aws_client(self, service_name: str) -> Any:
        """boto3 client honouring region, endpoint (LocalStack) and optional static keys.

        boto3 never reads `.env` itself, so every host-side client is built through here.
        """
        import boto3

        return boto3.client(service_name, **self._aws_kwargs())  # type: ignore[call-overload]

    def aws_resource(self, service_name: str) -> Any:
        """boto3 resource counterpart of `aws_client`."""
        import boto3

        return boto3.resource(service_name, **self._aws_kwargs())  # type: ignore[call-overload]

    @field_validator(
        "aws_endpoint_url", "aws_access_key_id", "sqs_dlq_url",
        "clickhouse_s3_endpoint", "clickhouse_s3_access_key", mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        """`VAR=` in an env file means "not set" (e.g. AWS_ENDPOINT_URL= on the AWS ops host)."""
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def clickhouse_s3_secret(self) -> str | None:
        """Return the S3 secret key ClickHouse uses for the lakehouse bucket.

        Returns:
            The secret as plain text, or ``None`` when it is unset or empty.
        """
        value = self.clickhouse_s3_secret_key.get_secret_value() if self.clickhouse_s3_secret_key else ""
        return value or None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings()


def configure_logging(settings: Settings | None = None) -> None:
    """Configure root logging for CLIs from `LOG_LEVEL`."""
    level = (settings or get_settings()).log_level
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
