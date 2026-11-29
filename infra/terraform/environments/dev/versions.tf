terraform {
  required_version = ">= 1.11.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Remote state in the bootstrap bucket (infra/terraform/bootstrap), one key per environment,
  # with S3-native locking. Partial config: bucket comes from `-backend-config=bucket=...`
  # (CI: repository variable TF_STATE_BUCKET), the rest from backend.hcl.
  backend "s3" {}
}
