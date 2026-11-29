output "instance_id" {
  value = aws_instance.ops.id
}

output "private_ip" {
  value = aws_instance.ops.private_ip
}

output "airflow_admin_password_ssm_parameter" {
  value = aws_ssm_parameter.secrets["airflow_admin_password"].name
}

output "grafana_admin_password_ssm_parameter" {
  value = aws_ssm_parameter.secrets["grafana_admin_password"].name
}
