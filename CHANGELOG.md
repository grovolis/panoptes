# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The hub, run with `panoptes hub`. It migrates its SQLite database at start-up, serves the web app, and reports its status at `/api/health`, answering 503 when the database is unavailable.
- The `panoptes healthcheck` and `panoptes version` commands.
- Settings through environment variables: `PANOPTES_DATA_DIR`, `PANOPTES_HOST`, `PANOPTES_PORT`, `PANOPTES_LOG_LEVEL` and `PANOPTES_WEB_DIR`. Whitespace around a value is ignored.
- Start-up errors in one plain sentence for a data directory that is a file, an unwritable data directory (with the reason the system gave), a busy or invalid port, a setting that is set but empty or only whitespace, a web app directory without `index.html`, and a database written by a newer version, which the hub refuses to open.
- A web app that shows whether the hub and its database are up, and the version.
- A container image for `linux/amd64` and `linux/arm64` that runs as uid 10001 with a read-only root filesystem and one volume at `/data`, and an example `compose.yaml`.
- CI on every pull request and push to `main`: linting, type checks, tests, the image build and smoke test on both platforms, workflow linting, validation of `compose.yaml`, an image vulnerability scan, secret scanning, and checks on pull request titles and sign-offs. Pushes to `main` publish the `edge` image.
- The tables the watcher keeps its state in: sources, streams, issues with their samples and history, patterns, runs, ignore rules and settings, created by a migration when the hub starts. Deleting a source removes everything stored for it.
- Typed pipeline settings read from the database, with defaults. A stored value that is unknown, of the wrong type or out of range is ignored with one warning.
- The first stage of the watch pipeline: log lines are cleaned (ANSI escape sequences and control characters removed, invalid UTF-8 replaced, long lines truncated), multi-line entries such as Python tracebacks and Java stack traces are joined into one event, and each event gets a level from its JSON or logfmt `level`, a syslog priority, or a level word at the start of the line. A trace makes an event at least an error.
- The redaction stage of the watch pipeline, which strips secrets from log text before anything is stored or sent. Each secret is replaced by `[redacted]` and the text around it is kept. It covers:
  - secrets recognisable on their own, wherever they are and when they touch each other: JSON Web Tokens (including Home Assistant's long-lived tokens), private key blocks, AWS access key ids and secret keys, GitHub, GitLab, Slack, npm, Hugging Face, Docker Hub, Google API, Telegram bot and `sk-` style keys, and Slack and Discord webhook URLs;
  - credentials in URLs, with or without a scheme and with unencoded `/`, `?` or `#` in the password;
  - what follows `Bearer` or `Basic`, in any case, and SMTP `AUTH` credentials;
  - the password flags of `curl`, `redis-cli`, `sshpass`, `mysql`, `mariadb`, `mosquitto_pub`, `mongosh`, `sqlcmd` and `docker login`, each within its own command, in shell form or as a logged argument list, and the password of a SQL `ALTER USER`, `CREATE USER` or `SET PASSWORD` statement;
  - the values of keys such as `password`, `secret`, `api_key`, `token`, `session`, `auth` and `cookie`, in any spelling, case and quoting style: in pairs, JSON, YAML (including block scalars, lists and mappings), XML elements and attributes, name and value objects such as a container's environment, query strings, structure dumps, subscripts, command-line flags and connection strings, with every value inside an object or list held by such a key, across lines. An unquoted value runs to the next space, whatever punctuation it holds. Cookie headers keep each cookie's name.

  A value is kept only where it says there is no secret (`null`, `None`, empty quotes) or is a small count after a plural key (`tokens=9`), and the pair after it is still read (`"password":null,"token":"…"`). After `token`, `session`, `auth` and `signature`, which are also ordinary nouns, the ordinary words of a sentence are kept (`failed to refresh token: connection refused`) and the first word that is not ordinary is redacted. Extra patterns can be added; one that does not compile is refused with its text in the error.
- Fingerprinting in the watch pipeline. An event is reduced to a template, with timestamps, UUIDs, email, MAC, IPv4 and IPv6 addresses, hexadecimal numbers, quoted strings, URL query strings and numbers masked (the message of a JSON or logfmt line and the argument of a printed exception are kept as text, with what is inside them masked), and a fingerprint of its source, stream and template, so that one problem seen with different identifiers is one issue. Only the first line and the last line that is not a stack frame are read, each up to 4096 characters, and the template is at most 300 characters. An event is a candidate for triage when its level reaches the minimum, or when its text matches a list of conditions that are bad whatever the level says, such as out of memory, a segmentation fault, a refused connection, a full disk or a Python traceback.
- The pipeline setting `pipeline.min_level` is now one of the five levels (10, 20, 30, 40 or 50) and defaults to warning, as before; any other stored value is ignored.
- The issue lifecycle in the watch pipeline. An issue is new when first seen. It becomes worse when its count in the last hour reaches both the minimum count and five times its usual hourly rate (at most once a day), and resolved after 24 hours without an occurrence, or after two consecutive clear runs for a health check. Seen again after it resolved, it returns and starts a new episode, and three returns within a week mark it as flapping. A repeat of an issue that is already known changes nothing. Without a model, new and returned issues are left untriaged.
- The design for the first release, and the README, contributing guide, code of conduct, security policy, development guide, and issue and pull request templates.

[Unreleased]: https://github.com/grovolis/panoptes/commits/main
