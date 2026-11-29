module "platform" {
  source = "../../modules/platform"

  environment                              = var.environment
  aws_region                               = var.aws_region
  vpc_cidr                                 = var.vpc_cidr
  az_count                                 = var.az_count
  kinesis_stream_mode                      = var.kinesis_stream_mode
  kinesis_retention_hours                  = var.kinesis_retention_hours
  create_clickhouse_instance               = var.create_clickhouse_instance
  clickhouse_database                      = var.clickhouse_database
  clickhouse_additional_databases          = var.clickhouse_additional_databases
  clickhouse_additional_allowed_cidrs      = var.clickhouse_additional_allowed_cidrs
  shared_clickhouse_host                   = var.shared_clickhouse_host
  shared_clickhouse_password_ssm_parameter = var.shared_clickhouse_password_ssm_parameter
  clickhouse_instance_type                 = var.clickhouse_instance_type
  clickhouse_ebs_volume_size_gb            = var.clickhouse_ebs_volume_size_gb
  lambda_package_path                      = var.lambda_package_path
  ops_bundle_path                          = var.ops_bundle_path
  ops_instance_type                        = var.ops_instance_type
  fleet_ingest_schedule                    = var.fleet_ingest_schedule
  fleet_transform_schedule                 = var.fleet_transform_schedule
  log_retention_days                       = var.log_retention_days
  alert_email                              = var.alert_email
}
