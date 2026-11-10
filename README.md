# Panoptes

[![CI](https://github.com/grovolis/panoptes/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grovolis/panoptes/actions/workflows/ci.yml?query=branch%3Amain)

A self-hosted log watcher for small setups. It will read the logs and health of your Docker hosts and Home Assistant, and tell you when something needs your attention.

> [!IMPORTANT]
> **Status.** Pre-release: the foundation is in place and the watcher is being built. Not yet useful to run.

## What Panoptes will do

Things in a home lab break quietly. An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes is for someone who runs Home Assistant OS and a handful of Docker services, is comfortable with a Compose file, and brings their own model API key. It will read the logs and health checks of everything they run, filter them locally, ask a language model to judge the small remainder, and remember every problem it finds. It delivers two things:

- **Alerts**, within minutes, for new or worsening problems.
- **A daily digest** of everything notable in the past 24 hours, including problems too minor for an alert.

A quiet day produces no alerts, and the same problem is not reported twice unless it gets worse or comes back. Panoptes will never write to the systems it watches, and it will not store raw logs. The full design is in [docs/specs/2026-11-10-panoptes-design.md](docs/specs/2026-11-10-panoptes-design.md).

## How it works

This is the design. Of the parts below, only the hub, its database and the web app exist today.

```
            ┌────────────────────── hub (one container) ──────────────────────┐
 sources    │                                                                 │
 ─────────  │  collect → normalise → redact → fingerprint → filter → triage  │→ alerts
 Docker     │     ↑                                  │            (model)     │   (Apprise)
 (local)    │     │                                  ↓               │        │
 agents ────┼─────┘                           issue memory  ←────────┘        │→ daily digest
 Home       │                                  (SQLite)                       │   (Apprise)
 Assistant  │                                      ↑                          │
            │  web app (dashboard, issues, logs, settings) ───────────────────│
            └─────────────────────────────────────────────────────────────────┘
```

One image runs in two modes. The hub is the whole product: scheduler, pipeline, database and web app. An agent is a small read-only relay for each further Docker host.

## What it will send off your network

Panoptes will make outbound calls only to the sources, the model provider and the notification channels you configure, with no telemetry and no update check. Secrets such as tokens, passwords and keys are stripped from log lines before anything is stored or sent to the model, and the Strict privacy level also replaces IP addresses, hostnames, email addresses and MAC addresses with stable placeholders that are mapped back locally. Strict does not hide container names or Home Assistant entity names.

## Roadmap

- [x] **Foundation.** The repository, CI, a container image for amd64 and arm64, and a hub that starts and reports healthy.
- [ ] **Watch.** The local Docker source, the pipeline through issue memory, sign-in with a password and TOTP, the setup wizard, the dashboard, issues and the logs view. No model and no notifications yet.
- [ ] **Think and tell.** Model providers and triage, the daily digest, volume and privacy settings, the spending cap, and notifications through Apprise.
- [ ] **Home Assistant.** Logs and health checks from Home Assistant OS, and detection of version changes.
- [ ] **Agents.** A read-only agent for each further Docker host, added from the hub.
- [ ] **Release.** Passkeys, reverse-proxy authentication, configuration export and import, complete documentation, the threat model, and signed `0.1.0` images.

## Running the current build

The current build shows a status page and nothing else: whether the hub and its database are up, and the version. It watches nothing. It has no sign-in yet, which arrives with the next milestone, so do not expose it beyond a network you trust.

From a clone of this repository:

```sh
docker compose up -d
```

Then open <http://localhost:7266>. [compose.yaml](compose.yaml) runs the image `ghcr.io/grovolis/panoptes:edge`, which CI builds from `main` for `linux/amd64` and `linux/arm64`. The container runs as uid 10001 with a read-only root filesystem and keeps its data in the named volume `panoptes-data`; if you replace that with a bind mount, the directory must be writable by uid 10001.

To stop it and remove its data volume:

```sh
docker compose down -v
```

## Development

With [uv](https://docs.astral.sh/uv/), Node 26 or later, Docker and Make installed:

```sh
make setup
make check
make image
```

`make setup` installs the locked dependencies, `make check` runs the linters, type checks and tests, and `make image` builds the container image as `panoptes:dev`. [docs/development.md](docs/development.md) covers the rest, and [CONTRIBUTING.md](CONTRIBUTING.md) explains how to propose a change.

## Licence

Panoptes is licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`); see [LICENSE](LICENSE). If you run a modified copy as a service that others use over a network, you must offer those users the source code of your modified version.
