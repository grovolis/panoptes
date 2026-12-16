# The built web app is the same files on every platform, so build it once, natively, rather than
# once per target platform under emulation.
FROM --platform=$BUILDPLATFORM node:26-alpine@sha256:8996bb5821d62a8fd9bb27c1cb07462f3fdce6e47d640c6a881ead0b064ce216 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build


FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv


# The build and runtime stages both start from this one pinned image. The venv is copied between
# them, so its interpreter symlinks and bytecode must come from exactly the same Python.
FROM python:3.14-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS python


FROM python AS build
COPY --from=uv /uv /bin/uv
# uv must use this system Python, not download its own, which would not exist in the runtime stage.
# Bytecode is compiled here because the runtime filesystem is read-only, so nothing could be cached
# there and every start would compile the imports again.
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
# uv reads the lock through every member of the workspace, so pan's manifest comes too; only the
# hub is installed, so the image holds nothing of pan.
COPY clients/cli/pyproject.toml clients/cli/
RUN uv sync --frozen --no-dev --no-editable --no-install-project --package panoptes
COPY README.md LICENSE ./
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable --package panoptes


FROM python AS runtime

# The base image can trail Debian's security fixes by weeks, so they are installed here. A build
# cache would keep this layer until the base image changes, so CI sets SECURITY_FIXES to the day,
# which every RUN below reads: the layer is built again, with the day's fixes, once a day.
ARG SECURITY_FIXES=""
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 panoptes \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin panoptes \
    && install --directory --owner 10001 --group 10001 /data

# Nothing installs packages at run time, and pip would only add findings to image scans. The
# import check fails the build if a new base image keeps pip somewhere the globs miss.
RUN rm -rf /usr/local/lib/python3.*/site-packages/pip /usr/local/lib/python3.*/site-packages/pip-*.dist-info \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.* \
    && ! python3 -c 'import pip' 2>/dev/null

# Without it the working directory is the root, and anything that resolves a relative path
# would start from there.
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=web /web/dist /app/web

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PANOPTES_DATA_DIR=/data \
    PANOPTES_WEB_DIR=/app/web

USER 10001:10001
VOLUME /data
# The hub on 7266; the agent, started with the command agent, on 7267; the hub's public listener,
# when PANOPTES_PUBLIC_PORT is set to it, on 7268.
EXPOSE 7266 7267 7268
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["panoptes", "healthcheck"]
ENTRYPOINT ["panoptes"]
CMD ["hub"]

# Last, so that a new revision changes only these lines and no layer above is rebuilt.
ARG VERSION=dev
ARG REVISION=unknown
# The reference an agent's snippet names, so that a host runs the hub's own version. A build
# published under another tag passes that tag.
ARG IMAGE=ghcr.io/grovolis/panoptes:${VERSION}
ENV PANOPTES_IMAGE=${IMAGE}
LABEL org.opencontainers.image.title="Panoptes" \
      org.opencontainers.image.description="A self-hosted log watcher for home labs" \
      org.opencontainers.image.source="https://github.com/grovolis/panoptes" \
      org.opencontainers.image.url="https://github.com/grovolis/panoptes" \
      org.opencontainers.image.documentation="https://github.com/grovolis/panoptes#readme" \
      org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
