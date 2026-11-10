FROM node:26-alpine@sha256:8996bb5821d62a8fd9bb27c1cb07462f3fdce6e47d640c6a881ead0b064ce216 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build


FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f594be8042dab6daa9fe326f90962252268b4f120a7f5dccce4d947e6c1 AS build
# The venv is copied to the runtime stage, so it must link to the same system Python at the
# same path; a Python that uv downloads itself would not exist there.
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-editable --no-install-project
COPY README.md LICENSE ./
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable


FROM python:3.14-slim-bookworm@sha256:3fe1a0b6c2d6b2ebb572906cdabeca75aeb558c0c17db5ffefbcf8094871c32b AS runtime

ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="Panoptes" \
      org.opencontainers.image.description="Self-hosted log watcher for small setups" \
      org.opencontainers.image.source="https://github.com/grovolis/panoptes" \
      org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

RUN groupadd --gid 10001 panoptes \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin panoptes \
    && install --directory --owner 10001 --group 10001 /data

COPY --from=build /app/.venv /app/.venv
COPY --from=web /web/dist /app/web

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PANOPTES_DATA_DIR=/data \
    PANOPTES_WEB_DIR=/app/web

USER 10001:10001
VOLUME /data
EXPOSE 7266
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["panoptes", "healthcheck"]
ENTRYPOINT ["panoptes"]
CMD ["hub"]
