variable "environment" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "az_count" {
  type = number
}

variable "kinesis_stream_mode" {
  type = string
}

variable "kinesis_retention_hours" {
  type = number
}

variable "create_clickhouse_instance" {
  type    = bool
  default = false
}

variable "clickhouse_database" {
  type = string
}

variable "clickhouse_additional_databases" {
  type    = list(string)
  default = []
}

variable "clickhouse_additional_allowed_cidrs" {
  type    = list(string)
  default = []
}

variable "shared_clickhouse_host" {
  type        = string
  default     = ""
  description = "Private IP/hostname of the shared ClickHouse instance (prod output `clickhouse_private_ip`)."
}

variable "shared_clickhouse_password_ssm_parameter" {
  type        = string
  default     = ""
  description = "SSM Parameter Store path for the shared ClickHouse admin password."
}

variable "clickhouse_instance_type" {
  type    = string
  default = "m7g.large"
}

variable "clickhouse_ebs_volume_size_gb" {
  type    = number
  default = 100
}

variable "log_retention_days" {
  type = number
}

variable "ops_instance_type" {
  type = string
}

variable "fleet_ingest_schedule" {
  type = string
}

variable "fleet_transform_schedule" {
  type = string
}

variable "ops_bundle_path" {
  type        = string
  default     = "../../../../dist/ops_bundle.tar.gz"
  description = "Built by `make ops-bundle`."
}

variable "lambda_package_path" {
  type        = string
  default     = "../../../../dist/lambda_bundle.zip"
  description = "Built by `make lambda-bundle`."
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "On-call email for CloudWatch alarms (TF_VAR_alert_email in CI)."
}
