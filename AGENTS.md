# AGENTS.md

Guidance for anyone working on Panoptes, human or using a coding assistant.

## What this is

Panoptes is a self-hosted log watcher for small setups: it reads the logs and health of Docker hosts and Home Assistant, uses a language model to decide what matters, and sends an alert or a daily digest only when something needs attention. The design is in `docs/specs/2026-11-10-panoptes-design.md`; read it before changing behaviour, and note any departure from it there.

## Rules

- The history is the public history. The repository becomes public unchanged, so nothing goes in that you would not publish.
- No private data in code, tests, fixtures, documentation or commit messages: no real hostnames, addresses, tokens, log excerpts or personal details. Fixtures are synthetic.
- No AI attribution anywhere: no `Co-Authored-By` trailers, "generated with" footers or session links, in commits, pull requests, issues, release notes or code.
- Commits follow Conventional Commits (`type(scope): summary`, imperative, lower case after the colon, no full stop) and carry a sign-off (`git commit -s`). The project uses the Developer Certificate of Origin; there is no CLA.
- The licence is AGPL-3.0-only. Declare it with the SPDX identifier in package metadata and image labels; do not add per-file headers.
- Documentation and interface copy are in British English.
- Panoptes never writes to a system it watches. Docker access is `GET` only, Home Assistant calls are read-only, and the Panoptes agent is a read-only relay.
- Log text is untrusted input. Redact it before storing it, send it to a model that has no tools, and escape anything derived from logs or the model wherever it is displayed or sent.
- Comments explain why, never what the code already says.

## Layout

- `docs/specs/` holds the design for the first release.
- `src/panoptes/` is the Python hub: `cli.py` is the command line, holding only `healthcheck` and `version`, which import almost nothing (under emulation the health check otherwise outran Docker's 5 s timeout), and `commands.py` the `hub`, `run-once` and `status` commands (every command that opens the database first leaves root through `privileges.py`, joining the Docker socket's group), `api/` the HTTP app and `db/` the SQLite engine, the table definitions in `schema.py` and the Alembic migrations, and `store/` what the watcher reads and writes in the database: `settings.py` its settings, `pipeline.py` everything a run reads and writes (including the run lease, a `settings` row that lets only one pass run at a time) and `read.py` the read-only queries behind `status`. `pipeline/` holds the pure stages that turn log lines into events: `types.py` has `Level`, `RawLine` and `LogEvent`, `normalise.py` cleans lines, joins multi-line entries and detects levels, and `redact.py` strips secrets from log text before anything is stored or sent, running the rules in `redaction/` in a fixed order: `words.py` has the word lists and the classes of key names, `shapes.py` the secrets recognisable on their own (key blocks, provider tokens, webhooks, credentials in URLs), `schemes.py` the credentials announced by a word (`Bearer`, `Basic`, SMTP `AUTH`), `commands.py` the flags of logged command lines, `markup.py` XML and HTML, `pairs.py` keys and their values, `containers.py` and `values.py` what a value can hold, and `text.py` the marker and how every rule reads text. `fingerprint.py` reduces an event to a template, its text with the parts that vary masked, and a fingerprint of source, stream and template, and `select.py` decides which events are candidates for triage: those at or above the minimum level, and any whose text matches `BAD_PATTERNS`. `lifecycle.py` moves an issue through its statuses (new, untriaged, open, worse, resolved, returned) with pure functions over an immutable `IssueState`, which return the new state and the transitions to act on. `observations.py` turns a container's state into observations (unhealthy, restart loop, out of memory, a non-zero exit) and records when it was created or its image changed, as pure functions over a `StreamSnapshot` of what was stored last time. `runner.py` has `run_once`, one pass of the pipeline over every enabled source: it lists the streams, reads each one's new lines from its checkpoint and takes them through every stage to the issues remembered in the database, with each stream in its own transaction that commits only if the stream's checkpoint has not moved meanwhile, never raises, and always writes a `runs` row with the funnel, unless it finds another pass holding the run lease, when it touches nothing. `scheduler.py` runs a pass at start and then every `interval_seconds`, skipping a tick while a pass is still going, and on stop gives a pass five seconds before cutting it short; the app's lifespan starts and stops it, after taking back a lease left by a predecessor that has ended (`process.py` tells when a holder has ended). `sources/` holds what the watcher reads: `base.py` has the `Source` contract and what it returns (`StreamInfo`, `ContainerState`, `LogBatch`, `SourceUnreachable`), `docker.py` lists containers and streams their logs from the Docker Engine API with `GET` requests only, leaving Panoptes's own container out, and `local.py` sets up the source for the Docker named by `PANOPTES_DOCKER_HOST` from the database alone, naming it after the Docker host in the first pass that reaches it.
- `tests/` holds the Python tests: `unit/` for single modules, `integration/` against a real SQLite database and the HTTP app, and `corpus/` the synthetic log lines that the pipeline tests run over: `levels.py` for level detection, `secrets.py` for redaction and `fingerprints.py` for fingerprinting, as groups of lines that are the same problem. `unit/pipeline/test_redact_matrix.py` generates the combinations of the redaction rules, and a change to a rule needs a row there. `fakes/` holds fake APIs of the systems Panoptes reads: `docker.py` is a Docker Engine API with containers in memory, which records every request and can be made to fail, and the `docker` fixture in `conftest.py` gives a test the fake and a Docker source reading it. `integration/test_runner.py` runs whole passes of the pipeline against the fake and a migrated database, and `integration/test_scheduler.py` the scheduler and the hub's lifespan. The tests' settings set `PANOPTES_DOCKER_HOST` to `none`, so that no test reads the Docker of the machine it runs on.
- `web/` is the web app: TypeScript, Preact and Vite. `npm run build` writes `web/dist`, which the hub serves when `PANOPTES_WEB_DIR` points at it.
- `scripts/` holds `smoke.sh`, which runs a built image under the documented restrictions and checks it, and `e2e.sh`, which runs it beside a container crashing in a loop on this machine's Docker and checks the issues it makes.
- `Dockerfile` builds the image and `compose.yaml` is the quick-start file users copy. The image runs as uid 10001 with a read-only root filesystem and one writable volume at `/data`; the Compose file starts it as root with only `SETGID` and `SETUID`, mounts the Docker socket, and the hub switches to uid 10001 before anything else.
- `.github/workflows/` holds the CI. `ci.yml` runs the `backend`, `frontend`, `workflows`, `image`, `e2e` (after `image`, on amd64) and `secrets` checks on every pull request and push to `main`, and the `commits` check on pull requests only, and publishes the `edge` image from `main`. `codeql.yml` and `dependency-review.yml` run only once the repository is public. Every action is pinned to a full commit SHA with its version in a comment, and `renovate.json` keeps those pins and the image digests current.

## Commands

The Python tooling is [uv](https://docs.astral.sh/uv/) and the web app uses npm on Node 26; the targets below cover both. CI calls only `make lint-ci`: for the rest it runs the commands behind `make check`, `make build`, `make image`, `make smoke` and `make e2e`, split into jobs, and it also validates `compose.yaml`. Run `make check` before you push, and `make lint-ci` as well if you changed a workflow.

- `make setup` installs the locked dependencies, Python and web.
- `make lint` runs Ruff's checks and format check, then ESLint and Prettier's check over `web`.
- `make format` applies Ruff's fixes and formatting, and Prettier's.
- `make typecheck` runs mypy in strict mode over `src` and `tests`, and `tsc` over `web`.
- `make test` runs the Python tests with coverage, which fails below 90 %, then the web tests.
- `make build` builds the web app into `web/dist`.
- `make check` runs lint, typecheck and test.
- `make image` builds the container image as `panoptes:dev` for the host platform.
- `make smoke` runs `scripts/smoke.sh` against `panoptes:dev`. To check another platform, build it with `docker buildx build --platform linux/amd64 --load -t panoptes:dev-amd64 .` and run `scripts/smoke.sh panoptes:dev-amd64 linux/amd64`.
  An emulated platform is several times slower, so set `SMOKE_SLOWDOWN` (a whole number, 1 by default) to scale the script's waits and time-outs.
- `make e2e` runs `scripts/e2e.sh` against `panoptes:dev` and this machine's Docker. It starts only containers and volumes of its own, removes them however it ends, and stops after ten minutes.
- `make lint-ci` lints the workflows with `actionlint`, run from its container image so that nothing needs installing. CI's `workflows` job runs it.
- `PANOPTES_DATA_DIR=data PANOPTES_HOST=127.0.0.1 uv run panoptes hub` runs the hub on this machine only, with its database in `data`; add `PANOPTES_WEB_DIR=web/dist` to serve the built web app, and `PANOPTES_DOCKER_HOST=none` not to watch this machine's Docker. `uv run panoptes status` and `uv run panoptes run-once`, with the same `PANOPTES_DATA_DIR`, print what it found and run a pass now.
- `npm --prefix web run dev` runs the web app with hot reload on Vite's own port and proxies `/api` to a hub on port 7266.

## Tests

Add behaviour test-first. A change without a test needs a reason in the pull request.
