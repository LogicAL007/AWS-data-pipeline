output "api_endpoint" {
  value = module.platform.api_endpoint
}

output "lakehouse_bucket" {
  value = module.platform.lakehouse_bucket
}

output "kinesis_stream_name" {
  value = module.platform.kinesis_stream_name
}

output "dynamodb_table_name" {
  value = module.platform.dynamodb_table_name
}

output "clickhouse_instance_id" {
  value = module.platform.clickhouse_instance_id
}

output "clickhouse_private_ip" {
  value = module.platform.clickhouse_private_ip
}

output "clickhouse_database" {
  value = module.platform.clickhouse_database
}

output "ops_instance_id" {
  value = module.platform.ops_instance_id
}

output "airflow_admin_password_ssm_parameter" {
  value = module.platform.airflow_admin_password_ssm_parameter
}

output "grafana_admin_password_ssm_parameter" {
  value = module.platform.grafana_admin_password_ssm_parameter
}

output "clickhouse_admin_password_ssm_parameter" {
  value = module.platform.clickhouse_admin_password_ssm_parameter
}
