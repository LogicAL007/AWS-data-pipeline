variable "name_prefix" {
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

variable "lakehouse_bucket_name" {
  type = string
}

variable "lakehouse_bucket_arn" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "instance_type" {
  type    = string
  default = "m7g.large" # AWS Graviton3 ARM64: superior price/performance for ClickHouse SIMD
}

variable "ebs_volume_size_gb" {
  type    = number
  default = 100
}

variable "clickhouse_databases" {
  type        = list(string)
  default     = ["fleet_analytics"]
  description = "ClickHouse databases (schemas) bootstrapped on this shared instance (first is primary)."
}

variable "additional_allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "Extra private VPC CIDRs allowed to reach ClickHouse (e.g. dev VPC using fleet_analytics_dev)."
}

locals {
  repo_root     = "${path.module}/../../../.."
  allowed_cidrs = concat([var.vpc_cidr], var.additional_allowed_cidrs)
}

# Admin password for Airflow / dbt / Grafana. Only its SHA-256 reaches the instance; the
# plaintext lives in SSM Parameter Store (SecureString, KMS-encrypted).
resource "random_password" "clickhouse_admin" {
  length  = 32
  special = false
}

resource "aws_ssm_parameter" "clickhouse_admin_password" {
  name        = "/${var.name_prefix}/clickhouse/fleet_admin_password"
  description = "ClickHouse fleet_admin password (Airflow, dbt, Grafana)"
  type        = "SecureString"
  key_id      = var.kms_key_arn
  value       = random_password.clickhouse_admin.result
}

data "aws_ami" "ubuntu_arm64" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*"]
  }
}

resource "aws_security_group" "clickhouse" {
  name        = "${var.name_prefix}-clickhouse-sg"
  description = "Private-only ClickHouse HTTP/Native/Prometheus access (zero public SSH)"
  vpc_id      = var.vpc_id

  ingress {
    description = "ClickHouse HTTP (8123) from internal VPCs only"
    from_port   = 8123
    to_port     = 8123
    protocol    = "tcp"
    cidr_blocks = local.allowed_cidrs
  }

  ingress {
    description = "ClickHouse Native TCP (9000) from internal VPCs only"
    from_port   = 9000
    to_port     = 9000
    protocol    = "tcp"
    cidr_blocks = local.allowed_cidrs
  }

  ingress {
    description = "ClickHouse Prometheus Metrics (9363) from internal VPCs"
    from_port   = 9363
    to_port     = 9363
    protocol    = "tcp"
    cidr_blocks = local.allowed_cidrs
  }

  egress {
    description = "Outbound via NAT/S3 Gateway Endpoint"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_iam_role" "clickhouse" {
  name = "${var.name_prefix}-clickhouse-ec2-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# SSM Session Manager replaces public SSH / bastion hosts completely
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.clickhouse.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "s3_lakehouse" {
  name = "${var.name_prefix}-clickhouse-s3-policy"
  role = aws_iam_role.clickhouse.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = var.lakehouse_bucket_arn
      },
      {
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          "${var.lakehouse_bucket_arn}/silver/*",
          "${var.lakehouse_bucket_arn}/quarantine/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${var.lakehouse_bucket_arn}/clickhouse-cold/*"
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_iam_instance_profile" "clickhouse" {
  name = "${var.name_prefix}-clickhouse-profile"
  role = aws_iam_role.clickhouse.name
}

resource "aws_instance" "clickhouse" {
  ami                    = data.aws_ami.ubuntu_arm64.id
  instance_type          = var.instance_type
  subnet_id              = var.private_subnet_id
  vpc_security_group_ids = [aws_security_group.clickhouse.id]
  iam_instance_profile   = aws_iam_instance_profile.clickhouse.name

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # Enforce IMDSv2
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 30
    encrypted   = true
    kms_key_id  = var.kms_key_arn
  }

  ebs_block_device {
    device_name = "/dev/sdf"
    volume_type = "gp3"
    volume_size = var.ebs_volume_size_gb
    iops        = 4000
    throughput  = 250
    encrypted   = true
    kms_key_id  = var.kms_key_arn
    tags = {
      Name     = "${var.name_prefix}-clickhouse-data"
      Snapshot = "${var.name_prefix}-clickhouse-data"
    }
  }

  # gzip keeps the bootstrap (schema + ingest SQL + configs) under the 16 KB user-data limit
  user_data_base64 = base64gzip(templatefile("${path.module}/userdata.sh.tftpl", {
    lakehouse_bucket      = var.lakehouse_bucket_name
    aws_region            = var.aws_region
    clickhouse_databases  = var.clickhouse_databases
    primary_database      = var.clickhouse_databases[0]
    admin_password_sha256 = sha256(random_password.clickhouse_admin.result)
    schema_sql            = file("${local.repo_root}/clickhouse/init/01_schema.sql")
    tiered_storage_sql    = file("${local.repo_root}/clickhouse/aws/02_tiered_storage.sql")
    ingest_stage_sql      = file("${local.repo_root}/airflow/include/sql/clickhouse/fleet_ingester/01_stage.sql")
    ingest_load_sql       = file("${local.repo_root}/airflow/include/sql/clickhouse/fleet_ingester/02_load.sql")
    storage_policy_xml = replace(
      replace(file("${local.repo_root}/clickhouse/config.d/storage_s3.xml"), "LAKEHOUSE_BUCKET", var.lakehouse_bucket_name),
      "AWS_REGION", var.aws_region
    )
  }))
  user_data_replace_on_change = true

  tags = {
    Name = "${var.name_prefix}-clickhouse-olap"
    Role = "clickhouse-lakehouse-node"
  }
}

variable "snapshot_retention_count" {
  type    = number
  default = 7
}

# Daily EBS snapshots of the hot-tier data volume (cold parts already live in S3)
resource "aws_iam_role" "dlm" {
  name = "${var.name_prefix}-clickhouse-dlm-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "dlm.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "dlm" {
  role       = aws_iam_role.dlm.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

resource "aws_dlm_lifecycle_policy" "clickhouse_data" {
  description        = "${var.name_prefix} ClickHouse data volume daily snapshots"
  execution_role_arn = aws_iam_role.dlm.arn
  state              = "ENABLED"

  policy_details {
    resource_types = ["VOLUME"]
    target_tags = {
      Snapshot = "${var.name_prefix}-clickhouse-data"
    }

    schedule {
      name      = "daily"
      copy_tags = true

      create_rule {
        interval      = 24
        interval_unit = "HOURS"
        times         = ["03:00"]
      }

      retain_rule {
        count = var.snapshot_retention_count
      }
    }
  }
}

output "instance_id" {
  value = aws_instance.clickhouse.id
}

output "private_ip" {
  value = aws_instance.clickhouse.private_ip
}

output "admin_password_ssm_parameter" {
  value = aws_ssm_parameter.clickhouse_admin_password.name
}
