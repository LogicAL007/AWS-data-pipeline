variable "aws_region" {
  type    = string
  default = "eu-west-1"
}

variable "name_prefix" {
  type    = string
  default = "fleet"
}

variable "github_repository" {
  type        = string
  description = "GitHub repository allowed to assume the CI roles, as owner/name."
  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "Use the owner/name form."
  }
}

variable "environments" {
  type    = list(string)
  default = ["dev", "prod"]
}

variable "apply_role_policy_arn" {
  type    = string
  default = "arn:aws:iam::aws:policy/AdministratorAccess"
}

variable "create_github_oidc_provider" {
  type        = bool
  default     = true
  description = "Create the GitHub Actions OIDC provider. Set false when the AWS account already has one (one per account) to reuse it."
}
