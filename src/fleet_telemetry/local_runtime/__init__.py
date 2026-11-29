"""Local stand-ins for AWS managed integrations, invoking the real Lambda handlers.

`api_server`    ~ API Gateway HTTP API v2 -> `ingest_api.lambda_handler`
`stream_worker` ~ Kinesis event source mapping -> `twin_consumer.lambda_handler`,
                  Firehose (Kinesis -> S3 Bronze GZIP), S3 ObjectCreated -> `lakehouse_curator`.
S3 Silver -> ClickHouse loading is scheduled by Airflow, as in AWS.
Used by the Docker Compose stack against LocalStack (S3, Kinesis, DynamoDB, SQS).
"""

from dataclasses import dataclass


@dataclass
class LocalLambdaContext:
    """Minimal Lambda context object accepted by AWS Lambda Powertools decorators."""

    function_name: str
    memory_limit_in_mb: int = 512
    aws_request_id: str = "local"

    @property
    def invoked_function_arn(self) -> str:
        return f"arn:aws:lambda:local:000000000000:function:{self.function_name}"
