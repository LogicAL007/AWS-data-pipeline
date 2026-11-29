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

variable "create_clickhouse_instance" {
  type        = bool
  default     = true
  description = "Provision a ClickHouse EC2 instance in this environment. Set false in dev to share prod's instance via an isolated schema (e.g. fleet_analytics_dev)."
}

variable "clickhouse_database" {
  type        = string
  default     = "fleet_analytics"
  description = "ClickHouse database/schema for this environment (e.g. fleet_analytics_dev in dev, fleet_analytics in prod)."
}

variable "clickhouse_additional_databases" {
  type        = list(string)
  default     = []
  description = "Additional ClickHouse schemas to bootstrap on this instance (e.g. [\"fleet_analytics_dev\"] on prod's shared host)."
}

variable "clickhouse_additional_allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "Additional private VPC CIDRs allowed to reach this ClickHouse host (e.g. dev VPC CIDR)."
}

variable "shared_clickhouse_host" {
  type        = string
  default     = ""
  description = "Private IP/hostname of the shared ClickHouse instance when create_clickhouse_instance = false."
}

variable "shared_clickhouse_password_ssm_parameter" {
  type        = string
  default     = ""
  description = "SSM Parameter Store path for the shared ClickHouse password when create_clickhouse_instance = false."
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
  default     = "*/15 * * * *"
  description = "Cron for the Airflow S3 Silver -> ClickHouse ingestion DAG"
}

variable "fleet_transform_schedule" {
  type        = string
  default     = "*/15 * * * *"
  description = "Cron for the Airflow dbt transform DAG (skips itself when no new files were loaded)"
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "alert_email" {
  type    = string
  default = ""
}
