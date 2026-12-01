# Build context: repository root (see docker-compose.yml)
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble
RUN apt-get update && apt-get install -y --no-install-recommends \
        iproute2 iputils-ping iperf3 curl openssl kmod ethtool tcpdump \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# deps from uv.lock into a venv outside the mounted repo, so the host's .venv is untouched
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_LINK_MODE=copy
WORKDIR /deps
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1

WORKDIR /work
