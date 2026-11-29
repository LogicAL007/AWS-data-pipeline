# cp terraform.tfvars.example terraform.tfvars
github_repository = "LogicAL007/AWS-data-pipeline"
aws_region        = "eu-west-1"
# false if the account already has the GitHub OIDC provider (token.actions.githubusercontent.com)
create_github_oidc_provider = false
