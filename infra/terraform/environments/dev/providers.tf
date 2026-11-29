provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "fleet-telemetry-platform"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
