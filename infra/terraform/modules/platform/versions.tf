# Reusable module: declare only the minimum provider versions it needs. The environment roots
# (environments/*/versions.tf) pin the allowed range and the lock file, and Dependabot bumps them there.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.70"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.6"
    }
  }
}
