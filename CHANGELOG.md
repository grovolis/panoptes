# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The hub, run with `panoptes hub`. It migrates its SQLite database at start-up, serves the web app, and reports its status at `/api/health`, answering 503 when the database is unavailable.
- The `panoptes healthcheck` and `panoptes version` commands.
- Settings through environment variables: `PANOPTES_DATA_DIR`, `PANOPTES_HOST`, `PANOPTES_PORT`, `PANOPTES_LOG_LEVEL` and `PANOPTES_WEB_DIR`.
- Start-up errors in one plain sentence for an unwritable data directory, a busy or invalid port, a setting that is set but empty, a web app directory without `index.html`, and a database written by a newer version, which the hub refuses to open.
- A web app that shows whether the hub and its database are up, and the version.
- A container image for `linux/amd64` and `linux/arm64` that runs as uid 10001 with a read-only root filesystem and one volume at `/data`, and an example `compose.yaml`.
- CI on every pull request and push to `main`: linting, type checks, tests, the image build and smoke test on both platforms, an image vulnerability scan, secret scanning, and checks on pull request titles and sign-offs. Pushes to `main` publish the `edge` image.
- The design for the first release, and the README, contributing guide, code of conduct, security policy, development guide, and issue and pull request templates.

[Unreleased]: https://github.com/grovolis/panoptes/commits/main
