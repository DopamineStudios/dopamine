FROM python:3.15-slim AS builder

WORKDIR /app

# Install system dependencies including libvips42
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libvips42 \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Copy all project files
COPY . /app

# Install dependencies and project package
RUN uv sync --frozen --no-dev

FROM python:3.15-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libvips42 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv /app/.venv
COPY . /app

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

CMD ["/app/.venv/bin/python", "main.py"]
