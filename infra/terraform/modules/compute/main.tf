variable "name_prefix" {
  type = string
}

variable "lambda_package_path" {
  type = string
}

variable "kinesis_stream_name" {
  type = string
}

variable "kinesis_stream_arn" {
  type = string
}

variable "dynamodb_table_name" {
  type = string
}

variable "dynamodb_table_arn" {
  type = string
}

variable "dlq_url" {
  type = string
}

variable "dlq_arn" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "lakehouse_bucket_id" {
  type = string
}

variable "lakehouse_bucket_arn" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 30
}

data "aws_caller_identity" "current" {}

locals {
  lambda_runtime = "python3.12"
  lambda_arch    = ["arm64"]
  bundle_key     = "lambda/fleet-telemetry-${filemd5(var.lambda_package_path)}.zip"
}

# ---- Lambda deployment artifacts (S3 upload: the pyarrow bundle exceeds the 50 MB direct limit) ----
resource "aws_s3_bucket" "artifacts" {
  bucket_prefix = "${var.name_prefix}-artifacts-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_object" "lambda_bundle" {
  bucket = aws_s3_bucket.artifacts.id
  key    = local.bundle_key
  source = var.lambda_package_path
  etag   = filemd5(var.lambda_package_path)
}

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = toset(["ingest-api", "twin-consumer", "lakehouse-curator"])
  name              = "/aws/lambda/${var.name_prefix}-${each.key}"
  retention_in_days = var.log_retention_days
}

# ---- Ingestion & Read API Lambda ----
resource "aws_iam_role" "ingest_api" {
  name = "${var.name_prefix}-ingest-api-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ingest_logs" {
  role       = aws_iam_role.ingest_api.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "ingest_xray" {
  role       = aws_iam_role.ingest_api.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "ingest_api" {
  name = "${var.name_prefix}-ingest-api-policy"
  role = aws_iam_role.ingest_api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["kinesis:PutRecord", "kinesis:PutRecords"]
        Resource = var.kinesis_stream_arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = [var.dynamodb_table_arn, "${var.dynamodb_table_arn}/index/GSI1"]
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "ingest_api" {
  function_name    = "${var.name_prefix}-ingest-api"
  role             = aws_iam_role.ingest_api.arn
  handler          = "fleet_telemetry.lambdas.ingest_api.lambda_handler"
  runtime          = local.lambda_runtime
  architectures    = local.lambda_arch
  memory_size      = 512
  timeout          = 15
  s3_bucket        = aws_s3_object.lambda_bundle.bucket
  s3_key           = aws_s3_object.lambda_bundle.key
  source_code_hash = filebase64sha256(var.lambda_package_path)
  depends_on       = [aws_cloudwatch_log_group.lambda]

  tracing_config {
    mode = "Active"
  }

  environment {
    variables = {
      KINESIS_STREAM_NAME  = var.kinesis_stream_name
      DYNAMODB_TABLE_NAME  = var.dynamodb_table_name
      POWERTOOLS_LOG_LEVEL = "INFO"
    }
  }
}

# ---- Device-Twin Kinesis Consumer Lambda ----
resource "aws_iam_role" "twin_consumer" {
  name = "${var.name_prefix}-twin-consumer-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "twin_logs" {
  role       = aws_iam_role.twin_consumer.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "twin_xray" {
  role       = aws_iam_role.twin_consumer.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "twin_consumer" {
  name = "${var.name_prefix}-twin-consumer-policy"
  role = aws_iam_role.twin_consumer.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["kinesis:DescribeStream", "kinesis:DescribeStreamSummary", "kinesis:GetRecords", "kinesis:GetShardIterator", "kinesis:ListShards"]
        Resource = var.kinesis_stream_arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
        Resource = var.dynamodb_table_arn
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = var.dlq_arn
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "twin_consumer" {
  function_name    = "${var.name_prefix}-twin-consumer"
  role             = aws_iam_role.twin_consumer.arn
  handler          = "fleet_telemetry.lambdas.twin_consumer.lambda_handler"
  runtime          = local.lambda_runtime
  architectures    = local.lambda_arch
  memory_size      = 512
  timeout          = 30
  s3_bucket        = aws_s3_object.lambda_bundle.bucket
  s3_key           = aws_s3_object.lambda_bundle.key
  source_code_hash = filebase64sha256(var.lambda_package_path)
  depends_on       = [aws_cloudwatch_log_group.lambda]

  tracing_config {
    mode = "Active"
  }

  environment {
    variables = {
      DYNAMODB_TABLE_NAME  = var.dynamodb_table_name
      SQS_DLQ_URL          = var.dlq_url
      POWERTOOLS_LOG_LEVEL = "INFO"
    }
  }
}

resource "aws_lambda_event_source_mapping" "kinesis_to_twin" {
  event_source_arn                   = var.kinesis_stream_arn
  function_name                      = aws_lambda_function.twin_consumer.arn
  starting_position                  = "LATEST"
  batch_size                         = 100
  maximum_batching_window_in_seconds = 2
  bisect_batch_on_function_error     = true
  maximum_retry_attempts             = 3
  function_response_types            = ["ReportBatchItemFailures"]

  destination_config {
    on_failure {
      destination_arn = var.dlq_arn
    }
  }
}

# ---- Lakehouse Curator Lambda (S3 Bronze ObjectCreated -> Silver + Quarantine Parquet) ----
resource "aws_sqs_queue" "curator_dlq" {
  name                      = "${var.name_prefix}-curator-dlq"
  message_retention_seconds = 1209600 # 14 days
  kms_master_key_id         = var.kms_key_arn
}

resource "aws_iam_role" "curator" {
  name = "${var.name_prefix}-lakehouse-curator-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "curator_logs" {
  role       = aws_iam_role.curator.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "curator_xray" {
  role       = aws_iam_role.curator.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "curator" {
  name = "${var.name_prefix}-lakehouse-curator-policy"
  role = aws_iam_role.curator.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.lakehouse_bucket_arn}/bronze/*"
      },
      {
        Effect = "Allow"
        Action = ["s3:PutObject"]
        Resource = [
          "${var.lakehouse_bucket_arn}/silver/*",
          "${var.lakehouse_bucket_arn}/quarantine/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = aws_sqs_queue.curator_dlq.arn
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "curator" {
  function_name    = "${var.name_prefix}-lakehouse-curator"
  role             = aws_iam_role.curator.arn
  handler          = "fleet_telemetry.lambdas.lakehouse_curator.lambda_handler"
  runtime          = local.lambda_runtime
  architectures    = local.lambda_arch
  memory_size      = 1024
  timeout          = 120
  s3_bucket        = aws_s3_object.lambda_bundle.bucket
  s3_key           = aws_s3_object.lambda_bundle.key
  source_code_hash = filebase64sha256(var.lambda_package_path)
  depends_on       = [aws_cloudwatch_log_group.lambda]

  tracing_config {
    mode = "Active"
  }

  environment {
    variables = {
      POWERTOOLS_LOG_LEVEL = "INFO"
    }
  }
}

resource "aws_lambda_function_event_invoke_config" "curator" {
  function_name                = aws_lambda_function.curator.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = aws_sqs_queue.curator_dlq.arn
    }
  }
}

resource "aws_lambda_permission" "s3_invoke_curator" {
  statement_id   = "AllowS3BronzeNotifications"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.curator.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = var.lakehouse_bucket_arn
  source_account = data.aws_caller_identity.current.account_id
}

resource "aws_s3_bucket_notification" "bronze_created" {
  bucket = var.lakehouse_bucket_id

  lambda_function {
    lambda_function_arn = aws_lambda_function.curator.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "bronze/hsl_hfp/"
    filter_suffix       = ".jsonl.gz"
  }

  depends_on = [aws_lambda_permission.s3_invoke_curator]
}

# ---- API Gateway HTTP API v2 ----
resource "aws_apigatewayv2_api" "http" {
  name          = "${var.name_prefix}-http-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "ingest" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.ingest_api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "routes" {
  for_each = toset([
    "GET /v1/health",
    "POST /v1/telemetry",
    "POST /v1/telemetry/batch",
    "GET /v1/vehicles/{vehicle_id}/twin",
    "GET /v1/fleets/{operator_id}/vehicles",
  ])
  api_id    = aws_apigatewayv2_api.http.id
  route_key = each.key
  target    = "integrations/${aws_apigatewayv2_integration.ingest.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_burst_limit = 500
    throttling_rate_limit  = 250
  }
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.ingest_api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}

output "api_endpoint" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

output "ingest_function_name" {
  value = aws_lambda_function.ingest_api.function_name
}

output "twin_consumer_function_name" {
  value = aws_lambda_function.twin_consumer.function_name
}

output "curator_function_name" {
  value = aws_lambda_function.curator.function_name
}

output "curator_dlq_name" {
  value = aws_sqs_queue.curator_dlq.name
}

output "artifacts_bucket_id" {
  value = aws_s3_bucket.artifacts.id
}

output "artifacts_bucket_arn" {
  value = aws_s3_bucket.artifacts.arn
}
