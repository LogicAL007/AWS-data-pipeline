FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

RUN pip install --no-cache-dir "uv>=0.5,<1" \
    && useradd --create-home --uid 10001 fleet

WORKDIR /app

# Dependency layer (cached until pyproject.toml / uv.lock change)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --extra platform --no-install-project

COPY src ./src
COPY clickhouse ./clickhouse
COPY tests/fixtures ./tests/fixtures
RUN uv sync --frozen --extra platform && chown -R fleet:fleet /app

USER fleet
EXPOSE 8000
CMD ["fleet-local-api", "--host", "0.0.0.0", "--port", "8000"]
