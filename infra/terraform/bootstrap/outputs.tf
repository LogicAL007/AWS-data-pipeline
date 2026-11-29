# Copy these into GitHub: Settings -> Secrets and variables -> Actions -> Variables
output "github_variables" {
  value = merge(
    { TF_STATE_BUCKET = aws_s3_bucket.state.bucket },
    { for env in var.environments : "AWS_PLAN_ROLE_ARN_${upper(env)}" => aws_iam_role.plan[env].arn },
    { for env in var.environments : "AWS_APPLY_ROLE_ARN_${upper(env)}" => aws_iam_role.apply[env].arn },
  )
}
