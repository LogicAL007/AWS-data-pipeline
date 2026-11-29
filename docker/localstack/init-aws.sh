#!/usr/bin/env bash
# LocalStack ready-hook: creates the AWS resources the stack expects. Names come from the
# container environment (repo .env -> docker-compose.yml); there are no defaults here.
set -euo pipefail

BUCKET="${S3_LAKEHOUSE_BUCKET:?}"
STREAM="${KINESIS_STREAM_NAME:?}"
TABLE="${DYNAMODB_TABLE_NAME:?}"
DLQ="${SQS_DLQ_NAME:?}"

echo "Bootstrapping LocalStack resources: s3://$BUCKET, kinesis/$STREAM, dynamodb/$TABLE, sqs/$DLQ"

awslocal s3 mb "s3://$BUCKET" || true

awslocal kinesis create-stream --stream-name "$STREAM" --shard-count 2 || true
awslocal kinesis wait stream-exists --stream-name "$STREAM"

awslocal sqs create-queue --queue-name "$DLQ" || true

awslocal dynamodb create-table \
  --table-name "$TABLE" \
  --attribute-definitions \
    AttributeName=PK,AttributeType=S \
    AttributeName=SK,AttributeType=S \
    AttributeName=GSI1PK,AttributeType=S \
    AttributeName=GSI1SK,AttributeType=S \
  --key-schema \
    AttributeName=PK,KeyType=HASH \
    AttributeName=SK,KeyType=RANGE \
  --global-secondary-indexes '[
    {
      "IndexName": "GSI1",
      "KeySchema": [
        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
        {"AttributeName": "GSI1SK", "KeyType": "RANGE"}
      ],
      "Projection": {"ProjectionType": "ALL"}
    }
  ]' \
  --billing-mode PAY_PER_REQUEST || true

awslocal dynamodb update-time-to-live --table-name "$TABLE" \
  --time-to-live-specification "Enabled=true,AttributeName=ttl_epoch" || true

echo "LocalStack bootstrap complete."
