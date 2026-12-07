<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/svg/lockup-night-ink.svg">
  <img src="docs/brand/svg/lockup-ink.svg" alt="Panoptes" width="320">
</picture>

[![CI](https://github.com/grovolis/panoptes/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grovolis/panoptes/actions/workflows/ci.yml?query=branch%3Amain)

A self-hosted log watcher for small setups. Panoptes reads the logs and health of your Docker hosts and Home Assistant, decides with a language model what matters, and tells you only when something needs your attention.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img src="docs/images/overview-light.png" alt="The overview: one thing needs you, the disk on db-1. A timeline of the last 24 hours draws each issue as a bar on its host and service from when it began, with the maintenance that explained the rest, and under it the disk's assessment beside what was handled today.">
</picture>

## What it does

Things in a home lab break quietly. An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes is for someone who runs Home Assistant OS and a handful of Docker services, is comfortable with a Compose file, and brings their own model API key, or runs a model of their own.

Every few minutes it reads the new log lines and the state of everything it watches, strips secrets from them, groups what looks like a problem into issues and asks the model to judge the few that its own filters cannot settle. It delivers two things:

- **Alerts**, within minutes, for a new or worsening problem: a container that keeps restarting, a service that starts logging errors, a Home Assistant integration that failed to load.
- **A daily digest** of everything notable in the past day, including what was too minor for an alert, and maintenance such as an upgrade or a reboot, reported once with the issues it caused.

A quiet day sends nothing, and the same problem is not reported twice unless it gets worse or comes back. Panoptes never writes to the systems it watches and never stores raw logs.

It watches the Docker host it runs on, any other Docker host through a small read-only agent, and a Home Assistant OS instance (2026.11.1 or later), and sends to the channels you add through [Apprise](https://github.com/caronc/apprise): email, Pushover, ntfy, Telegram, a webhook and many more. The web app shows what is happening on each host and since when, the issues that began together told as one story, each issue with the model's assessment and a suggestion of what to do, every host with its services, what changed there and the jobs it runs on a schedule, the logs, redacted and never stored, with what Panoptes made of each line, and the settings. An assistant or a script can ask it the same through its MCP server or `pan`, its command-line client: reading what it knows, noting what it sees and proposing changes that wait for you, never able to keep an alert from being sent.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issues-dark.png">
  <img src="docs/images/issues-light.png" alt="The Issues page grouped by what to do, opened on the story of three issues that began together on db-1, with the disk's assessment and its lines.">
</picture>

Each issue has a page of its own with the assessment, the evidence and what can be done about it, and the Issues page works on a phone as well.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issue-dark.png">
  <img src="docs/images/issue-light.png" alt="An issue page: a database's disk nearly full, its assessment, and details to copy for an AI agent.">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issues-phone-dark.png">
  <img src="docs/images/issues-phone-light.png" alt="The Issues page on a phone." width="320">
</picture>

The Hosts page shows each host's week of reach, its services, what changed there and the routines Panoptes has learned, such as a nightly backup, and says when one is missed or runs far longer than usual.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hosts-dark.png">
  <img src="docs/images/hosts-light.png" alt="The Hosts page with db-1 chosen: its services with their lines an hour and their last seven days, what changed there this week, and its three routines, tonight's backup still running after 3 hours 37 minutes.">
</picture>

The Logs page puts what became of each line at its right edge: ignored by one of your rules, seen before, new and judged harmless by the model, or part of an issue.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logs-dark.png">
  <img src="docs/images/logs-light.png" alt="The last hour of postgres on db-1: routine connections ignored by a rule, temporary files judged harmless, and the disk warning at 22:38 marked as part of the issue that needs you.">
</picture>

## How it works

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

## What it sends off your network

Panoptes only connects to your sources, your model provider, your notification channels and, if you add one, an outside monitor. There is no telemetry and no update check. A fresh install sends nothing to a model until you choose a provider and give it a key.

Once a provider is set up, each pass sends one request for each stream that has something worth judging. A request carries the stream's name, source and image, any notes you wrote about your setup, and for each problem its title, level, counts, times and a few redacted sample lines. Problems below the level your volume preset sends, problems you have ignored and anything from a source that is still learning are not sent, though Thorough also sends the first sighting of anything a stream has never logged before. [docs/privacy.md](docs/privacy.md) lists exactly what goes in a request.

The request goes to your provider's address and nowhere else. With a local model (Ollama, LM Studio, llama.cpp or vLLM) it never leaves your network, and with a cloud provider it goes over HTTPS under that provider's terms. [docs/providers.md](docs/providers.md) lists the 18 presets.

Tokens, passwords and keys are stripped from log lines before anything is stored or sent. The rules know a lot of shapes and key names, but a secret in a shape they don't know can still get through, and the privacy page says where. If you want more hidden, the Strict privacy level also swaps IP addresses, hostnames, email addresses and MAC addresses for placeholders and maps them back locally. It leaves container names and Home Assistant entity names alone.

You pay your provider per token, so the cost depends on the model and on how much Panoptes finds. The volume preset (Frugal, Balanced or Thorough) sets how often it reads and how much it sends, and a monthly cap in dollars or tokens stops the model when the month's spend reaches it. Panoptes keeps working without it. Hard rules still alert, issues are still tracked, and the backlog is sent once the cap is raised or the month turns. Only Anthropic's prices are built in, so for a dollar cap on another provider you enter its price yourself.

Alerts, the digest and notices about Panoptes itself go only to the channels you add. They carry each problem's summary (or its redacted title when there is no model), where it is, the likely cause and the next step, but never sample lines. [docs/notifications.md](docs/notifications.md) shows how each message is written.

To see all this before anything is sent, run `panoptes run-once --dry-run`. It does a real pass and prints each request it would have sent, redacted and with your privacy level applied, without calling the model. The Dry run page in Settings does the same for every pass of the hub, logging requests and notifications instead of sending them.

## Quick start

You need a machine with Docker and Docker Compose. In a new directory, run:

```sh
curl -fsSLO https://raw.githubusercontent.com/grovolis/panoptes/main/compose.yaml
docker compose up -d
docker compose logs panoptes
```

This runs the latest `0.1` release, and `docker compose pull` brings its fixes. It serves the web app over plain HTTP on port 7266 and mounts the Docker socket, so read the [security notes](#security-notes) before you leave it running.

Look in the log for the line starting `Panoptes is not set up yet`, which holds a setup code. Open `http://<the machine's address>:7266` and the setup wizard asks for that code, so only someone who can read the log can create the account. You then choose a password, add an authenticator app and save ten recovery codes. After that the wizard asks about this machine's Docker, Home Assistant, a model provider, how much to send it and where alerts and the digest should go. You can skip any of these and set them later in Settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-dark.png">
  <img src="docs/images/setup-light.png" alt="The first step of the setup wizard.">
</picture>

For the first three days each host is learning. Panoptes records what it finds but only alerts on crashes and failed health checks while it works out what is normal for you. The Learning page shows what it has taken as normal, so you can ignore noisy patterns before learning ends.

Plain HTTP on your own network is fine for trying it out. For everyday use, put it behind a reverse proxy that serves HTTPS, which passkeys also need, and keep it off the internet. [docs/sign-in.md](docs/sign-in.md) has examples for Caddy and Traefik.

## Going further

| To | Read |
|---|---|
| Serve it over HTTPS, sign in with a passkey or through an authenticating proxy | [docs/sign-in.md](docs/sign-in.md) |
| Watch another Docker host through an agent | [docs/agents.md](docs/agents.md) |
| Watch Home Assistant, with a dedicated user and token | [docs/home-assistant.md](docs/home-assistant.md) |
| Ask an assistant such as Claude Code, Codex or a claude.ai connector what is wrong, with a token you make or a sign-in you allow, and see what a session costs | [docs/mcp.md](docs/mcp.md) |
| Ask from a terminal or a script with `pan`, the command-line client attached to each release, or give a local assistant the hub through `pan mcp` | [docs/mcp.md](docs/mcp.md#pan-from-a-terminal) |
| Choose a model provider, and see what a pass costs | [docs/providers.md](docs/providers.md) |
| See exactly what is sent to the model, and what Strict hides | [docs/privacy.md](docs/privacy.md) |
| Set up email, Pushover and other channels | [docs/notifications.md](docs/notifications.md) |
| Back up, restore, upgrade, roll back, or rebuild a hub from its configuration file | [docs/backups.md](docs/backups.md) |
| Keep the secret key apart from the data | [docs/secrets.md](docs/secrets.md) |
| Decide whether to trust it | [docs/threat-model.md](docs/threat-model.md) and [SECURITY.md](SECURITY.md) |

### Commands

Run them in the hub's container, from the directory of its Compose file:

```sh
docker compose exec panoptes panoptes status            # what it has found, --json for JSON
docker compose exec panoptes panoptes run-once          # read everything now, --dry-run to see what the model would get
docker compose exec panoptes panoptes doctor            # what is wrong and how to fix it, reading only
docker compose exec -it panoptes panoptes reset-password
docker compose exec -it panoptes panoptes reset-2fa     # a new authenticator and recovery codes
```

The two reset commands are how you get back in after losing a password or an authenticator, and both end every session and every token for programs. Anyone who can run a command in the container can run them, which is why access to Docker on the host is access to Panoptes.

### Security notes

Panoptes reads Docker through its socket, which the Compose file mounts. Anything that can use the socket can see every container's configuration, environment variables included, and can change containers too. Mounting it `:ro` doesn't make the API read-only. Panoptes only ever sends `GET` requests, but a flaw in it would have that same reach. To narrow it, run a socket proxy that allows only `GET` and point `PANOPTES_DOCKER_HOST` at it (for example `tcp://socket-proxy:2375`) instead of mounting the socket.

The container has a read-only root filesystem and keeps its data in the `panoptes-data` volume. If you use a bind mount instead, uid 10001 must be able to write to it. It starts as root with every capability dropped except `SETUID` and `SETGID`, joins the group that owns the Docker socket, and switches to uid 10001 before it does anything else. It skips containers labelled `panoptes.ignore=true`, and never reads its own.

The secrets Panoptes keeps are sealed with a key it writes into the data volume. If you want a backup of the volume to be safe on its own, set `PANOPTES_SECRET_KEY` to at least 32 characters and keep it somewhere else. [docs/secrets.md](docs/secrets.md) explains the trade-off.

Released images are signed and carry their build provenance and an SBOM. [SECURITY.md](SECURITY.md) has the commands to check them.

To stop it and remove its data:

```sh
docker compose down -v
```

## Development

With [uv](https://docs.astral.sh/uv/), Node 26, Docker and Make installed:

```sh
make setup
make check
make image
```

`make setup` installs the locked dependencies, `make check` runs the linters, type checks and tests, and `make image` builds the container image as `panoptes:dev`. [docs/development.md](docs/development.md) covers the rest, including how a release is made, and [CONTRIBUTING.md](CONTRIBUTING.md) explains how to propose a change. The design for the first release is in [docs/specs/2026-11-10-panoptes-design.md](docs/specs/2026-11-10-panoptes-design.md).

## Licence

Panoptes is licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`); see [LICENSE](LICENSE). If you run a modified copy as a service that others use over a network, you must offer those users the source code of your modified version.

The web app bundles the Red Hat Display, Red Hat Text and Red Hat Mono typefaces, Copyright 2024 The Red Hat Project Authors, licensed under the SIL Open Font License, version 1.1; see [web/public/fonts/OFL.txt](web/public/fonts/OFL.txt).
