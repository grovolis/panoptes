<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/svg/lockup-night-ink.svg">
  <img src="docs/brand/svg/lockup-ink.svg" alt="Panoptes" width="320">
</picture>

[![CI](https://github.com/grovolis/panoptes/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/grovolis/panoptes/actions/workflows/ci.yml?query=branch%3Amain)

A self-hosted log watcher for small setups. It will read the logs and health of your Docker hosts and Home Assistant, and tell you when something needs your attention.

> [!IMPORTANT]
> **Status.** Pre-release: the hub watches the Docker host it runs on and a Home Assistant OS instance, and remembers the problems it finds, and once a model provider is set up, in the web app's setup or its settings, it has a model judge what its filters leave, within a monthly spending cap. The web app has the first-start setup, sign-in, the dashboard, the issues with the model's verdicts, the logs, the past digests, ignore rules, learning and the settings (the model provider and its key, volume and privacy, spending, notifications, the dry-run switch, watching and diagnostics), and the hub sends alerts, system notices and the daily digest to the channels set up there. Not yet useful to run beyond trying it.

## What Panoptes will do

Things in a home lab break quietly. An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes is for someone who runs Home Assistant OS and a handful of Docker services, is comfortable with a Compose file, and brings their own model API key. It will read the logs and health checks of everything they run, filter them locally, ask a language model to judge the small remainder, and remember every problem it finds. It delivers two things:

- **Alerts**, within minutes, for new or worsening problems.
- **A daily digest** of everything notable in the past 24 hours, including problems too minor for an alert.

A quiet day produces no alerts, and the same problem is not reported twice unless it gets worse or comes back. Panoptes will never write to the systems it watches, and it will not store raw logs. The full design is in [docs/specs/2026-11-10-panoptes-design.md](docs/specs/2026-11-10-panoptes-design.md).

## How it works

This is the design. Of the parts below, the hub, its database, the local Docker source, Docker hosts read through an agent, the Home Assistant source, the pipeline through issue memory and triage, the model providers and the spending cap, alerts, the daily digest and system notices through Apprise, and the web app's pages for setup, sign-in, the dashboard, issues, logs, digests, ignore rules, learning and settings exist today.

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

**What is held back.** Secrets such as tokens, passwords and keys are stripped from log lines before anything is stored or sent, at every level. The Strict privacy level also replaces IP addresses, hostnames, email addresses and MAC addresses with stable placeholders that are mapped back locally. Strict does not hide container names or Home Assistant entity names; [docs/privacy.md](docs/privacy.md) says what each level sends and what Strict leaves in.

**What it costs.** You pay your provider, per token, and what a pass costs depends on the model's price and on how much it finds. A volume preset (frugal, balanced, which is the default, or thorough) sets how often Panoptes reads and how much it sends, and a monthly cap in dollars, in tokens or both stops the model once the month's spend reaches it. Panoptes then carries on without the model: hard rules still alert, issues are still tracked, and what was left waiting is sent once the cap is raised or the month turns. Local providers cost nothing. Only Anthropic's prices are built in; for any other provider you enter the price yourself when you want a dollar cap. [docs/providers.md](docs/providers.md) explains how spend is counted.

**Notifications.** Alerts, the daily digest and notices about Panoptes itself go only to the channels you add, each to the channels you assign it, and to nothing else; with no channel added, nothing is sent. An alert holds, for each problem, the stream and source it is on, the model's summary (or, without one, its title, which for a log problem is a redacted log line), the likely cause and the next step, and a link to the issue when you give the hub's address. The digest holds a line for each problem of the period, with its stream and its summary or title, or the model's three short texts about them, and counts for each source. A message never carries sample lines. A channel's address, with the password or token in it, is sealed at rest and sent only to that service. [docs/notifications.md](docs/notifications.md) says how each message is written and sent.

**Seeing it first.** `panoptes run-once --dry-run` runs one pass and prints what it would have sent to the model, the instructions once and then each request's data, redacted and with the privacy level applied, without calling the model, using a key or changing your settings. It is otherwise a real pass: it reads the logs, so the next pass starts after them, and records and settles the issues it finds, most of which wait untriaged for a real run; a hard rule still makes its alert in Panoptes's own words, but that alert is printed instead of sent, unless a running hub sends it first. The dry-run setting does the same for every pass of the hub, which logs each request at `INFO` instead of sending it, and each notification too, and can be turned on and off in Settings, under Dry run.

## Roadmap

- [x] **Foundation.** The repository, CI, a container image for amd64 and arm64, and a hub that starts and reports healthy.
- [ ] **Watch.** The local Docker source, the pipeline through issue memory, sign-in with a password and TOTP, the setup wizard, the dashboard, issues and the logs view. No model and no notifications yet.
- [ ] **Think and tell.** Model providers and triage, the daily digest, volume and privacy settings, the spending cap, and notifications through Apprise.
- [ ] **Home Assistant.** Logs and health checks from Home Assistant OS, and detection of version changes. Built and tested over a fake; still to be checked against a real instance. See [docs/home-assistant.md](docs/home-assistant.md).
- [ ] **Agents.** A read-only agent for each further Docker host, added from the hub. Built and checked against Docker on one machine; still to be checked across two hosts. See [docs/agents.md](docs/agents.md).
- [ ] **Release.** Passkeys, reverse-proxy authentication, configuration export and import, complete documentation, the threat model, and signed `0.1.0` images.

## Running the current build

The current build watches the Docker host it runs on, any other Docker host you add through an agent, and, if you add one, a Home Assistant OS instance (version 2026.11.1 or later; [docs/home-assistant.md](docs/home-assistant.md) says how to give it a dedicated user and token, and what is read). Every five minutes it reads the new log lines and the state of each container, and the logs of Home Assistant's core, Supervisor, host and add-ons together with its repairs, integrations, devices, automations and scripts, and remembers what looks like a problem: errors and warnings grouped into one issue per kind of message, containers that keep restarting, turn unhealthy, run out of memory or exit with an error, Home Assistant's own findings about itself, and a source when it cannot be reached. Until you choose a model provider or add a notification channel it sends nothing anywhere. Once a channel is added, in the setup wizard's last step or under Settings, Notifications, it sends an alert for a new or worsening problem within a pass of seeing it, at most four an hour and one for each stream's burst, the daily digest at 08:00 and a notice when the spending cap is reached or a source is lost. Its API needs an account and a sign-in with a second factor, and the web app has the pages for both. The web app's dashboard shows what needs attention, every source and stream, the day's counts and the latest changes, and each issue has its own page with its samples, its last 24 hours and its history, where it can be muted, resolved or, for a log pattern, ignored, assessed by the model on request with a suggestion of what to do, and, for a problem to fix, copied as details for your own AI agent. The issues can be listed by status, source, level and kind; a stream's logs can be read over a range or, for a Docker container, followed live, redacted and never stored; ignore rules can be listed, added and deleted; and the learning review shows what each source took as normal, to ignore the noisy patterns before learning ends. While a source learns, the problems its logs show are listed on the Issues page but kept off the dashboard, not sent to the model and never alerted on; its health checks and crashes are reported at once, and the pages say so where it matters. Do not expose it beyond a network you trust.

From a clone of this repository:

```sh
docker compose up -d
```

On first start, and at every start until an account exists, the hub writes a new setup code to its log. The setup wizard asks for it, so that only someone who can read the hub's log can make the account. To read it:

```sh
docker compose logs panoptes
```

Look for the line `Panoptes is not set up yet. Open the web app and enter the setup code …`. The wizard then makes the account with a password and an authenticator app, shows ten one-time recovery codes to keep somewhere safe, asks whether to watch the Docker host the hub runs on and, optionally, for a Home Assistant address and token, tested before they are added, then which model provider to use, if any, and how much to send it and what to hide from it, and last a notification channel to send alerts, the digest and system notices to, with a test, which can be skipped. Nothing is saved until the authenticator's code is confirmed, so a setup left halfway starts again. Open <http://localhost:7266> and the web app shows the wizard on first start, and after that a sign-in with the password and a code from the authenticator, or a recovery code. Once signed in you can change the password, make new recovery codes, sign out, choose the model provider and its key, set how much is sent to the model and what is hidden from it, cap the month's spending, add the channels that alerts, the digest and system notices go to and send each a test, try a dry run, and change how often Panoptes reads and what it treats as a problem.

To see what it has found:

```sh
docker compose exec panoptes panoptes status
```

`panoptes status --json` prints the same as JSON, and `panoptes run-once` reads everything once now instead of waiting for the next run (add `--dry-run` to see what it would send to a model without sending it). Open <http://localhost:7266> for the dashboard; the version of the hub is at the foot of the page, with a warning when its database is unavailable.

When something is wrong, `docker compose exec panoptes panoptes doctor` checks the data volume, the database, the secret key, the backups, each source, the model provider, each notification channel, the heartbeat and the free space, and says what to fix for each that fails. It only reads: it sends nothing to a channel or a monitor, asks the provider only for its free list of models, and exits 1 when anything fails. `panoptes doctor --json` prints the same as one JSON object.

If you lose your password or your authenticator, run one of these inside the container, from a terminal on the host that runs Panoptes:

```sh
docker compose exec -it panoptes panoptes reset-password
docker compose exec -it panoptes panoptes reset-2fa
```

`reset-password` asks for a new password twice and checks it against the same rules as the web app. `panoptes reset-password --stdin` reads it from one line of standard input instead, for a script. `reset-2fa` shows a QR code and a secret for a new authenticator entry, asks for a code from it to prove it works, and then prints ten new one-time recovery codes, which replace the old ones; it also removes every passkey, which `reset-password` leaves alone. Both sign every session out and clear every lockout, so the change takes effect at once on a running hub. Anyone who can run a command in the container can do this, which is why access to Docker on the host is access to Panoptes.

[compose.yaml](compose.yaml) runs the image `ghcr.io/grovolis/panoptes:edge`, which CI builds from `main` for `linux/amd64` and `linux/arm64`. The container has a read-only root filesystem and keeps its data in the named volume `panoptes-data`; if you replace that with a bind mount, the directory must be writable by uid 10001.

**The secret key.** Panoptes seals the secrets it keeps, such as the authenticator's secret, with a key it generates into the data volume on first start. To keep a backup of the volume safe as well, set `PANOPTES_SECRET_KEY` to at least 32 characters (`openssl rand -base64 32` makes one) and keep it somewhere else. Changing or losing the key means running `reset-2fa`; [docs/secrets.md](docs/secrets.md) explains what each choice protects against.

**Backups and upgrades.** Panoptes copies its database to `/data/backups` every night and before every upgrade, keeps the latest few, and refuses to upgrade when it cannot write the copy; [docs/backups.md](docs/backups.md) explains how to restore one, upgrade and roll back.

**What mounting the Docker socket means.** Panoptes reads Docker through its socket, which the Compose file mounts. Whatever can use the socket can see everything Docker knows, including every container's environment variables, and can also start, stop and change containers: mounting it `:ro` does not make the API read-only. Panoptes itself only ever sends `GET` requests, but a flaw in it would be a flaw with that reach. To narrow it, run a socket proxy that allows only `GET` requests, remove the socket from the Compose file and set `PANOPTES_DOCKER_HOST` to the proxy's address, for example `tcp://socket-proxy:2375`. `PANOPTES_DOCKER_HOST=none` turns the Docker source off.

The container starts as root with every capability dropped except `SETUID` and `SETGID`, which it uses for one thing: to join the group that owns the socket on your host, whatever its number, and switch to uid 10001 before it does anything else. Containers labelled `panoptes.ignore=true` are not read, and Panoptes never reads its own container.

**Watching another Docker host.** On the Hosts page, **Add a Docker host** gives a Compose service for an agent to run on that host, from the same image, with a token of the host's own. The agent passes only Docker's reads that Panoptes makes on to Docker, over HTTPS behind the token, and the hub pins the agent's certificate once you have compared its fingerprint with the one in the agent's log. Keep its port to your own network or a tailnet. [docs/agents.md](docs/agents.md) explains each line of the service, the fingerprint check, how to limit who can reach the agent, and what to do when it is revoked or its certificate changes.

To stop it and remove its data volume:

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

`make setup` installs the locked dependencies, `make check` runs the linters, type checks and tests, and `make image` builds the container image as `panoptes:dev`. [docs/development.md](docs/development.md) covers the rest, and [CONTRIBUTING.md](CONTRIBUTING.md) explains how to propose a change.

## Licence

Panoptes is licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`); see [LICENSE](LICENSE). If you run a modified copy as a service that others use over a network, you must offer those users the source code of your modified version.

The web app bundles the Geist and Geist Mono typefaces, Copyright (c) 2023 Vercel, in collaboration with basement.studio, licensed under the SIL Open Font License, version 1.1; see [web/public/fonts/OFL.txt](web/public/fonts/OFL.txt).
