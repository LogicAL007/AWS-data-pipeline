variable "name_prefix" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

resource "aws_dynamodb_table" "device_twin" {
  name         = "${var.name_prefix}-device-twin"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  attribute {
    name = "GSI1PK"
    type = "S"
  }

  attribute {
    name = "GSI1SK"
    type = "S"
  }

  global_secondary_index {
    name            = "GSI1"
    hash_key        = "GSI1PK"
    range_key       = "GSI1SK"
    projection_type = "ALL"
  }

  ttl {
    attribute_name = "ttl_epoch"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = var.kms_key_arn
  }
}

output "table_name" {
  value = aws_dynamodb_table.device_twin.name
}

output "table_arn" {
  value = aws_dynamodb_table.device_twin.arn
}
