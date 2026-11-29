#!/usr/bin/env bash
# Build dist/ops_bundle.tar.gz: everything the AWS ops host needs to run docker/compose.ops.yml
# (Airflow image sources + DAGs + dbt project + Grafana provisioning + ClickHouse SQL).
# Terraform (modules/orchestration) uploads it to the artifacts bucket; the host pulls it on boot.
# The archive is deterministic (sorted entries, fixed mtimes/owners), so the S3 object and the
# instance only change when the content does. Portable: Python stdlib instead of GNU tar flags.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$ROOT/dist"

python3 -I - "$ROOT" <<'PY'
import gzip, io, sys, tarfile
from pathlib import Path

root = Path(sys.argv[1])
include = ["airflow", "grafana",
           "docker/compose.ops.yml", "docker/airflow"]
skip_parts = {"__pycache__", "target", "logs", ".pytest_cache"}
files = []
for entry in include:
    path = root / entry
    candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    for p in candidates:
        rel = p.relative_to(root)
        if skip_parts & set(rel.parts) or p.suffix == ".pyc" or p.name in {".user.yml", ".env"}:
            continue
        files.append(rel)

buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
    for rel in sorted(files):
        info = tar.gettarinfo(str(root / rel), arcname=rel.as_posix())
        info.mtime, info.uid, info.gid, info.uname, info.gname = 1767225600, 0, 0, "", ""
        info.mode = 0o755 if info.mode & 0o111 else 0o644
        with open(root / rel, "rb") as fh:
            tar.addfile(info, fh)
out = root / "dist" / "ops_bundle.tar.gz"
with open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz:
    gz.write(buf.getvalue())
print(f"Built {out} ({out.stat().st_size // 1024} KiB, {len(files)} files)")
PY
