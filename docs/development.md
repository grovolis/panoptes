# Development

This guide covers setting up a working copy, the commands CI runs, and the conventions the code follows. The rules every change must keep are in [AGENTS.md](../AGENTS.md), and how to submit a change is in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Prerequisites

| Tool | Version | Where the version comes from |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | 0.13.7 is used for the image build | the `uv` stage of the [Dockerfile](../Dockerfile) |
| Python | 3.14, installed by uv if missing | [.python-version](../.python-version), and `requires-python` in [pyproject.toml](../pyproject.toml) |
| Node.js and npm | Node 26 | `engines` in [web/package.json](../web/package.json), which CI also reads; the image builds the web app on `node:26-alpine` |
| Docker | with the Buildx plugin | used by `make image`, `make smoke`, `make e2e` and `make lint-ci`; the Compose plugin is needed only for the README's quick start |
| Make | GNU Make; the 3.81 that ships with macOS works | the [Makefile](../Makefile) |

Python dependencies are locked in [uv.lock](../uv.lock), web dependencies in [web/package-lock.json](../web/package-lock.json) and the website's in [site/package-lock.json](../site/package-lock.json). Install from the lock files; `make setup` does.

## Commands

Run these from the repository root. CI runs the same commands, split into jobs in [.github/workflows/ci.yml](../.github/workflows/ci.yml), and also validates `compose.yaml`, so a change that passes `make check` and `make smoke` locally should pass CI's build and test jobs. A pull request that changes only Markdown files and `docs/` runs no CI at all, since nothing in the image or its tests reads them; the website builds from the pictures in `docs/`, and the next run that does go builds it with them.

```sh
make setup
make check
make build
make image
make smoke
make e2e
make audit
make screenshots
```

- `make setup` installs the locked Python, web and website dependencies (`uv sync --frozen`, and `npm ci` in `web` and in `site`).
- `make check` runs `make lint`, `make typecheck` and `make test`.
  - `make lint` runs Ruff's checks and format check, then ESLint and Prettier's check over `web`.
  - `make typecheck` runs mypy in strict mode over `src`, `tests` and `clients/cli`, and `tsc` over `web`, and `astro check` over `site`.
  - `make test` runs the Python tests with coverage, which fails below 90 %, then the tests of `pan`, the command-line client in `clients/cli`, with their own coverage, then the web tests, then the website's, which build it and read the built files. The Python tests run on all the machine's cores, then the few that measure time run by themselves; `uv run pytest tests/unit/test_config.py` still runs one file in one process, and `-m alone` or `-m "not alone"` picks either part.
- `make format` applies Ruff's fixes and formatting, and Prettier's.
- `make build` builds the web app into `web/dist`.
- `make site` builds the public website into `site/dist`, static files for any static host. It is [Astro](https://astro.build/), and no part of the image. Every word of the home page is in [site/src/content.ts](../site/src/content.ts), and the screenshots, the brand marks and the fonts are read from `docs/images/`, `docs/brand/` and `web/public/fonts/` where they are, so a picture retaken by `make screenshots` reaches the website with its next build. On a phone the page is laid out again and reads shorter: `content.ts` keeps a phone's words beside the full ones, and its tour shows the app's own phone screenshots (`today-phone`, `issue-phone`, `hosts-phone`, `logs-phone` and `tuning-phone` in [scripts/screenshots.py](../scripts/screenshots.py)). `npm --prefix site run dev` serves it with hot reload. [site/tests/built.test.mjs](../site/tests/built.test.mjs) holds the built page to what it promises: one heading and a description of a length a search result shows, its own address as the canonical one, nothing loaded from another origin, words for every picture, structured data that says what the page says, and a sitemap of the home page alone. Serve `site/dist` from any static host that answers an unknown path with `404.html`; its `_headers` file gives Cloudflare and Netlify the security headers, a content security policy that refuses every inline script and style, which the page has none of, and lets a browser keep the hashed files under `/_astro/` for good.
- `make image` builds the container image as `panoptes:dev` for the host platform, with that tag as the `IMAGE` build argument, which is the image an agent's snippet names. `make image IMAGE=<tag> PLATFORM=<platform>` builds another tag for another platform, and `make smoke` and `make e2e` take the same variables.
- `make smoke` runs [scripts/smoke.sh](../scripts/smoke.sh) against `panoptes:dev`. It starts the image with a read-only root filesystem, no capabilities and one data volume, then checks the health endpoint, the web app, the JSON 401 for an API path without a session, the JSON 401 for reading the settings without one, the user id, the version command, the error for an unwritable data directory and the error for an empty setting, and last starts it as the Compose example does (as root with only the `SETGID` and `SETUID` capabilities, here without the Docker socket) and checks that the hub's process runs as uid 10001. Then it starts the agent through `docker compose` from the snippet the hub gives an owner, with only its port moved to the loopback address, and checks that the image names itself in that snippet, that the agent logs its fingerprint, runs as uid 10001 and passes `panoptes healthcheck agent`, answers 401 without the token and `hello` with it, relays the container list, refuses what it does not relay with 404 or 405, keeps only its certificate and key in `/data`, and stays within its memory ceiling when idle (80 MiB, doubled under emulation). The unwritable data directory check starts the container detached and waits up to 30 seconds (scaled by `SMOKE_SLOWDOWN`) for it to exit. A hub that is still running then has started on a directory it cannot write to, and the check fails instead of waiting for it. If the container exits before it becomes healthy, the first check reports that it exited, with its exit code.
- `make e2e` runs [scripts/e2e.sh](../scripts/e2e.sh) against `panoptes:dev` and this machine's Docker. It starts the hub as the Compose example does, with the socket mounted, then a BusyBox container (pinned by digest) that prints one error line and exits, restarted by Docker each time, and checks seven things: the hub runs as uid 10001; `panoptes run-once` twice, 15 seconds apart, succeeds (each tried again for a while if the hub's own pass holds the lease); `panoptes status --json` lists the crasher and not Panoptes; the crasher has exactly one log issue, counted at least twice, under its template; its restart loop is an issue raised by a hard rule; a later pass raises the count and not the number of issues; `panoptes doctor --json` in the hub's container answers `"ok": true`; and a second hub without the socket stays healthy and says why it cannot read Docker. Then a third hub, with `PANOPTES_DOCKER_HOST=none` on a network of the run's own, is set up through its API, adds a host and pairs the agent started from the snippet it gave by the fingerprint the agent logged, reads the crasher as one issue of that host's source, and on revoking it removes the host while the agent refuses the old token with 403. Last, a fourth hub publishes its public listener through Caddy (pinned by digest) on the run's network, with Caddy as its trusted proxy sending the proxy secret and sign-in through a proxy set up, and the checks, run in its container, hold that no credential crosses from one port to the other, whatever `Host` says, that a proxy's user header on `/mcp` is refused, that every other web path is 404 through Caddy, that registration is not offered while it is off, and that one OAuth sign-in runs end to end through it, its grant last used from the program's address rather than Caddy's. It creates only containers, volumes, a network and a Compose project with names unique to the run, removes them however it ends (and the BusyBox and Caddy images, if it pulled them), and stops after ten minutes (`E2E_TIME_LIMIT`, in seconds) whatever it is waiting for. CI runs it on `linux/amd64` in the `e2e` job, and the `edge` image is published only if it passes.
- `make audit` runs [scripts/audit.sh](../scripts/audit.sh), which checks the locked dependencies for known vulnerabilities. See [Auditing the dependencies](#auditing-the-dependencies). It is not part of `make check`.
- `make screenshots` retakes the pictures in `docs/images/`, which the README and the docs show. [scripts/screenshots.py](../scripts/screenshots.py) builds a hub in a throwaway data directory from `tests/scene.py`, made-up hosts, issues and history on a fixed evening, serves it with the built web app and no schedule or notifier, so that nothing changes while it is photographed, and saves each page in the light and the dark theme with Playwright's Chromium, from the `screenshots` dependency group, which `make setup` and CI do not install. The pictures are the same from one run to the next, so retaking them changes only those whose screen changed. The made-up hub can be told on three days, the evening something needs the owner, the same evening with a host out of reach and a quiet day, and a picture names the day it is taken on. Run it after a change to a page the pictures show, and add a page to `SHOTS` to picture it. It never reads a real hub.
- `make tour` records the README's short tour, `docs/images/tour-light.gif` and `tour-dark.gif`, from the same made-up hub. [scripts/tour.py](../scripts/tour.py) walks a signed-in browser from Today to the disk's issue, its host and its logs, with a drawn pointer, takes a screenshot as often as the browser gives one and has ffmpeg join them, each frame kept for as long as it was on screen. It needs ffmpeg. Record it again after a change to one of those pages.
- `make demo` builds the static demo in `dist/demo`: the web app over answers recorded from the same made-up hub, with no hub behind it. [scripts/demo.py](../scripts/demo.py) walks the pages it can reach by their links, several at once and 700 at most, and Timeline under every choice of its buttons, keeps the answer to every read, and puts [scripts/demo_shim.js](../scripts/demo_shim.js) in front of the app, which answers those reads in the browser, takes the recorded read with the nearest times when a time zone asks for another, refuses every change with a sentence the app shows, sets the clock to the scene's evening and turns the service worker off. The walk takes a few minutes; `--again` builds from the last recording without one, after a change to the shim or the web app that reads nothing new. Serve the directory from any static host that answers an unknown path with `index.html`; a `_headers` file gives Cloudflare and Netlify its security headers. It holds nothing but made-up data.
- `make lint-ci` lints the workflows with actionlint, run from its container image. CI's `workflows` job runs this target, so the image is pinned once, in the [Makefile](../Makefile).

CI builds and smoke-tests both `linux/amd64` and `linux/arm64`. To check the other platform locally, build it under its own tag and point the smoke test at it. On an arm64 machine:

```sh
docker buildx build --platform linux/amd64 --load -t panoptes:dev-amd64 --build-arg IMAGE=panoptes:dev-amd64 .
SMOKE_SLOWDOWN=3 scripts/smoke.sh panoptes:dev-amd64 linux/amd64
```

The `IMAGE` build argument must be the tag: the smoke test fails an image whose `PANOPTES_IMAGE` is not the tag it is given, since an agent's snippet would then name an image the agent's host does not have. An emulated platform is several times slower. `SMOKE_SLOWDOWN`, a whole number and 1 by default, scales the script's waits and time-outs. The image's own health check keeps the timeout it ships with. CI uses 3 for its emulated arm64 run.

## Running the hub and the web app

The hub serves the API and, when `PANOPTES_WEB_DIR` points at a build, the web app. Its settings come from environment variables with the `PANOPTES_` prefix: `PANOPTES_DATA_DIR` (default `/data`), `PANOPTES_HOST` (default `0.0.0.0`), `PANOPTES_PORT` (default `7266`), `PANOPTES_LOG_LEVEL` (default `info`), `PANOPTES_WEB_DIR`, `PANOPTES_DOCKER_HOST` (default `unix:///var/run/docker.sock`; a `tcp://` address for a socket proxy, or `none` to watch no Docker), `PANOPTES_SECRET_KEY` (unset by default, when a key is generated into `secret.key` in the data directory; at least 32 characters, never echoed; see [secrets.md](secrets.md)), `PANOPTES_ALLOWED_HOSTS` (unset by default, when any host name is answered: the names the hub answers to, separated by commas, the loopback names always included; see [sign-in.md](sign-in.md#serving-the-hub-over-https)), `PANOPTES_PROXY_USER_HEADER` and `PANOPTES_PROXY_SECRET` (unset by default: sign-in through an authenticating proxy, which also needs `PANOPTES_TRUSTED_PROXIES`; see [sign-in.md](sign-in.md#signing-in-through-a-proxy)), `PANOPTES_PUBLIC_PORT` and `PANOPTES_PUBLIC_URL` (unset by default: a second port that serves only what a cloud connector needs, for a reverse proxy to publish, and the `https://` address it is published at, which the port needs; see [mcp.md](mcp.md#the-public-port-for-connectors)), `PANOPTES_LAN_URL` (unset by default: the `https://` address of the hub's own port, or an `http://` one of this machine, where OAuth is then offered too), `PANOPTES_IMAGE` (the image an agent's snippet names; the image sets it to its own reference, and a hub run from the source names `ghcr.io/grovolis/panoptes:edge`) and `PANOPTES_TRUSTED_PROXIES` (unset by default: the IP addresses or networks of reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` are believed, separated by commas). Behind a proxy that serves HTTPS it is required, since without it the page's `https://` origin does not match the hub's `http://` and every change is refused, and the proxy must pass on the original `Host` and send `X-Forwarded-Proto` and `X-Forwarded-For` (Caddy does all three by default; nginx needs `proxy_set_header Host $host;`, `proxy_set_header X-Forwarded-Proto $scheme;` and `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). List the proxy's own address rather than a whole network where you can; see [SECURITY.md](../SECURITY.md). A variable that is set must have a value: the hub refuses to start on one that is empty or only whitespace, rather than fall back to the working directory or a default, and strips whitespace around any other value. When `PANOPTES_WEB_DIR` is set, it must be a directory containing `index.html`.

The hub watches the Docker it can reach from the start. To run it on this machine without reading your own containers, add `PANOPTES_DOCKER_HOST=none`. With the same `PANOPTES_DATA_DIR`, `uv run panoptes status` prints what the hub has found and `uv run panoptes run-once` runs a pass now (`uv run panoptes run-once --dry-run` makes it a dry run, which prints the instructions and the data section of each request that triage would have sent to the model, redacted and with the privacy level applied, without a key, a call or a change to the stored dry-run setting; the issues it finds wait for a real run, and a hard rule still alerts in Panoptes's own words); both are safe beside a running hub, since only one pass runs at a time and `status` only reads.

To work on the web app with hot reload, run the hub in one terminal:

```sh
PANOPTES_DATA_DIR=data PANOPTES_HOST=127.0.0.1 uv run panoptes hub
```

and Vite's dev server in another:

```sh
npm --prefix web run dev
```

Then open the address Vite prints, <http://localhost:5173> unless that port is taken. Vite proxies `/api` to the hub on port 7266. The `data` directory is ignored by Git; delete it to start from an empty database.

To run the hub with the built web app instead, as the image does:

```sh
make build
PANOPTES_DATA_DIR=data PANOPTES_HOST=127.0.0.1 PANOPTES_WEB_DIR=web/dist uv run panoptes hub
```

and open <http://localhost:7266>.

## Layout

```
src/panoptes/           the hub
  cli.py                the command line, with the healthcheck, version and agent commands, kept light
  commands.py           the hub, run-once, status, doctor, reset-password, reset-2fa, restore,
                        export-config and import-config commands
  recovery.py           what the two reset commands change in the database, tested without a terminal
  restore.py            a copy of the database put back with the hub stopped, every grant ended
  serving.py            the hub's port and the public listener served together from one process
  doctor.py             the read-only checks of panoptes doctor
  backup.py             copies of the database: written, named, listed and pruned
  nightly.py            the nightly step: the copy, its pruning and housekeeping
  privileges.py         leaving root for uid 10001, joining the Docker socket's group on the way
  process.py            who holds the run lease, and whether that process has ended
  config.py             settings from PANOPTES_ environment variables
  crypto.py             the secret key, and secrets sealed under it
  ports.py              the rule for PANOPTES_PORT, shared with the health check, which cannot afford the settings library
  preflight.py          checks run before the hub starts: data directory, ports
  display.py            text from logs and systems made safe to print
  errors.py             the plain startup errors, and unexpected ones logged by their type
  agent/                the agent: its certificate and key, the read-only relay, its server, and the
                        Compose snippet the hub gives for it
  api/                  the FastAPI app: the security headers, the host check and forwarded headers,
                        guard.py, the middleware every /api/ request passes (session, origin, CSRF
                        token, sign-in, body size), sign-in, passkeys and the account, the setup
                        wizard and restore, and one module for each page's routes: the dashboard,
                        issues and their problems, what changed, logs, maintenance, digests,
                        learning, tuning, sources and hosts, settings, the doctor's checks, the
                        model, notifications, the heartbeat, the export, diagnostics, and the
                        tokens of programs (access.py), the authorisation server's endpoints
                        (oauth.py, behind oauth_gate.py) and the consent page's (consent.py); also
                        the health endpoint, static file serving and public_app.py, the app of the
                        public listener
  oauth/                OAuth with the hub as its own authorisation server: the discovery documents,
                        the allowlist of clients, reading a client's registration, the requests
                        waiting for consent and the provider that issues codes and tokens
  db/                   the SQLite engine, the tables in schema.py and the Alembic migrations
  model/                the provider presets, as data (see providers.md), the adapters
                        that call Anthropic and OpenAI-compatible APIs, spend and the caps, the cost
                        preview and the model's status
  auth/                 credentials: password rules and Argon2id hashing, the bundled list of common
                        passwords, TOTP, recovery and setup codes, sign-in throttling, session tokens,
                        the passkey ceremonies and the settings for sign-in through a proxy
  store/                what the watcher reads and writes in the database: the account, sessions and
                        passkeys, the sealed secrets, the settings, the pipeline's rows, the views
                        behind the pages, the owner's actions, notifications, maintenance windows,
                        the Strict placeholders and nightly housekeeping; read.py is what the status
                        command reads
  pipeline/             the pure stages that turn log lines into events: cleaning, joining, levels,
                        redaction (its rules are in pipeline/redaction/), fingerprints,
                        the choice of candidates, the issue lifecycle, the observations
                        from a container's state and maintenance; runner.py takes one pass through
                        them all, and scheduler.py runs a pass at start and then on an interval
  triage/               what becomes of a problem once found: the severity, the request to the model,
                        the reading of its verdicts, the topic tidy-up, the suggestions, the Strict
                        privacy level (see privacy.md), phase.py, the triage step of a pass, and
                        dryrun.py, what a dry run prints or logs
  digest/               the daily digest: when it is due, what it holds, its request and its making
  notify/               notifications: channel addresses, messages and their rendering, sending
                        through Apprise, the courier, alert planning, notices, the heartbeat and
                        the notifier's loop
  rebuild/              the configuration file: reading and checking it, exporting and restoring
  mcp/                  the MCP server at /mcp and the tools (tools/), resources and prompt it
                        offers, each shown and used only by grants whose scopes allow it, the
                        models of its results, how each result is labelled, hidden by a grant's
                        own aliases and kept to a budget, and the record of every call
  sources/              what the watcher reads: the contract every source meets, Docker, a Docker host
                        read through an agent, Home Assistant and its health checks, and local.py,
                        which opens the sources from the database
tests/unit/             tests of single modules
tests/integration/      tests against a real SQLite database and the HTTP app
tests/corpus/           synthetic log lines, with the answer each should get
tests/scene.py          the made-up hub the screenshots are taken from
tests/scene_logs.py     its hosts' made-up logs, written when the Logs page reads them
tests/fakes/            fake APIs of the systems Panoptes reads and calls: Docker, Home Assistant,
                        the agent served over the fake Docker, the model providers, the notification
                        channels (a webhook and an SMTP server), a software passkey and a program
                        reaching /mcp through the MCP SDK's client
web/                    the web app: TypeScript, Preact and Vite, with its tests in web/src
site/                   the public website: Astro, built to static files, with its tests in site/tests
scripts/smoke.sh        runs a built image and its agent under the documented restrictions and checks them
scripts/e2e.sh          runs a built image beside a crashing container, directly and through an agent,
                        and checks the issues; then a hub behind Caddy, and checks its two ports
scripts/audit.sh        checks the locked dependencies against known vulnerabilities (make audit)
scripts/screenshots.py  takes the pictures in docs/images/ from a made-up hub (make screenshots)
scripts/tour.py         records the README's tour GIFs from the same made-up hub (make tour)
scripts/demo.py         builds the static demo from the same made-up hub (make demo)
scripts/mcp_costs.py    measures what an MCP session costs on the wire over the made-up hub, as
                        docs/mcp.md reports it
scripts/scene_hub.py    the made-up hub the screenshots and the measurement share
audit-exceptions.toml   the advisories the audit accepts, each with a reason and a review date
docs/specs/             the design for the first release
docs/agents.md          watching another machine's Docker through an agent
docs/backups.md         the nightly copies, upgrades, rolling back and rebuilding from an exported file
docs/development.md     this guide
docs/home-assistant.md  setting up Home Assistant, what is read and each health check
docs/mcp.md             connecting an assistant or a script: tokens, scopes, the tools, the record
docs/notifications.md   channels, how messages are written and sent, and the heartbeat
docs/privacy.md         what each privacy level sends, and what Strict does not hide
docs/providers.md       the model providers and where each preset's values came from
docs/secrets.md         the secrets kept sealed and the key that seals them
docs/sign-in.md         passkeys, serving the hub over HTTPS and signing in through a proxy
docs/threat-model.md    what Panoptes protects, from whom, and the controls at each boundary
.github/workflows/      CI, the release, CodeQL and dependency review
Dockerfile              the image
compose.yaml            the quick-start file users copy
```

## Releasing

A release is published by pushing a version tag; nothing is pushed to the registry by hand.

1. On a branch, set the version in `pyproject.toml` and in `pan`'s `clients/cli/pyproject.toml`, the same in both, and run `uv lock`: `0.1.0` for a release, or `0.1.0rc1` for its first release candidate (Python's spelling of `0.1.0-rc.1`). The hub reports this version in `panoptes version` and the web app's footer.
2. For a release, move what `CHANGELOG.md` lists under Unreleased into a section `## [0.1.0] - <date>`. A release candidate needs no section of its own.
   For a release, also move the image the documents name: `compose.yaml` runs `ghcr.io/grovolis/panoptes:<major>.<minor>`, and its agent example, `README.md`'s quick start, `SECURITY.md`'s verify commands and `docs/agents.md` name the minor tag or the exact version.
3. Merge the pull request, then tag the merged commit of `main` and push the tag: `git tag v0.1.0 <commit>` and `git push origin v0.1.0` (or `v0.1.0-rc.1`).

`.github/workflows/release.yml` then checks that the tag is `vX.Y.Z` or `vX.Y.Z-rc.N`, that its commit is on `main`, that `pyproject.toml` and `clients/cli/pyproject.toml` both carry its version and, for a release, that the changelog has its section, that `compose.yaml` runs the release's minor tag and that none of those documents names an image of another version (`scripts/release_version.py`, which says what to put right when one is wrong). It runs every check of `ci.yml` on that commit unless CI already passed on it as a push to `main`, which is the usual case, and in either case audits the dependencies again. It refuses a version already in the registry, builds both platforms and pushes `ghcr.io/grovolis/panoptes:<version>` alone, smoke-tests the pushed image and scans it for fixable vulnerabilities, writes an SPDX SBOM, attests the SBOM and the build's provenance with GitHub's attestations, signs the image with cosign under the workflow's own identity, and verifies the signature and both attestations with the commands in [SECURITY.md](../SECURITY.md). Before the signing, it builds `pan`'s wheel, checks that it carries the release's version and the licence, installs it with `uv tool install` in an environment of its own, runs `pan --version`, and checks that `pan status` signed in nowhere exits 3; the job that signs waits for it, attests the wheel's provenance and verifies that attestation with the others. Only then does a release move `<major>.<minor>` and `latest` to it and publish the GitHub Release, with the changelog's section, the digest, the verify commands, the SBOM and `pan`'s wheel with its SHA-256; a release candidate gets its own tag alone and a Release marked as a pre-release. An agent's snippet in a released image names its exact version, never a moving tag.

When the smoke test, `pan`'s wheel, the attestations, the signature or their verification fail, the registry has the version's tag and nothing else: `latest` and the minor tag still point at the release before, and there is no GitHub Release. Fix the cause and release a new version (`0.1.1`, or the next release candidate): the workflow refuses a version that is already published, so a version tag is never pushed again, and starting a finished run again fails at once. Releases go one at a time, in the order their tags were pushed. The SBOM is written in a job that can only read the registry, and only the job that signs can sign, and only the last job can write the GitHub Release.

The check that the tag's commit is on `main` runs in the workflow of the tagged commit itself, so two settings of the repository back it: a tag ruleset, Release tags, lets only an administrator create, move or delete a `v*` tag, and the `sign` and `release` jobs run in the `release` environment, which only a `v*` tag may deploy to.

Run by hand from the Actions tab, the workflow runs every check (or, on a commit of `main` that CI passed, only the audit) and builds both platforms and `pan`'s wheel, which shows that a release would build, and pushes, signs and releases nothing.

## Auditing the dependencies

`make audit` checks what the lock files pin against the published advisories. For Python it exports `uv.lock` with `uv export` and runs `pip-audit` over it (through `uvx`, so it is not a dependency of the project), failing on any known vulnerability. For the web app it runs `npm audit`, failing on a high or critical advisory. It needs the network. It is not part of `make check`, so that an advisory published overnight does not fail unrelated work, and CI runs it as its own `audit` job.

The first answer to a finding is to upgrade the dependency, then to run `make check`. If no fixed version exists and the advisory cannot reach Panoptes (the vulnerable code is never called, or the package is not shipped), add an entry to [audit-exceptions.toml](../audit-exceptions.toml):

```toml
[[exception]]
id = "GHSA-xxxx-xxxx-xxxx"
ecosystem = "pypi"
reason = "Why Panoptes is not affected, in a sentence a reviewer can check."
review_by = 2027-03-01
```

`id` is the advisory's own identifier as the audit prints it, `ecosystem` is `pypi` or `npm`, and `review_by` is a TOML date a few months away. An exception past its date makes `make audit` fail again, so that someone looks at it and either removes it or writes a new date with a fresh reason. Name each exception in the pull request that adds it.

## The common-password list

`src/panoptes/auth/common-passwords.txt` is the list that passwords are checked against, offline, when an account is made or its password changed. It is built from two files of [SecLists](https://github.com/danielmiessler/SecLists), which is MIT licensed (Copyright (c) 2018 Daniel Miessler; its notice ships beside the list as `common-passwords-LICENSE.txt`): `Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt` and `Passwords/Common-Credentials/10k-most-common.txt`, as they were at commit `b68489393c7a9bc20f15947b63509a9cbeeb3f92`. Only entries of 12 characters or more are kept, since shorter passwords are refused for their length, lower-cased because the check ignores case, de-duplicated and sorted, one per line. The loader reads every line, so the file has no header.

To rebuild it, download the two files into an empty directory outside the repository and run, from that directory:

```sh
cat xato-net-10-million-passwords-1000000.txt 10k-most-common.txt \
  | LC_ALL=C awk 'length($0) >= 12 { print tolower($0) }' | LC_ALL=C sort -u \
  > /path/to/panoptes/src/panoptes/auth/common-passwords.txt
```

The raw downloads are not committed.

## Migrations

The database schema is managed by Alembic. The hub upgrades the database to the newest revision every time it starts, before it serves anything, and refuses to start on a database whose revision it does not know, which is what happens when a newer Panoptes wrote it. There is no `alembic.ini`; the configuration is built in [src/panoptes/db/migrate.py](../src/panoptes/db/migrate.py).

The tables are declared as SQLAlchemy Core metadata in [src/panoptes/db/schema.py](../src/panoptes/db/schema.py), which the code uses to build its queries. The migrations are not generated from it. To change the schema, edit `schema.py`, then write the next migration by hand with Alembic's `op` functions. A migration never imports `schema.py`, because it is a frozen record of what it did and the module moves on. [tests/integration/test_schema.py](../tests/integration/test_schema.py) keeps the two in step: it migrates an empty database, reflects it, and fails on any difference from the declared tables in either direction, down to column types, nullability, defaults, keys, indexes and `ON DELETE` rules, so a change made in only one of the two fails the build.

To add a migration, add a file to [src/panoptes/db/migrations/versions/](../src/panoptes/db/migrations/versions/) named after the next revision number and what it does, for example `0004_add_digests.py`. Follow the layout of [script.py.mako](../src/panoptes/db/migrations/script.py.mako): set `revision` to the new number as a string and `down_revision` to the previous one, write `upgrade()` with Alembic's `op` functions and `downgrade()` to undo it, dropping in the reverse order. Revisions are numbered in sequence, so a migration on a branch that falls behind `main` must be renumbered before it merges. Migrations ship inside the package, so the smoke test proves the image can find them. Add the tables a feature needs in the same change as the feature, and test the migration in `tests/integration/test_migrate.py` and `tests/integration/test_schema.py`.

Tables keyed by `id` use SQLite's `AUTOINCREMENT` (`sqlite_autoincrement=True` in both `schema.py` and the migration), because ids are shown to users and passed back to commands, and an id must never be given to a second row. A foreign key column that does not lead the primary key or an index gets an index of its own, so that a cascade does not scan the child table.

SQLite enforces foreign keys only on connections that ask for it, and the engine in [src/panoptes/db/engine.py](../src/panoptes/db/engine.py) does, so a test of a cascade must use that engine and not a bare connection.

## Tests

Behaviour is added test-first, and a change without a test needs a reason in the pull request.

What is tested today:

- **Unit tests** in `tests/unit` cover settings, the pre-start checks and the command line, including the plain one-sentence errors for a bad setting, a busy port and an unwritable data directory, and the pipeline stages that clean and join log lines, detect their level and strip secrets from them.
- **API tests** in `tests/integration/test_auth_api.py`, `test_guard.py`, `test_setup_api.py` and `test_settings_api.py` sign in through the HTTP app against a real database. The `account` fixture makes the owner's account through the store with a known authenticator secret, `tests/accounts.py` has the helpers that compute its codes and send the CSRF token as a page would, and the app reads a `clock` fixture the test moves by hand, so that lockouts and session timeouts are tested without waiting. `test_guard.py` walks every route the app registers under `/api/` and requires a 401 without a session for each one not in `PUBLIC`, so that a new route is covered without a new test. `test_auth_journey.py` is one end-to-end test without a browser: from a hub that has just started, through the setup wizard with the code read from the log, the Docker step over the fake Docker, sign-in with an authenticator code and a recovery code, to a lockout that the clock is moved past. `test_views.py`, `test_dashboard_api.py` and `test_issues_api.py` cover what the dashboard and the issue pages read, from rows that `tests/seed.py` writes straight into the database: each state of the verdict (no source, no run finished, a source out of reach, quiet), the order of the needs list, what it leaves out and its cap, every stream with its heartbeat and state, the day's funnel, the recent activity as plain text however a container is named, the issue list's filters and pages, an issue's 24 hours with the empty ones as zeros, and a plain 422 or 404 for each parameter or id that is wrong. `test_issue_actions_api.py` and `test_ignore_rules_api.py` cover what the owner does to an issue and the ignore rules: a mute that lapses on the clock and one that lasts until unmuted, pins and their history, a resolved issue that comes back on the next pass, an ignored pattern that stops counting on the next pass, each action changing only its own issue, every refusal as a plain sentence, and the CSRF token on every change. `test_logs_api.py` covers the logs view's route over the fake Docker: the last 15 minutes by default, a range and a live tail from a position, a trace as one event, a secret redacted and a filter that cannot find it, a window or a cut read that starts inside an event (a value on the line after its key, a private key block) showing none of it, the parts of a long line counted in Docker's tail, the time limit and the limit on reads at once, the newest events kept up to the limit, how many matched and whether the read was cut, the levels the lines are narrowed to, positions as strings, each bound refused with a 422, a stream gone, unreadable or out of reach, and only `GET` reaching Docker. `test_first_look.py` covers the first look: made once a host's first read is judged or an hour after it, once for each host, with what needs the owner and the counts of the rest, what an alert told left out, held by the hourly cap, and the healthy message for a host with nothing wrong; `test_first_look_journey.py` follows a new hub from its first read to the first look and the first alert on what began after it. `test_watch_journey.py` is milestone 2's "done when" without a browser: signed in, with three containers running and one crashing in a loop on the fake Docker, two passes leave every stream on the dashboard with its heartbeat, the funnel counted, and one log issue and one restart loop for the crasher, and a third pass counts more without adding an issue. Its clock runs a little behind the wall clock, since the Docker source holds back lines stamped ahead of it.
- **Corpora** in `tests/corpus` are lists of log lines, each paired with the result the code must give. `levels.py` holds the lines for level detection, grouped by the rule they exercise and including near misses that a naive rule would get wrong. `fingerprints.py` holds groups of lines that are the same problem with different identifiers, which must share one template, and no two groups may (a group of several lines is fed through `to_events` and must come out as one event): a change to the masks needs a group or a line there, and the near misses that differ in one word are what stop a mask from merging problems. A corpus is synthetic: every line is written by hand in the style of the software it imitates, with invented hosts, names and numbers, and never copied from a real system. To fix a misread line, add it to the corpus first, then change the code.

  `secrets.py` holds lines with secrets in them, each with the substrings that must not survive redaction, and lines that must come back unchanged because a sensitive word in them is only a word. Its secrets have the shape of the real formats (the right prefix, length and alphabet) but are visibly fake, and none is written out in the file. Each is built when the module is imported, from a prefix joined to a repeated or made-up body, and armour lines such as a private key's are assembled from pieces. That keeps every committed line clear of the patterns that Gitleaks in CI, and GitHub's push protection once the repository is public, look for. The lines are grouped by what they test, and each group of secrets has near misses beside it in `KEEP`: lines that a rule could wrongly change, such as `failed to refresh token: connection refused` or `docker run -u 1000:1000`. Write new cases the same way, and run the scan before you push (see the `secrets` job in [.github/workflows/ci.yml](../.github/workflows/ci.yml)).

  The pipeline tests also run a 200 kB line of pathological input through each stage and require it to finish well inside a second, so a new pattern needs a case there: the rule's own start, repeated, and joined by each character that its run can hold. The redaction tests run thousands of generated strings as well, built from secret-shaped fragments, look-alike letters and control characters, and require that redaction never raises and that redacting its own output changes nothing; a second run of generated text made only of secret shapes and rule words, side by side, checks that one call always reaches that fixed point. A third appends a sensitive pair to each generated string, joined on in every way a log joins pairs, and requires that its value is gone: whatever a text ends in, no rule may read past it in a way that hides the pair that follows.

  `tests/unit/pipeline/test_redact_matrix.py` is the test that catches one redaction rule leaking through another. Where the corpus holds the lines someone thought of, the matrix generates the combinations nobody wrote down: every spelling of a key with every separator, way of writing a value, prefix and follower; a value with each punctuation character at its start, inside it and at its end; every token shape touching every other, with every punctuation character between; `Bearer` and `Basic` in each case with everything that can follow them; every tool with every way of writing its password flag, in commands chained with and without blanks; every ordinary word after every kind of key; and a second pair after every kind of value, kept or redacted, with every joiner between them. For each of about 350,000 lines it asserts that no stretch of the secret is left, and a failure lists the combinations by class. A combination that is a known gap is excluded by name, with the reason beside it, never by narrowing a generator. A change to a rule needs a row in the matrix, and a new rule needs its own.

  What the redaction stage does is set out at the top of `src/panoptes/pipeline/redact.py`. Its known gaps are deliberate and worth knowing when you read a sample: a separator that is URL- or HTML-encoded (`password%3Dx`, `password=&quot;x&quot;`) is not seen as one; a bare `-p x` with no recognisable tool before it is not a password flag; a secret that is exactly `null`, `none`, `nil` or `undefined` is taken for the absence of one; an unquoted value with spaces loses only its first word unless ordinary words lead up to it, and an unquoted value loses the text that touches it up to the next space (`password=x,user=y` loses `user=y` too), since a password may hold any punctuation; a key written straight after a provider token with nothing between them is read as part of the token, so its value is seen only if another rule finds it; and an extra redaction pattern that backtracks catastrophically could stall a run, since `re` has no time limit (there is no way yet to supply one; the patterns of ignore rules, which the owner does write, are matched with the `regex` module and given 50 ms on each event and one second in all for each run, and one that runs out of either is passed over for the rest of the run and marked on its rule).

  A secret given to a database command rather than to a flag or a key is not seen either: `CONFIG SET requirepass x`, `PASSWORD('x')` inside a statement, `db.changeUserPassword('app', 'x')`, an unquoted new password after `mysqladmin … password`, and a password inside a command line nested in another (`ssh u@h "mysql -p'x'"`). In a JSON or Python list of arguments a known tool's own password flags are seen, but a generic flag's value in the next item and a database command's operand are not. A secret given on standard input (`docker login --password-stdin <<< x`), after a key written as plain words (`rclone … secret_access_key x`), or after `AUTH LOGIN` with a user name before it (`smtp: AUTH LOGIN user x`) is not seen either.

  Fuzzing with random strings of rule words finds a few lines where one rule hides a secret from another. All of them are strings no program writes, of five kinds:
  - scheme words chained as keys (`Bearer=> basic= x`);
  - an SMTP or SQL phrase standing where a flag's value would be (`--token AUTH LOGIN x`);
  - an escaped or lone quote as a flag's value (`--token \" x`);
  - a flag glued to punctuation or to another flag (`-U--password x`);
  - a separator, a bracket or a kept count standing between a name and its value (`--tokens 3 = "x"`, `DB_PASSWORD:= ( x`).

  They come from rules that read the same words differently. Each new rule is checked against the lines that real tools and logs write, which redact as before or better.

  Redaction works on one event at a time, as the joiner made it. A value on the lines after its key is redacted when those lines join the key's event: indented under a secret key that ends its line, wherever the key stands on it (`ERROR invalid settings: smtp_password:` above `  x`), or under a token name that does (`ERROR refresh_token:`, `access_token:`, `session_id:`, `X-Auth-Token:` or a cookie header such as `Cookie:`: a prose key that says more than one word, or a cookie), inside a sensitive XML element left open whose tag leads onto the following lines of the event (blank or one word after the tag on its line, and plain `name="value"` attributes), or inside a private key block, which the joiner keeps together across events. Its gaps:
  - The block rule covers secret-class keys and token names only. A bare word that ends its line keeps the indented value below it unless it starts the line: `ERROR token:`, `ERROR session:` or `ERROR key:` above `  x`, as `could not read token:` keeps the stack trace below it, since a sentence ends in those words as readily as a key does. The other way round, a token name that ends a line takes the indented lines below it even when they are a stack trace (`ERROR failed to renew refresh_token:` above `  File ...`): it fails safe, and costs context in the sample.
  - A sensitive element left open on a single line is usually text that reads like a tag (`Vec<Token>`, `--password <password> [options]`), so only what is glued to the tag goes, once every other rule has settled on the line (`<password>x more` loses `x`, as does `<password>x` whose close came on the next, unindented, line), with the word after an ordinary word, a flag or a sensitive word (`<password>basic x`); the words after that are kept. What the other rules leave of the glued text goes too, whatever it is made of, so a pair glued to the tag (`<password>id=x`) loses its key as well. An open sensitive element followed by another element's closing tag (`<password>`, `  x`, `  </config>`, or `<password>x</config>`) is not read as open either.
  - Parked for a later round: on one line, a value in CDATA under a secret tag that is never closed (`<password><![CDATA[x]]>`) is kept, as is one that holds tags of its own (`<password><![CDATA[a<b>x</b>]]>`) or is empty with text after it (`<password><![CDATA[]]>x`), and punctuation glued to a tag-like word goes (`missing <token>.` loses its full stop); across lines, a tag followed by `<![CDATA[`, by another tag or a comment, by two words, or carrying a bare or unquoted attribute (`<password hidden>`, `<password type=text>`) does not take the value on the lines below.
  - The joiner keeps a private key block together only from an armour line to its END: the lines between must be a base64 word of 16 characters or more, a padded word, a blank line, a `Proc-Type`, `DEK-Info` or `Comment` header, or a line with five dashes, each with any prefix and a blank before the word. So it does not when the armour's blank line carries the logger's prefix (every PGP private key block, and keys with `Proc-Type` and `DEK-Info` headers), when the prefix has no blank before the body (`<3>`, `msg=`, `{"log":"`), when the last body line is shorter than 16 characters with no padding (that line alone is stored), or when the block runs past 128 lines. The other way round, a message that quotes a BEGIN line with no END takes the following lines that end in a 16-character word of the base64 alphabet (a path, a trace id) into its event.
  - A logger that puts its own level on every line makes each line an event of its own, so a value on a later line is redacted only where its own line shows it is one: a YAML list or an unindented value under a key on the line before is kept.
  - A key with a word between it and its colon (`password was:`) is not a key at all, and a rule that reads a key as its own credential (`curl -u password:`) leaves no key for the lines below it.
- **Integration tests** in `tests/integration` run migrations against real SQLite files in a temporary directory and exercise the HTTP app: the health endpoint (including a 503 when the database is unavailable), static files and the single-page app fallback, and the JSON 404 for unknown API paths. The Docker source is tested against the fake Docker Engine API in `tests/fakes/docker.py`, which keeps containers in memory and serves their logs with Docker's own framing, a chunk at a time, through a transport that hands the body over as a socket would (httpx's own ASGI transport collects the whole body first, which would hide a reader that does the same). The tests check that only `GET` requests are sent, that a 10 MB line is cut without being held in memory, that a read resumes from its checkpoint without losing or repeating a line, even when stdout and stderr are stored out of timestamp order across the two as Docker stores them, that a long line split into parts as Docker splits it reads as written, and that each failure is one plain sentence. `test_runner.py` runs whole passes of the pipeline over the fake and a migrated database, with the time of each pass given: the hub's health check answered while a capped batch is worked on, the caps on new issues and on pattern rows, a catch-up read that is not a flood and not a silence, samples stored once and cut at 8 KiB, a connection to Docker that fails and ends the source's pass, one container whose log read fails while the others are read on every pass, lines stamped ahead of the clock that neither hold the stream nor count twice, the funnel counts, issues counted and not repeated, samples, ignore rules (one whose pattern runs out of time on a line or of its budget across the pass, or cannot be used, is passed over for the rest of the pass and marked, while the others still apply), every observation, a flood cut short and resumed, a source that is unreachable and comes back without losing a line, a failing stream or source that leaves the others alone, a clock set back, the run lease (a pass that finds another in progress touches nothing, an expired or senseless lease is taken over, the lease is renewed after each stream and a pass that loses it stops), two overlapping passes without the lease that still count each line once, a checkpoint the source rejects, and that no secret of the redaction corpus, each case written line by line behind a log prefix, reaches the database file or its write-ahead log. `test_pipeline_corpora.py` takes the corpora as the pipeline sees them, through the fake's framing on both output streams: every secret case behind several log prefixes, private keys whose every line carries a level, the fingerprint groups one issue each, a trace on stderr that stdout writes into, and a busy container read for the first time.
  `test_scheduler.py` drives the scheduler with a fake clock (a pass at start and one per interval, a skipped tick while a pass overruns, a failing pass logged without its message, `stop` waiting up to five seconds for the pass in progress and then cutting it short, its lease given up) and starts the app's lifespan against a Docker that never answers, which must not delay serving or stopping, and with a lease left by a predecessor that has ended, which it takes back, or by a live process, which it leaves alone. `tests/unit/test_process.py` covers how a lease's holder is known to have ended. The lifespan is also started against a missing socket, with Docker turned off, and against the fake Docker. The tests' settings turn the Docker source off, so that no test ever reads the Docker of the machine it runs on.
- **Unit tests of the commands and privileges**: `tests/unit/test_cli_status.py` runs `status` and `run-once` against a database filled by hand, including control characters in names and a database file that may not be written, and checks that importing the command line loads none of the heavy modules. `tests/unit/test_recovery.py` runs the two recovery functions against a migrated database with the `account` fixture, and `tests/unit/test_cli_recovery.py` runs `reset-password` and `reset-2fa` through `main` with the standard input, `getpass` and `input` replaced and the new authenticator secret fixed, so that no terminal is needed. `tests/unit/test_privileges.py` replaces the `os` functions with a fake that applies root's rules, and checks the order of the calls and that a process that could regain root refuses to run.
- **The think journey**, `tests/integration/test_think_journey.py`, is milestone 3's end-to-end test of what the hub does by itself, through the HTTP app over the fake Docker and the fake Anthropic API (`fake_anthropic` in `tests/conftest.py`, whose replies a test scripts with `Verdicts`, `WithUsage`, `Status` and `Delay`, and which stands in for the provider's address). It sets the provider and key through the settings routes, then runs passes on a clock the test moves: a crashing container is one request and one alert, and its repeats are neither; a log line telling the model to ignore everything leaves a hard rule's alert alone; a cap set at one cent and reached by the first call (the fake reports exactly that usage) leaves the next pass untriaged, with the gate `capped` and one cap event, until the cap is raised; and a dry run calls nothing, in the hub's passes (logged at INFO) and in `run-once --dry-run` (printed, with no key in it).
- **The later journeys** walk the owner's way through the HTTP app on the test's clock in the same manner, each checking that no secret it handles reaches a response, a log record at DEBUG or the data directory: `test_tell_journey.py` the alerts, the digest and a cap's notice over `FakeWebhook` and `FakeSmtp`; `test_configure_journey.py` the provider and its key chosen on the settings routes; `test_ha_journey.py` Home Assistant added in the wizard and read over the fake Home Assistant; `test_agent_journey.py` a Docker host added, paired, read through the served agent and revoked; `test_passkey_journey.py` passkeys added, used and removed with `SoftAuthenticator`; `test_proxy_journey.py` sign-in through a proxy; `test_months_journey.py` the heartbeat, the nightly copy, housekeeping, `doctor`'s checks and a pre-migration copy; `test_rebuild_journey.py` a hub exported and restored onto a fresh one; and `test_maintenance_journey.py` a Docker upgrade whose fallout is held and settled into one message.
- **Web tests** in `web/src` run with Vitest and Testing Library in jsdom, one file beside each screen. `test-helpers.ts` stubs `fetch` with one reply for each `METHOD /path` (or a list, answered in turn), and records each request so that a test can check its body and its `X-CSRF-Token` header. `test-setup.ts` puts the address back to `/` after each test, and a test that opens a page sets the address first with `history.replaceState`. The tests cover the wizard step by step, sign-in and its lockout message, a 401 from any protected call returning to sign-in (and several at once reading the sign-in state once), the CSRF token a sign-in after sign-out sends, every path showing sign-in while signed out, each page inside the frame and an unknown one, the frame's bar along the top and, on a phone, the bar floating along the bottom, the box that jumps to a page by name, the pane that opens beside a list, the charts and their text for a screen reader, the router's links and parameters, how times are written, the settings form with the hub's field errors under each field, and that text from the API (a Docker name, say) is shown as text and never as markup.
- **The smoke test** runs the built image as users will run it, and **the end-to-end test** runs it against a real Docker beside a crashing container.

Coverage of the Python package must stay at 90 % or above.

The design's test plan (section 14 of the [design](specs/2026-11-10-panoptes-design.md)) adds suites as the features arrive. The corpora for level detection, redaction and fingerprinting are here, and so is the issue lifecycle as a state machine, in `tests/unit/pipeline/test_lifecycle.py`, which runs seeded random sequences of observations, quiet runs and triage against it. The provider adapters are tested in `tests/integration/test_anthropic_adapter.py` and `test_openai_adapter.py` against fake Anthropic and OpenAI-compatible APIs (`tests/fakes/anthropic.py` and `openai.py`), served on a free local port so that each SDK reaches them over HTTP: the shape of each request for every structured-output capability and way of sending a key, the usage and reported cost read back, refusals and truncation, and every failure mapped to its kind without the key in its text or the logs. The Home Assistant source is tested against a fake Home Assistant OS in `tests/fakes/home_assistant.py`, its REST and WebSocket APIs with the traps a real instance has, and a Docker host read through an agent against the real relay served over TLS in front of the fake Docker (`tests/fakes/agent.py`). The build uses fakes only and needs no real credentials. Every fixture is synthetic: never paste real log lines, hostnames, addresses or tokens into a test.
