variable "name_prefix" {
  type = string
}

variable "kinesis_stream_name" {
  type = string
}

variable "dlq_name" {
  type = string
}

variable "ingest_function_name" {
  type = string
}

variable "twin_consumer_function_name" {
  type = string
}

variable "curator_function_name" {
  type = string
}

variable "curator_dlq_name" {
  type = string
}

variable "ec2_instance_ids" {
  type        = map(string)
  default     = {}
  description = "EC2 hosts to watch for failed status checks (name => instance id)"
}

variable "alert_email" {
  type    = string
  default = ""
}

resource "aws_sns_topic" "alerts" {
  name = "${var.name_prefix}-ops-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# SLI 1: Streaming Freshness (Kinesis Iterator Age > 60s)
resource "aws_cloudwatch_metric_alarm" "kinesis_lag" {
  alarm_name          = "${var.name_prefix}-kinesis-iterator-lag"
  alarm_description   = "Kinesis consumer lag exceeded 60s freshness SLO"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "GetRecords.IteratorAgeMilliseconds"
  namespace           = "AWS/Kinesis"
  period              = 60
  statistic           = "Maximum"
  threshold           = 60000
  dimensions          = { StreamName = var.kinesis_stream_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# SLI 2: Zero Silent Data Loss (Any message landing in SQS DLQ pages on-call)
resource "aws_cloudwatch_metric_alarm" "dlq_depth" {
  alarm_name          = "${var.name_prefix}-dlq-non-empty"
  alarm_description   = "Poison pills or exhausted retries detected in SQS DLQ"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "ApproximateNumberOfMessagesVisible"
  namespace           = "AWS/SQS"
  period              = 60
  statistic           = "Maximum"
  threshold           = 0
  dimensions          = { QueueName = var.dlq_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# SLI 3: Twin Consumer Lambda Errors
resource "aws_cloudwatch_metric_alarm" "twin_errors" {
  alarm_name          = "${var.name_prefix}-twin-consumer-errors"
  alarm_description   = "Device-twin Kinesis consumer Lambda threw unhandled exceptions"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "Errors"
  namespace           = "AWS/Lambda"
  period              = 60
  statistic           = "Sum"
  threshold           = 3
  dimensions          = { FunctionName = var.twin_consumer_function_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# SLI 4: Ingest API Lambda errors (5xx to producers)
resource "aws_cloudwatch_metric_alarm" "ingest_errors" {
  alarm_name          = "${var.name_prefix}-ingest-api-errors"
  alarm_description   = "Ingestion API Lambda threw unhandled exceptions"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "Errors"
  namespace           = "AWS/Lambda"
  period              = 60
  statistic           = "Sum"
  threshold           = 3
  dimensions          = { FunctionName = var.ingest_function_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# SLI 5: Lakehouse freshness — curator failures stall Bronze -> Silver -> ClickHouse
resource "aws_cloudwatch_metric_alarm" "curator_errors" {
  alarm_name          = "${var.name_prefix}-lakehouse-curator-errors"
  alarm_description   = "Bronze -> Silver curator Lambda is failing"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "Errors"
  namespace           = "AWS/Lambda"
  period              = 300
  statistic           = "Sum"
  threshold           = 0
  dimensions          = { FunctionName = var.curator_function_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "curator_dlq_depth" {
  alarm_name          = "${var.name_prefix}-curator-dlq-non-empty"
  alarm_description   = "Bronze objects exhausted curator retries (re-curate with fleet-curate --source s3)"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "ApproximateNumberOfMessagesVisible"
  namespace           = "AWS/SQS"
  period              = 60
  statistic           = "Maximum"
  threshold           = 0
  dimensions          = { QueueName = var.curator_dlq_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# SLI 6: self-hosted EC2 (ClickHouse, Airflow/Grafana ops host) instance or system check failures
resource "aws_cloudwatch_metric_alarm" "ec2_status" {
  for_each            = var.ec2_instance_ids
  alarm_name          = "${var.name_prefix}-${each.key}-status-check-failed"
  alarm_description   = "${each.key} EC2 host failed its status checks"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "StatusCheckFailed"
  namespace           = "AWS/EC2"
  period              = 60
  statistic           = "Maximum"
  threshold           = 0
  dimensions          = { InstanceId = each.value }
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

output "sns_topic_arn" {
  value = aws_sns_topic.alerts.arn
}
