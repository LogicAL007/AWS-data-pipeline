output "api_endpoint" {
  value = module.compute.api_endpoint
}

output "lakehouse_bucket" {
  value = module.streaming.lakehouse_bucket_name
}

output "kinesis_stream_name" {
  value = module.streaming.kinesis_stream_name
}

output "dynamodb_table_name" {
  value = module.dynamodb.table_name
}

output "clickhouse_instance_id" {
  value = module.clickhouse.instance_id
}

output "clickhouse_private_ip" {
  value = module.clickhouse.private_ip
}

output "clickhouse_admin_password_ssm_parameter" {
  value = module.clickhouse.admin_password_ssm_parameter
}

output "ops_instance_id" {
  value = module.orchestration.instance_id
}

output "airflow_admin_password_ssm_parameter" {
  value = module.orchestration.airflow_admin_password_ssm_parameter
}

output "grafana_admin_password_ssm_parameter" {
  value = module.orchestration.grafana_admin_password_ssm_parameter
}

output "sns_alerts_topic_arn" {
  value = module.observability.sns_topic_arn
}
