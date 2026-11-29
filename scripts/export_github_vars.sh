#!/usr/bin/env bash
# Write every GitHub Actions repository variable the CD workflow (.github/workflows/cd.yml) reads to
# dist/github-actions.env (git-ignored), from the one-time bootstrap stack's outputs.
#
# Nothing is sent anywhere. Load the file yourself:
#   gh variable set -f dist/github-actions.env
# or add each line in GitHub: Settings -> Secrets and variables -> Actions -> Variables.
#
# Usage: scripts/export_github_vars.sh [--alert-email you@example.com] [--enable-cd]
#   --alert-email  on-call address for CloudWatch alarms (ALERT_EMAIL; empty = no email subscription)
#   --enable-cd    CD_ENABLED=true: a push to main then applies dev (and prod after approval).
#                  Default false: pull requests still get a read-only plan, nothing is applied.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BOOTSTRAP="$ROOT/infra/terraform/bootstrap"
OUT="$ROOT/dist/github-actions.env"
FROM_BOOTSTRAP=(TF_STATE_BUCKET AWS_PLAN_ROLE_ARN_DEV AWS_PLAN_ROLE_ARN_PROD AWS_APPLY_ROLE_ARN_DEV AWS_APPLY_ROLE_ARN_PROD)

alert_email="" cd_enabled=false
while [ $# -gt 0 ]; do
  case "$1" in
    --alert-email) alert_email="${2:?--alert-email needs a value}"; shift 2 ;;
    --enable-cd) cd_enabled=true; shift ;;
    *) echo "Unknown argument: $1 (see the usage at the top of $0)" >&2; exit 2 ;;
  esac
done

if ! outputs=$(cd "$BOOTSTRAP" && terraform output -json github_variables 2>/dev/null) || [ -z "$outputs" ] || [ "$outputs" = "{}" ]; then
  cat >&2 <<EOF
No bootstrap outputs in $BOOTSTRAP.
Run the one-time bootstrap in the AWS account first (README: One-Time AWS Bootstrap):
  cd infra/terraform/bootstrap
  cp terraform.tfvars.example terraform.tfvars   # set github_repository = "<owner>/<repo>"
  terraform init && terraform apply
then re-run this script.
EOF
  exit 1
fi

mkdir -p "$(dirname "$OUT")"
# Flatten the github_variables map to NAME=value lines, failing if bootstrap did not produce one we need
GITHUB_VARS_JSON="$outputs" python3 - "${FROM_BOOTSTRAP[@]}" > "$OUT" <<'EOF' || { rm -f "$OUT"; exit 1; }
import json, os, sys
values = json.loads(os.environ["GITHUB_VARS_JSON"])
missing = [name for name in sys.argv[1:] if not values.get(name)]
if missing:
    sys.exit(f"bootstrap output github_variables is missing: {', '.join(missing)}")
for name in sys.argv[1:]:
    print(f"{name}={values[name]}")
EOF
printf 'ALERT_EMAIL=%s\nCD_ENABLED=%s\n' "$alert_email" "$cd_enabled" >> "$OUT"

echo "Wrote $OUT ($(wc -l < "$OUT" | tr -d ' ') repository variables, no secrets):"
sed 's/^/  /' "$OUT"
cat <<EOF

Next steps (yours to run):
  1. Load the variables:   gh variable set -f dist/github-actions.env
  2. Create GitHub Environments (Settings -> Environments): "dev", and "prod" with required
     reviewers and deployment branches limited to main. The apply roles only trust these environments.
  3. CD_ENABLED=$cd_enabled: $( [ "$cd_enabled" = true ] && echo "a push to main applies dev, then prod after approval." || echo "PRs get a read-only plan; nothing is applied until you set it to true." )
EOF
