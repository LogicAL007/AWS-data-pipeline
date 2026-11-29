#!/usr/bin/env bash
# Build dist/lambda_bundle.zip for the arm64 python3.12 Lambdas (ingest API, twin consumer,
# lakehouse curator). Core dependencies only (pyproject `dependencies`, no extras), installed as
# manylinux_2_28 aarch64 wheels (Lambda python3.12 = Amazon Linux 2023, glibc 2.34). boto3/botocore are provided by the Lambda runtime and left out.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$ROOT/build/lambda"
OUT="$ROOT/dist/lambda_bundle.zip"
MAX_UNZIPPED_MB=250

rm -rf "$BUILD" && mkdir -p "$BUILD" "$ROOT/dist"

uv export --project "$ROOT" --frozen --no-dev --no-emit-project --no-hashes --format requirements-txt \
  | grep -vE '^(boto3|botocore|s3transfer|jmespath)==' > "$ROOT/build/lambda-requirements.txt"

uv pip install \
  --quiet \
  --target "$BUILD" \
  --python-version 3.12 \
  --python-platform aarch64-manylinux_2_28 \
  --only-binary :all: \
  --no-deps \
  -r "$ROOT/build/lambda-requirements.txt"

cp -R "$ROOT/src/fleet_telemetry" "$BUILD/"
find "$BUILD" -type d \( -name "__pycache__" -o -name "tests" \) -prune -exec rm -rf {} +

SIZE_MB=$(du -sm "$BUILD" | cut -f1)
if [ "$SIZE_MB" -gt "$MAX_UNZIPPED_MB" ]; then
  echo "Lambda bundle is ${SIZE_MB} MB unzipped (> ${MAX_UNZIPPED_MB} MB limit)" >&2
  exit 1
fi

rm -f "$OUT"
(cd "$BUILD" && zip -q -r -X "$OUT" .)
echo "Built $OUT ($(du -h "$OUT" | cut -f1) zipped, ${SIZE_MB} MB unzipped)"
