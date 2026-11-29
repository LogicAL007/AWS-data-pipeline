# Composition root: wires every platform module together. Environments (dev, prod) call this
# module with their own sizing variables, so the topology is identical across environments.

locals {
  name_prefix             = "fleet-${var.environment}"
  azs                     = slice(data.aws_availability_zones.available.names, 0, var.az_count)
  clickhouse_host         = var.create_clickhouse_instance ? module.clickhouse[0].private_ip : var.shared_clickhouse_host
  clickhouse_password_ssm = var.create_clickhouse_instance ? module.clickhouse[0].admin_password_ssm_parameter : var.shared_clickhouse_password_ssm_parameter
  ec2_instance_ids = merge(
    { ops = module.orchestration.instance_id },
    var.create_clickhouse_instance ? { clickhouse = module.clickhouse[0].instance_id } : {},
  )
}

data "aws_availability_zones" "available" {
  state = "available"
}

module "network" {
  source      = "../network"
  name_prefix = local.name_prefix
  aws_region  = var.aws_region
  vpc_cidr    = var.vpc_cidr
  azs         = local.azs
}

module "streaming" {
  source          = "../streaming"
  name_prefix     = local.name_prefix
  stream_mode     = var.kinesis_stream_mode
  retention_hours = var.kinesis_retention_hours
}

module "dynamodb" {
  source      = "../dynamodb"
  name_prefix = local.name_prefix
  kms_key_arn = module.streaming.kms_key_arn
}

module "compute" {
  source               = "../compute"
  name_prefix          = local.name_prefix
  lambda_package_path  = var.lambda_package_path
  kinesis_stream_name  = module.streaming.kinesis_stream_name
  kinesis_stream_arn   = module.streaming.kinesis_stream_arn
  dynamodb_table_name  = module.dynamodb.table_name
  dynamodb_table_arn   = module.dynamodb.table_arn
  dlq_url              = module.streaming.dlq_url
  dlq_arn              = module.streaming.dlq_arn
  kms_key_arn          = module.streaming.kms_key_arn
  lakehouse_bucket_id  = module.streaming.lakehouse_bucket_id
  lakehouse_bucket_arn = module.streaming.lakehouse_bucket_arn
  log_retention_days   = var.log_retention_days
}

module "clickhouse" {
  count                    = var.create_clickhouse_instance ? 1 : 0
  source                   = "../clickhouse"
  name_prefix              = local.name_prefix
  aws_region               = var.aws_region
  vpc_id                   = module.network.vpc_id
  vpc_cidr                 = var.vpc_cidr
  private_subnet_id        = module.network.private_subnet_ids[0]
  lakehouse_bucket_name    = module.streaming.lakehouse_bucket_name
  lakehouse_bucket_arn     = module.streaming.lakehouse_bucket_arn
  kms_key_arn              = module.streaming.kms_key_arn
  instance_type            = var.clickhouse_instance_type
  ebs_volume_size_gb       = var.clickhouse_ebs_volume_size_gb
  clickhouse_databases     = concat([var.clickhouse_database], var.clickhouse_additional_databases)
  additional_allowed_cidrs = var.clickhouse_additional_allowed_cidrs
}

module "orchestration" {
  source                            = "../orchestration"
  name_prefix                       = local.name_prefix
  environment                       = var.environment
  aws_region                        = var.aws_region
  vpc_id                            = module.network.vpc_id
  vpc_cidr                          = var.vpc_cidr
  private_subnet_id                 = module.network.private_subnet_ids[0]
  kms_key_arn                       = module.streaming.kms_key_arn
  instance_type                     = var.ops_instance_type
  ops_bundle_path                   = var.ops_bundle_path
  artifacts_bucket_id               = module.compute.artifacts_bucket_id
  artifacts_bucket_arn              = module.compute.artifacts_bucket_arn
  lakehouse_bucket_name             = module.streaming.lakehouse_bucket_name
  clickhouse_private_ip             = local.clickhouse_host
  clickhouse_database               = var.clickhouse_database
  clickhouse_password_ssm_parameter = local.clickhouse_password_ssm
  fleet_ingest_schedule             = var.fleet_ingest_schedule
  fleet_transform_schedule          = var.fleet_transform_schedule
}

module "observability" {
  source                      = "../observability"
  name_prefix                 = local.name_prefix
  kinesis_stream_name         = module.streaming.kinesis_stream_name
  dlq_name                    = module.streaming.dlq_name
  ingest_function_name        = module.compute.ingest_function_name
  twin_consumer_function_name = module.compute.twin_consumer_function_name
  curator_function_name       = module.compute.curator_function_name
  curator_dlq_name            = module.compute.curator_dlq_name
  alert_email                 = var.alert_email
  ec2_instance_ids            = local.ec2_instance_ids
}
