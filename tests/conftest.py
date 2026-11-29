from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

import boto3
import pytest
from moto import mock_aws

from fleet_telemetry.config import Settings, get_settings
from fleet_telemetry.lambdas import ingest_api, lakehouse_curator, twin_consumer

Settings.model_config["env_file"] = None

REGION: Final = "eu-west-1"
STREAM = "fleet-telemetry-stream"
TABLE = "fleet_device_twin"
BUCKET = "fleet-telemetry-lakehouse"


@dataclass
class DummyLambdaContext:
    function_name: str = "test-fn"
    memory_limit_in_mb: int = 256
    invoked_function_arn: str = "arn:aws:lambda:eu-west-1:000000000000:function:test-fn"
    aws_request_id: str = "req-12345"


@dataclass
class AwsEnv:
    dlq_url: str
    kinesis: object
    s3: object
    sqs: object


def create_twin_table(ddb: object) -> None:
    """Create the device twin table with its operator GSI in mocked DynamoDB.

    Args:
        ddb: boto3 DynamoDB resource backed by moto.
    """
    ddb.create_table(  # type: ignore[attr-defined]
        TableName=TABLE,
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def lambda_ctx() -> DummyLambdaContext:
    """Provide a minimal Lambda context.

    Returns:
        A dummy context object.
    """
    return DummyLambdaContext()


@pytest.fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[AwsEnv]:
    """Kinesis stream, DynamoDB twin table, SQS DLQ and lakehouse bucket inside moto."""
    for key, value in {
        "AWS_REGION": REGION,
        "AWS_DEFAULT_REGION": REGION,
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "KINESIS_STREAM_NAME": STREAM,
        "DYNAMODB_TABLE_NAME": TABLE,
        "S3_LAKEHOUSE_BUCKET": BUCKET,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)

    with mock_aws():
        kinesis = boto3.client("kinesis", region_name=REGION)
        kinesis.create_stream(StreamName=STREAM, ShardCount=2)
        create_twin_table(boto3.client("dynamodb", region_name=REGION))
        sqs = boto3.client("sqs", region_name=REGION)
        dlq_url = str(sqs.create_queue(QueueName="fleet-telemetry-dlq")["QueueUrl"])
        monkeypatch.setenv("SQS_DLQ_URL", dlq_url)
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})

        get_settings.cache_clear()
        ingest_api.reset_clients()
        twin_consumer.reset_clients()
        lakehouse_curator.reset_clients()
        yield AwsEnv(dlq_url=dlq_url, kinesis=kinesis, s3=s3, sqs=sqs)

    get_settings.cache_clear()
    ingest_api.reset_clients()
    twin_consumer.reset_clients()
    lakehouse_curator.reset_clients()


def clickhouse_required() -> bool:
    """Check whether ClickHouse tests must run instead of being skipped.

    Returns:
        ``True`` when ``REQUIRE_CLICKHOUSE=1`` (set in CI).
    """
    return os.environ.get("REQUIRE_CLICKHOUSE") == "1"
