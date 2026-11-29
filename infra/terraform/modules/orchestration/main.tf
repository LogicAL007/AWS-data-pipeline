# Ops host: Airflow 3 (orchestration) + Grafana (dashboards) from docker/compose.ops.yml, the same
# file `make up` runs locally. Private subnet, no inbound internet, access via SSM port forwarding.
# Secrets are generated here, stored in SSM Parameter Store and fetched by the host at boot, so
# they never appear in user data.

data "aws_ami" "ubuntu_arm64" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*"]
  }
}

data "aws_caller_identity" "current" {}

locals {
  ssm_prefix = "/${var.name_prefix}/ops"
  bundle_key = "ops/fleet-ops-${filemd5(var.ops_bundle_path)}.tar.gz"
  secrets = {
    airflow_admin_password = random_password.airflow_admin.result
    airflow_db_password    = random_password.airflow_db.result
    airflow_api_secret_key = random_password.airflow_api_secret.result
    airflow_jwt_secret     = random_password.airflow_jwt_secret.result
    airflow_fernet_key     = replace(replace(random_bytes.airflow_fernet.base64, "+", "-"), "/", "_")
    grafana_admin_password = random_password.grafana_admin.result
  }
}

# ---------------------------------------------------------------- secrets
resource "random_password" "airflow_admin" {
  length  = 24
  special = false
}

resource "random_password" "airflow_db" {
  length  = 32
  special = false
}

resource "random_password" "airflow_api_secret" {
  length  = 48
  special = false
}

resource "random_password" "airflow_jwt_secret" {
  length  = 64
  special = false
}

resource "random_bytes" "airflow_fernet" {
  length = 32
}

resource "random_password" "grafana_admin" {
  length  = 24
  special = false
}

resource "aws_ssm_parameter" "secrets" {
  for_each = local.secrets
  name     = "${local.ssm_prefix}/${each.key}"
  type     = "SecureString"
  key_id   = var.kms_key_arn
  value    = each.value
}

# ---------------------------------------------------------------- code bundle
resource "aws_s3_object" "ops_bundle" {
  bucket = var.artifacts_bucket_id
  key    = local.bundle_key
  source = var.ops_bundle_path
  etag   = filemd5(var.ops_bundle_path)
}

# ---------------------------------------------------------------- network & IAM
resource "aws_security_group" "ops" {
  name        = "${var.name_prefix}-ops-sg"
  description = "Airflow + Grafana ops host: VPC-internal only (operators use SSM port forwarding)"
  vpc_id      = var.vpc_id

  ingress {
    description = "Airflow UI / API from inside the VPC"
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  ingress {
    description = "Grafana from inside the VPC"
    from_port   = 3000
    to_port     = 3000
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  ingress {
    description = "dbt Docs site from inside the VPC"
    from_port   = 8085
    to_port     = 8085
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    description = "ClickHouse, SSM / S3 (bundle), image pulls"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_iam_role" "ops" {
  name = "${var.name_prefix}-ops-ec2-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.ops.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "ops" {
  name = "${var.name_prefix}-ops-policy"
  role = aws_iam_role.ops.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadOpsBundle"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.artifacts_bucket_arn}/ops/*"
      },
      {
        Sid    = "ReadSecrets"
        Effect = "Allow"
        Action = ["ssm:GetParameter", "ssm:GetParameters"]
        Resource = concat(
          [for p in aws_ssm_parameter.secrets : p.arn],
          var.clickhouse_password_ssm_parameter != "" ? ["arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${var.clickhouse_password_ssm_parameter}"] : []
        )
      },
      {
        Sid      = "Kms"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_iam_instance_profile" "ops" {
  name = "${var.name_prefix}-ops-profile"
  role = aws_iam_role.ops.name
}

# ---------------------------------------------------------------- host
resource "aws_instance" "ops" {
  ami                    = data.aws_ami.ubuntu_arm64.id
  instance_type          = var.instance_type
  subnet_id              = var.private_subnet_id
  vpc_security_group_ids = [aws_security_group.ops.id]
  iam_instance_profile   = aws_iam_instance_profile.ops.name

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2 # containers reach IMDSv2 for the instance role
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_volume_size_gb
    encrypted   = true
    kms_key_id  = var.kms_key_arn
  }

  # A new bundle (code / DAGs / dashboards) replaces the host: immutable deploys. Airflow run
  # history lives on this host; DAGs, dashboards and config are all code and re-provision.
  user_data_base64 = base64gzip(templatefile("${path.module}/userdata.sh.tftpl", {
    aws_region          = var.aws_region
    bundle_s3_uri       = "s3://${aws_s3_object.ops_bundle.bucket}/${aws_s3_object.ops_bundle.key}"
    ssm_prefix          = local.ssm_prefix
    clickhouse_pw_ssm   = var.clickhouse_password_ssm_parameter
    environment         = var.environment
    log_level           = var.log_level
    lakehouse_bucket    = var.lakehouse_bucket_name
    clickhouse_host     = var.clickhouse_private_ip
    clickhouse_database = var.clickhouse_database
    ingest_schedule     = var.fleet_ingest_schedule
    transform_schedule  = var.fleet_transform_schedule
  }))
  user_data_replace_on_change = true

  tags = {
    Name = "${var.name_prefix}-ops-airflow-grafana"
    Role = "orchestration"
  }
}
