<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/svg/lockup-night-ink.svg">
  <img src="docs/brand/svg/lockup-ink.svg" alt="Panoptes" width="320">
</picture>

<p>
  <a href="https://github.com/grovolis/panoptes/actions/workflows/ci.yml?query=branch%3Amain"><img alt="CI" src="https://github.com/grovolis/panoptes/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/grovolis/panoptes/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/grovolis/panoptes?sort=semver&amp;label=release"></a>
  <a href="LICENSE"><img alt="Licence: AGPL-3.0-only" src="https://img.shields.io/badge/licence-AGPL--3.0--only-blue"></a>
</p>

**A self-hosted log watcher for home labs.** Panoptes reads the logs and health of your Docker hosts and Home Assistant, decides with a language model what matters, and tells you only when something needs your attention.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/tour-dark.gif">
  <img src="docs/images/tour-light.gif" alt="A short tour of a made-up hub: Today says one thing needs you, a disk nearly full; its issue opens with the model's assessment and the next step; the Hosts page opens the database it belongs to; and its logs say what became of each line, the disk warning marked as part of the issue.">
</picture>

**[Website](https://panoptes.rovolis.net)** · **[Live demo](https://demo-panoptes.rovolis.net)** · [Quick start](#quick-start) · [What it sends off your network](#what-it-sends-off-your-network) · [Documentation](#going-further) · [Changelog](CHANGELOG.md)

## Why Panoptes

- **Quiet by default.** A quiet day sends nothing. An alert comes within minutes of a new or worsening problem, and a daily digest covers the rest.
- **Problems, not lines.** Lines that differ only in a value become one issue, issues that began together are told as one story, and a problem is reported again only if it gets worse or comes back.
- **Your model, your keys.** Anthropic, OpenAI-compatible providers or a local model through Ollama, LM Studio, llama.cpp or vLLM, with a monthly spending cap. Secrets are stripped from every line before anything is stored or sent.
- **Read-only.** Panoptes never writes to what it watches. Docker is read with `GET` only, other hosts through a small read-only agent, and Home Assistant through read-only calls.
- **It learns from you.** Each night it proposes ignore rules, routines, quiet hours and facts from what it saw and what you did with its verdicts, each with its evidence, and waits for you to accept them.
- **Wherever you are.** Alerts go through [Apprise](https://github.com/caronc/apprise) (email, Pushover, ntfy, Telegram and many more) or as notifications from the installable web app, and an assistant or a script can ask what is wrong through its MCP server or `pan`, its command-line client.

| | Panoptes | A log viewer | A log stack (Loki, Grafana) | An uptime monitor |
|---|---|---|---|---|
| Who reads the logs | Panoptes, with a model | You | Your queries | Nobody |
| Who decides what matters | The model, tuned by you | You | The alert rules you write | Up or down |
| Tells you why and what to do | Yes | No | No | No |
| Set-up | One container | One container | Several services | One container |

## Quick start

To look around first, the [live demo](https://demo-panoptes.rovolis.net) is the web app over made-up data, with nothing to install.

You need a machine with Docker and Docker Compose. In a new directory, run:

```sh
curl -fsSLO https://raw.githubusercontent.com/grovolis/panoptes/main/compose.yaml
docker compose up -d
docker compose logs panoptes
```

The image is built for `linux/amd64` and `linux/arm64`, so it also runs on a Raspberry Pi with a 64-bit system. This runs the latest `0.11` release, and `docker compose pull` followed by `docker compose up -d` brings its fixes. To move to the next minor release, change the tag in `compose.yaml` after reading its section of the [changelog](CHANGELOG.md); Panoptes copies its database before it upgrades it, and [docs/backups.md](docs/backups.md) says how to go back. It serves the web app over plain HTTP on port 7266 and mounts the Docker socket, so read the [security notes](#security-notes) before you leave it running.

Look in the log for the line starting `Panoptes is not set up yet`, which holds a setup code. Open `http://<the machine's address>:7266` and the setup wizard asks for that code, so only someone who can read the log can create the account. You then choose a password, add an authenticator app and save ten recovery codes. After that the wizard asks about this machine's Docker, Home Assistant, a model provider, how much to send it and where alerts and the digest should go. You can skip any of these and set them later in Settings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-dark.png">
  <img src="docs/images/setup-light.png" alt="The first step of the setup wizard.">
</picture>

Panoptes judges what it finds from the first pass. The first time it reads a host, it reads the last day of its logs, and what it finds there was already going on, so it never alerts on it: it sends you one message instead, the first look, which says what was already wrong, the serious first, and what can wait. Anything that begins after that is judged and alerted on as it happens, and crashes, restart loops and hosts out of reach alert from the start. Every night Panoptes proposes changes on the Tuning page, from what it saw and what you did with its verdicts, and none of them is applied until you accept it.

Plain HTTP on your own network is fine for trying it out. For everyday use, put it behind a reverse proxy that serves HTTPS, which passkeys also need, and keep it off the internet. [docs/sign-in.md](docs/sign-in.md) has examples for Caddy and Traefik.

## What it does

Things in a home lab break quietly. An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes is for someone who runs Home Assistant OS and a handful of Docker services, is comfortable with a Compose file, and brings their own model API key, or runs a model of their own.

Every few minutes it reads the new log lines and the state of everything it watches, strips secrets from them, groups what looks like a problem into issues and asks the model to judge the few that its own filters cannot settle. It delivers two things:

- **Alerts**, within minutes, for a new or worsening problem: a container that keeps restarting, a service that starts logging errors, a Home Assistant integration that failed to load.
- **A daily digest** of everything notable in the past day, including what was too minor for an alert, and maintenance such as an upgrade or a reboot, reported once with the issues it caused.

A quiet day sends nothing, and the same problem is not reported twice unless it gets worse or comes back. Panoptes never writes to the systems it watches and never stores raw logs.

It watches the Docker host it runs on, any other Docker host through a small read-only agent, and a Home Assistant OS instance (2026.11.1 or later), and sends to the channels you add through [Apprise](https://github.com/caronc/apprise): email, Pushover, ntfy, Telegram, a webhook and many more. The web app opens on Today, which says in one sentence whether anything needs you and shows what Panoptes did with the rest. Its other pages are the issues, one row for each real problem with the model's assessment and a suggestion of what to do; the hosts, with every service, what changed there and the jobs it runs on a schedule; the logs, redacted and never stored, with what Panoptes made of each line; Tuning, where you see why it decides as it does and change it; and the settings. An assistant or a script can ask it the same through its MCP server or `pan`, its command-line client: reading what it knows, noting what it sees and proposing changes that wait for you, never able to keep an alert from being sent.

On a day when nothing needs you it says so, and lists what it handled without you.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/today-quiet-dark.png">
  <img src="docs/images/today-quiet-light.png" alt="Today on a quiet day: nothing needs you, with three lines saying that every host was read, everything found was judged and messages get through, and an update of Home Assistant, an alert that resolved and a recreated container were handled without you.">
</picture>

The Issues page lists one row for each problem, under tabs by what to do, shaded by how far it is above its usual rate. An issue opens beside the list with the assessment, the evidence and what can be done about it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issues-dark.png">
  <img src="docs/images/issues-light.png" alt="The Issues page with the disk's issue open beside the list: the model's assessment with the likely cause and the next step, and below it what Panoptes suggests.">
</picture>

Both work on a phone, where alerts are opened.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/today-phone-dark.png">
  <img src="docs/images/today-phone-light.png" alt="Today on a phone." width="320">
</picture>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/issue-phone-dark.png">
  <img src="docs/images/issue-phone-light.png" alt="An issue on a phone." width="320">
</picture>

The Hosts page is everything watched, a panel for each host with its services, each with its last 24 hours, 7 days or 30 days. A host or a service opens beside it with what changed there and the routines Panoptes has learned, such as a nightly backup, and says when one is missed or runs far longer than usual.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hosts-dark.png">
  <img src="docs/images/hosts-light.png" alt="The Hosts page with postgres on db-1 open beside the hosts and their services: its lines and its trouble over 24 hours, its open issues and what Panoptes has been told about it.">
</picture>

The Logs page says what became of each line beside it: ignored by one of your rules, seen before, new and judged harmless by the model, or part of an issue.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logs-dark.png">
  <img src="docs/images/logs-light.png" alt="The last hour of postgres on db-1: routine connections ignored by a rule, temporary files judged harmless, and the disk warning at 22:38 marked as part of the issue that needs you.">
</picture>

Tuning is where you see why Panoptes decides as it does: its suggestions, each with the evidence for it, the facts you gave it, your ignore rules and what they matched, the severities you pinned, the quiet hours and the routines.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/tuning-dark.png">
  <img src="docs/images/tuning-light.png" alt="The Tuning page's suggestions: an ignore rule an assistant proposed, two patterns the model kept judging harmless and a nightly routine, with the evidence for them beside them.">
</picture>

Settings opens on the hub's own health, the checks `panoptes doctor` makes, each with the page that mends it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/status-dark.png">
  <img src="docs/images/status-light.png" alt="The first page of Settings: the hub is healthy with one warning, about its backups, and each check is a row with what was found.">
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
            │  web app (today, issues, hosts, logs, tuning) ──────────────────│
            └─────────────────────────────────────────────────────────────────┘
```

One image runs in two modes. The hub is the whole product: scheduler, pipeline, database and web app. An agent is a small read-only relay for each further Docker host.

## What it sends off your network

Panoptes only connects to your sources, your model provider, your notification channels and, if you add one, an outside monitor. There is no telemetry and no update check. A fresh install sends nothing to a model until you choose a provider and give it a key.

Once a provider is set up, each pass sends one request for each stream that has something worth judging. A request carries the stream's name, source and image, any notes you wrote about your setup, and for each problem its title, level, counts, times and a few redacted sample lines. Problems below the level your volume preset sends, and problems you have ignored are not sent, though Thorough also sends the first sighting of anything a stream has never logged before. [docs/privacy.md](docs/privacy.md) lists exactly what goes in a request.

The request goes to your provider's address and nowhere else. With a local model (Ollama, LM Studio, llama.cpp or vLLM) it never leaves your network, and with a cloud provider it goes over HTTPS under that provider's terms. [docs/providers.md](docs/providers.md) lists the 18 presets.

Tokens, passwords and keys are stripped from log lines before anything is stored or sent. The rules know a lot of shapes and key names, but a secret in a shape they don't know can still get through, and the privacy page says where. If you want more hidden, the Strict privacy level also swaps IP addresses, hostnames, email addresses and MAC addresses for placeholders and maps them back locally. It leaves container names and Home Assistant entity names alone.

You pay your provider per token, so the cost depends on the model and on how much Panoptes finds. The volume preset (Frugal, Balanced or Thorough) sets how often it reads and how much it sends, and a monthly cap in dollars or tokens stops the model when the month's spend reaches it. Panoptes keeps working without it. Hard rules still alert, issues are still tracked, and the backlog is sent once the cap is raised or the month turns. Only Anthropic's prices are built in, so for a dollar cap on another provider you enter its price yourself.

Alerts, the digest and notices about Panoptes itself go only to the channels you add. They carry each problem's summary (or its redacted title when there is no model), where it is, the likely cause and the next step, but never sample lines. [docs/notifications.md](docs/notifications.md) shows how each message is written.

To see all this before anything is sent, run `panoptes run-once --dry-run`. It does a real pass and prints each request it would have sent, redacted and with your privacy level applied, without calling the model. The Dry run page in Settings does the same for every pass of the hub, logging requests and notifications instead of sending them.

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

## Project status

Panoptes is young: it is before 1.0, and one person maintains it and runs it every day. Patch releases bring fixes. A minor release may change behaviour or settings, and its section of the [changelog](CHANGELOG.md) says what changed. Security fixes go into the latest release only ([SECURITY.md](SECURITY.md)).

## Community

- Questions and ideas go to [Discussions](https://github.com/grovolis/panoptes/discussions).
- Bugs go to [Issues](https://github.com/grovolis/panoptes/issues), with the output of `panoptes doctor`.
- A vulnerability goes through the private report described in [SECURITY.md](SECURITY.md), never a public issue.
- To change something, read [CONTRIBUTING.md](CONTRIBUTING.md); issues labelled [good first issue](https://github.com/grovolis/panoptes/labels/good%20first%20issue) are a place to start.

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

The web app bundles the Poppins typeface, Copyright 2020 The Poppins Project Authors, and Red Hat Mono, Copyright 2024 The Red Hat Project Authors; the website also carries Red Hat Text and Red Hat Display. All are licensed under the SIL Open Font License, version 1.1; see [OFL-Poppins.txt](web/public/fonts/OFL-Poppins.txt), [OFL.txt](web/public/fonts/OFL.txt) and [the website's OFL.txt](site/src/assets/fonts/OFL.txt).
