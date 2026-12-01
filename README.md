<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/svg/lockup-night-ink.svg">
  <img src="docs/brand/svg/lockup-ink.svg" alt="Panoptes" width="320">
</picture>

[![CI](https://github.com/grovolis/panoptes/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grovolis/panoptes/actions/workflows/ci.yml?query=branch%3Amain)

A self-hosted log watcher for small setups. Panoptes reads the logs and health of your Docker hosts and Home Assistant, decides with a language model what matters, and tells you only when something needs your attention.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img src="docs/images/overview-light.png" alt="The overview: three issues need attention, five hosts on three networks with their last three days, and a Docker upgrade that settled.">
</picture>

> [!NOTE]
> Panoptes has not had a release yet. The first, `0.1.0`, is being prepared, and until then the Compose file runs the `edge` image built from `main`.

## What it does

Things in a home lab break quietly. An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes is for someone who runs Home Assistant OS and a handful of Docker services, is comfortable with a Compose file, and brings their own model API key, or runs a model of their own.

Every few minutes it reads the new log lines and the state of everything it watches, strips secrets from them, groups what looks like a problem into issues and asks the model to judge the few that its own filters cannot settle. It delivers two things:

- **Alerts**, within minutes, for a new or worsening problem: a container that keeps restarting, a service that starts logging errors, a Home Assistant integration that failed to load.
- **A daily digest** of everything notable in the past day, including what was too minor for an alert, and maintenance such as an upgrade or a reboot, reported once with the issues it caused.

A quiet day sends nothing, and the same problem is not reported twice unless it gets worse or comes back. Panoptes never writes to the systems it watches and never stores raw logs.

It watches the Docker host it runs on, any other Docker host through a small read-only agent, and a Home Assistant OS instance (2026.11.1 or later), and sends to the channels you add through [Apprise](https://github.com/caronc/apprise): email, Pushover, ntfy, Telegram, a webhook and many more. The web app shows what needs you, every host and its last three days, each issue with the model's assessment and a suggestion of what to do, the logs, redacted and never stored, and the settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issues-dark.png">
  <img src="docs/images/issues-light.png" alt="The Issues page grouped by what to do, with one issue opened to its assessment.">
</picture>

Each issue has a page of its own with the assessment, the evidence and what can be done about it, and the Issues page works on a phone as well.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issue-dark.png">
  <img src="docs/images/issue-light.png" alt="An issue page: a database out of disk space, its assessment, and details to copy for an AI agent.">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issues-phone-dark.png">
  <img src="docs/images/issues-phone-light.png" alt="The Issues page on a phone." width="320">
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

Panoptes makes outbound calls only to the sources, the model provider, the notification channels and the outside monitor you configure, with no telemetry and no update check. A fresh install sends nothing: no request goes to a model until you choose a provider for triage and, if it needs one, give it a key.

**When.** Once a provider is set up, each pass sends one request for each stream that has something to judge, at most four at a time. A request holds your notes about the setup if you wrote any, the stream's source, name and image, and for each problem its title, level, counts, times and a few sample lines with the lines around them. Panoptes's own instructions go with it and hold none of your data. Problems below the level the volume preset sends (unless their words read as a failure), problems you ignore and anything still in the learning period are not sent; under the thorough preset, the lines either side of a sample and problems a stream has never logged before go whatever their level. [docs/privacy.md](docs/privacy.md) lists exactly what is in a request.

**Where.** To the address of the provider you chose and nowhere else. With a local provider (Ollama, LM Studio, llama.cpp or vLLM on your own network) it never leaves your network. With a cloud provider it goes over HTTPS to that provider, who handles it under its own terms. [docs/providers.md](docs/providers.md) lists the 18 presets, which are tested and which are community presets, and where each value came from.

**What is held back.** Secrets such as tokens, passwords and keys are stripped from log lines before anything is stored or sent, at every level, by rules that recognise their shapes and the names they are logged under; a secret in a shape those rules do not know can still get through, and [docs/privacy.md](docs/privacy.md) says where. The Strict privacy level also replaces IP addresses, hostnames, email addresses and MAC addresses with stable placeholders that are mapped back locally. Strict does not hide container names or Home Assistant entity names; [docs/privacy.md](docs/privacy.md) says what each level sends and what Strict leaves in.

**What it costs.** You pay your provider, per token, and what a pass costs depends on the model's price and on how much it finds. A volume preset (frugal, balanced, which is the default, or thorough) sets how often Panoptes reads and how much it sends, and a monthly cap in dollars, in tokens or both stops the model once the month's spend reaches it. Panoptes then carries on without the model: hard rules still alert, issues are still tracked, and what was left waiting is sent once the cap is raised or the month turns. Local providers cost nothing. Only Anthropic's prices are built in; for any other provider you enter the price yourself when you want a dollar cap. [docs/providers.md](docs/providers.md) explains how spend is counted.

**Notifications.** Alerts, the daily digest and notices about Panoptes itself go only to the channels you add, each to the channels you assign it, and to nothing else; with no channel added, nothing is sent. An alert holds, for each problem, the stream and source it is on, the model's summary (or, without one, its title, which for a log problem is a redacted log line), the likely cause and the next step, and a link to the issue when you give the hub's address. The digest holds a line for each problem of the period, with its stream and its summary or title, or the model's three short texts about them, and counts for each source. A message never carries sample lines. A channel's address, with the password or token in it, is sealed at rest and sent only to that service. [docs/notifications.md](docs/notifications.md) says how each message is written and sent.

**Seeing it first.** `panoptes run-once --dry-run` runs one pass and prints what it would have sent to the model, the instructions once and then each request's data, redacted and with the privacy level applied, without calling the model, using a key or changing your settings. It is otherwise a real pass: it reads the logs, so the next pass starts after them, and records and settles the issues it finds, most of which wait to be assessed in a real run; a hard rule still makes its alert in Panoptes's own words, but that alert is printed instead of sent, unless a running hub sends it first. The dry-run setting does the same for every pass of the hub, which logs each request at `INFO` instead of sending it, and each notification too, and can be turned on and off in Settings, under Dry run.

## Quick start

On a machine with Docker and Docker Compose, in a new directory. This runs the `edge` image built from `main`, serves the web app over plain HTTP on port 7266 of every address the machine has, and mounts the Docker socket, so read the [security notes](#security-notes) before you leave it running:

```sh
curl -fsSLO https://raw.githubusercontent.com/grovolis/panoptes/main/compose.yaml
docker compose up -d
docker compose logs panoptes
```

The log has a line that starts `Panoptes is not set up yet` with a setup code. Open `http://<the machine's address>:7266` and the setup wizard asks for it, so that only someone who can read the hub's log can make the account. The wizard makes the account with a password and an authenticator app, shows ten recovery codes to keep, and then asks whether to watch this machine's Docker, whether to add Home Assistant, which model provider to use, how much to send it and what to hide from it, and where to send alerts and the digest. Each of these can be skipped and set later under Settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-dark.png">
  <img src="docs/images/setup-light.png" alt="The first step of the setup wizard.">
</picture>

For its first three days (a setting under Watching) each host is learning: Panoptes lists what it finds but alerts only on crashes and health checks, so that it learns what is normal for you. The Learning page shows what it took as normal and lets you ignore noisy patterns before learning ends.

Plain HTTP on your own network is fine for trying it. To use it every day, serve it over HTTPS behind a reverse proxy, which is also what passkeys need, and keep it off the internet. [docs/sign-in.md](docs/sign-in.md) has Caddy and Traefik examples.

## Going further

| To | Read |
|---|---|
| Serve it over HTTPS, sign in with a passkey or through an authenticating proxy | [docs/sign-in.md](docs/sign-in.md) |
| Watch another Docker host through an agent | [docs/agents.md](docs/agents.md) |
| Watch Home Assistant, with a dedicated user and token | [docs/home-assistant.md](docs/home-assistant.md) |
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

The two reset commands are how you get back in after losing a password or an authenticator. Anyone who can run a command in the container can run them, which is why access to Docker on the host is access to Panoptes.

### Security notes

- **The Docker socket.** Panoptes reads Docker through its socket, which the Compose file mounts. Whatever can use the socket can see everything Docker knows, including every container's environment, and can also change containers: mounting it `:ro` does not make the API read-only. Panoptes only ever sends `GET` requests, but a flaw in it would have that reach. To narrow it, run a socket proxy that allows only `GET` requests and set `PANOPTES_DOCKER_HOST` to its address, such as `tcp://socket-proxy:2375`, instead of mounting the socket.
- **The container.** It has a read-only root filesystem and keeps its data in the `panoptes-data` volume; a bind mount there must be writable by uid 10001. It starts as root with every capability dropped but `SETUID` and `SETGID`, only to join the group that owns the socket on your host, and switches to uid 10001 before it does anything else. Containers labelled `panoptes.ignore=true` are not read, and Panoptes never reads its own.
- **The secret key.** Panoptes seals the secrets it keeps with a key it writes into the data volume. To keep a backup of the volume safe on its own, set `PANOPTES_SECRET_KEY` to at least 32 characters and keep it somewhere else; [docs/secrets.md](docs/secrets.md) explains the choice.
- **Verifying an image.** Released images are signed and carry their build provenance and an SBOM; [SECURITY.md](SECURITY.md) has the commands to check them.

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

The web app bundles the Geist and Geist Mono typefaces, Copyright (c) 2023 Vercel, in collaboration with basement.studio, licensed under the SIL Open Font License, version 1.1; see [web/public/fonts/OFL.txt](web/public/fonts/OFL.txt).
