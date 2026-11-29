# terraform init -backend-config=backend.hcl -backend-config="bucket=<TF_STATE_BUCKET>"
key          = "fleet-telemetry/prod/terraform.tfstate"
region       = "eu-west-1"
encrypt      = true
use_lockfile = true
