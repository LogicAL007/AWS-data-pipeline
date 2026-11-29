# One-time bootstrap (run locally by an admin, local state):
#   - S3 bucket for Terraform remote state (versioned, encrypted, TLS-only, S3-native locking)
#   - GitHub Actions OIDC provider, created or reused (no long-lived AWS keys in GitHub)
#   - Per-environment IAM roles:
#       <prefix>-<env>-tf-plan  : read-only, assumable from pull requests and the env's jobs
#       <prefix>-<env>-tf-apply : deploy rights, assumable ONLY by jobs bound to the GitHub
#                                 Environment of the same name (so its protection rules apply)

terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = {
      Project   = "fleet-telemetry-platform"
      ManagedBy = "terraform-bootstrap"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  state_bucket = "${var.name_prefix}-tfstate-${data.aws_caller_identity.current.account_id}"
}

# ---------------------------------------------------------------- remote state bucket
resource "aws_s3_bucket" "state" {
  bucket = local.state_bucket
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "state_tls_only" {
  bucket = aws_s3_bucket.state.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.state]
}

# ---------------------------------------------------------------- GitHub OIDC
# An AWS account can hold only one provider per URL: create it, or reuse the one another project
# already created (create_github_oidc_provider = false). Either way, the roles below trust it.
resource "aws_iam_openid_connect_provider" "github" {
  count           = var.create_github_oidc_provider ? 1 : 0
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]
}

data "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 0 : 1
  url   = "https://token.actions.githubusercontent.com"
}

locals {
  github_oidc_provider_arn = (var.create_github_oidc_provider
    ? aws_iam_openid_connect_provider.github[0].arn
  : data.aws_iam_openid_connect_provider.github[0].arn)
}

data "aws_iam_policy_document" "plan_trust" {
  for_each = toset(var.environments)
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values = [
        "repo:${var.github_repository}:pull_request",
        "repo:${var.github_repository}:environment:${each.key}",
      ]
    }
  }
}

data "aws_iam_policy_document" "apply_trust" {
  for_each = toset(var.environments)
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:environment:${each.key}"]
    }
  }
}

data "aws_iam_policy_document" "state_access" {
  for_each = toset(var.environments)
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
  }
  statement {
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = [
      "${aws_s3_bucket.state.arn}/fleet-telemetry/${each.key}/*",
    ]
  }
}

resource "aws_iam_role" "plan" {
  for_each             = toset(var.environments)
  name                 = "${var.name_prefix}-${each.key}-tf-plan"
  assume_role_policy   = data.aws_iam_policy_document.plan_trust[each.key].json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "plan_readonly" {
  for_each   = toset(var.environments)
  role       = aws_iam_role.plan[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "plan_state" {
  for_each = toset(var.environments)
  name     = "terraform-state"
  role     = aws_iam_role.plan[each.key].id
  policy   = data.aws_iam_policy_document.state_access[each.key].json
}

data "aws_iam_policy_document" "plan_decrypt" {
  for_each = toset(var.environments)
  statement {
    sid       = "DecryptOwnEnvironmentSsmSecrets"
    actions   = ["kms:Decrypt"]
    resources = ["arn:aws:kms:${var.aws_region}:${data.aws_caller_identity.current.account_id}:key/*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = [each.key]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = ["fleet-telemetry-platform"]
    }
  }
}

resource "aws_iam_role_policy" "plan_decrypt" {
  for_each = toset(var.environments)
  name     = "terraform-plan-ssm-decrypt"
  role     = aws_iam_role.plan[each.key].id
  policy   = data.aws_iam_policy_document.plan_decrypt[each.key].json
}

resource "aws_iam_role" "apply" {
  for_each             = toset(var.environments)
  name                 = "${var.name_prefix}-${each.key}-tf-apply"
  assume_role_policy   = data.aws_iam_policy_document.apply_trust[each.key].json
  max_session_duration = 3600
}

# Terraform manages IAM, VPC, EC2, Lambda, KMS, etc. Scope this down (or add a permissions
# boundary) once the resource set is stable; it is only assumable from the protected Environment.
resource "aws_iam_role_policy_attachment" "apply_admin" {
  for_each   = toset(var.environments)
  role       = aws_iam_role.apply[each.key].name
  policy_arn = var.apply_role_policy_arn
}

resource "aws_iam_role_policy" "apply_state" {
  for_each = toset(var.environments)
  name     = "terraform-state"
  role     = aws_iam_role.apply[each.key].id
  policy   = data.aws_iam_policy_document.state_access[each.key].json
}
