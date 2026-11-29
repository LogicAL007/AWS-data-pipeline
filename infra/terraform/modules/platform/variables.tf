variable "environment" {
  type        = string
  description = "Environment name (dev, prod). Used in every resource name."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}$", var.environment))
    error_message = "environment must be lowercase alphanumeric/hyphen, 2-16 chars."
  }
}

variable "aws_region" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "az_count" {
  type    = number
  default = 2
}

variable "kinesis_stream_mode" {
  type    = string
  default = "ON_DEMAND"
}

variable "kinesis_retention_hours" {
  type    = number
  default = 48
}

variable "clickhouse_instance_type" {
  type    = string
  default = "m7g.large"
}

variable "clickhouse_ebs_volume_size_gb" {
  type    = number
  default = 100
}

variable "lambda_package_path" {
  type        = string
  description = "Path to the Lambda bundle built by `make lambda-bundle`."
}

variable "ops_bundle_path" {
  type        = string
  description = "Ops host bundle built by scripts/build_ops_bundle.sh (Airflow DAGs, dbt, Grafana)."
}

variable "ops_instance_type" {
  type    = string
  default = "t4g.large"
}

variable "fleet_ingest_schedule" {
  type        = string
  default     = "*/5 * * * *"
  description = "Cron for the Airflow S3 Silver -> ClickHouse ingestion DAG"
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "alert_email" {
  type    = string
  default = ""
}
