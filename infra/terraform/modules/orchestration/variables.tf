variable "name_prefix" {
  type = string
}

variable "environment" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "private_subnet_id" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "instance_type" {
  type        = string
  default     = "t4g.large"
  description = "Airflow (LocalExecutor) + Postgres + Grafana on one Graviton host"
}

variable "root_volume_size_gb" {
  type    = number
  default = 50
}

variable "ops_bundle_path" {
  type        = string
  description = "dist/ops_bundle.tar.gz built by scripts/build_ops_bundle.sh"
}

variable "artifacts_bucket_id" {
  type = string
}

variable "artifacts_bucket_arn" {
  type = string
}

variable "lakehouse_bucket_name" {
  type = string
}

variable "clickhouse_private_ip" {
  type = string
}

variable "clickhouse_database" {
  type        = string
  description = "Target ClickHouse database/schema (e.g. fleet_analytics_dev in dev, fleet_analytics in prod)"
}

variable "clickhouse_password_ssm_parameter" {
  type = string
}

variable "fleet_ingest_schedule" {
  type    = string
  default = "*/15 * * * *"
}

variable "fleet_transform_schedule" {
  type    = string
  default = "*/15 * * * *"
}

variable "log_level" {
  type    = string
  default = "INFO"
}
