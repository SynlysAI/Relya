FROM ghcr.io/astral-sh/uv:0.12.6 AS uv

FROM python:3.13-slim AS backend

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY --chown=10001:10001 backend/ ./
RUN chown 10001:10001 /app
USER 10001:10001

FROM node:22-alpine AS web-builder

WORKDIR /app
RUN npm install --global pnpm@11.10.0
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

FROM caddy:2.11.4-alpine AS web

COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=web-builder /app/dist /usr/share/caddy
