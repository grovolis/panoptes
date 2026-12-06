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
- Log text is untrusted input. Redact it before storing it, send it to a model that has no tools or, through a token the owner made, to an assistant only inside a result's `untrusted` group, redacted again, and escape anything derived from logs or the model wherever it is displayed or sent.
- Comments explain why, never what the code already says.

## Layout

This is a map, not a description of behaviour. The code, its tests and `docs/` are the account of what each part does; read them before changing it.

### Documentation

Each owner-facing document makes promises that a change to the code it covers must keep true.

| File | For | Kept true by changes to |
| --- | --- | --- |
| `docs/specs/` | everyone: the design of the first release, and of the web redesign with its reference pages | any behaviour; note a departure there |
| `docs/home-assistant.md` | the owner of a Home Assistant instance | `sources/ha_client.py`, `sources/home_assistant.py`, `sources/ha_health.py` |
| `docs/agents.md` | the owner of a Docker host watched through an agent | `agent/`, `agent/snippet.py`, `sources/agent_client.py` |
| `docs/threat-model.md` | an owner deciding whether to trust Panoptes, and a reviewer | any control it names, or a new trust boundary |
| `docs/backups.md` | the owner: copies, restore, upgrade, rebuilding from a file | `backup.py`, `restore.py`, `db/migrate.py`, `rebuild/` |
| `docs/sign-in.md` | the owner: passkeys, HTTPS, an authenticating proxy, allowing an assistant | `api/passkeys.py`, `auth/passkeys.py`, `api/forwarded.py`, `api/guard.py`, `api/consent.py` |
| `docs/privacy.md` | what the Strict privacy level hides and does not | `triage/privacy.py`, `triage/story_request.py`, `learning/decisions_request.py`, `learning/upgrades_request.py`, `learning/reflection_request.py`, `store/facts.py`, `mcp/present.py`, `mcp/aliases.py` |
| `docs/providers.md` | where each model preset's values came from | `model/presets.py` |
| `docs/mcp.md` | the owner connecting an assistant or a script: tokens, scopes, the tools, proposals, what is recorded | `api/access.py`, `mcp/`, `api/grant_gate.py`, `api/public_app.py`, `api/oauth.py`, `api/oauth_gate.py`, `api/consent.py`, `oauth/`, `serving.py`, `store/grants.py`, `store/oauth_clients.py`, `store/oauth_codes.py`, `store/audit.py`, `store/actions.py`, `store/suggestions.py`, `pipeline/scheduler.py`, `triage/assess.py`, `clients/cli/`, `docs/clients/pan.json`, `scripts/e2e.sh` |
| `docs/development.md` | a contributor setting up a working copy | the tooling |

### Hub (`src/panoptes/`)

- `cli.py` is the entry point. `healthcheck`, `healthcheck agent` and `version` import almost nothing, and `agent` imports only `panoptes.agent` and `privileges.py`; everything else goes through `commands.py` (`hub`, `run-once`, `status`, `doctor`, `reset-password`, `reset-2fa`, `restore`, `export-config`, `import-config`).
- `config.py` reads the `PANOPTES_*` settings; `crypto.py` seals secrets with the key from `PANOPTES_SECRET_KEY` or `secret.key`; `privileges.py` leaves root; `backup.py`, `nightly.py`, `doctor.py` and `recovery.py` are the copies, the nightly step, `panoptes doctor` (and the snapshot of its checks the `doctor` tool reads) and the two reset commands; `restore.py` puts a copy back with the hub stopped, ending every grant.
- `agent/` is the read-only relay that runs on a watched Docker host: its identity (`keys.py`), the relay (`relay.py`), serving it (`serve.py`), the protocol shared with the hub (`protocol.py`) and the Compose snippet (`snippet.py`).
- `serving.py` serves the hub's port and, when `PANOPTES_PUBLIC_PORT` is set, the public listener from one process, the public one opening after the hub has started and closing first.
- `oauth/` is OAuth with the hub as its own authorisation server: `metadata.py`, the discovery documents each listener publishes where its address is set; `clients.py`, the allowlist of clients (those known by their metadata document's address, and the owner's connector clients, kept by `store/oauth_clients.py`), which fetches nothing, and `admit_client`, which refuses an unknown client or redirect first. `consent.py` holds the requests waiting for the owner's consent, in memory, behind a cookie's handle; `provider.py` issues codes, exchanges them for grants, refreshes and revokes over the store (`store/oauth_codes.py`, `store/grants.py`), each in one transaction. Their endpoints are `api/oauth.py`, behind `api/oauth_gate.py`'s limits, and the consent page's interface is `api/consent.py`.
- `api/` is the HTTP app (`app.py`'s `create_app` and the lifespan). The middleware, outermost first, is `headers.py`, `forwarded.py` and `guard.py`, whose `ROUTES` gives every path its gate, with `grant_gate.py` the gate of programs' bearer tokens at `/mcp`; `public_app.py`'s `create_public_app` is the public listener's app, over the hub's state with no lifespan, serving only the rows that name it; the rest are routes, one module for each area; `facts.py` is the owner's facts; `access.py` is Settings, Access, where the owner makes, follows and revokes the tokens of programs, and makes and removes connector clients; `logs.py`'s `read_stream` is the logs view's read of a stream, which `read_logs` shares without the page's slots, keeping two of its own.
- `auth/` holds the credential primitives (passwords, TOTP, recovery codes, throttling, sessions, passkeys, proxy settings, and the scopes and tokens of the grants that let programs call the hub), none of which touch the database.
- `db/` is the engine, `schema.py`, the Alembic migrations and `migrate.py`, which copies the database before an upgrade and refuses one it does not know.
- `store/` is every read and write of the database, one module for each area; the routes and the pipeline go through it; `facts.py` keeps the facts, the checks an owner's fact must pass and the choice of those a request carries.
- `sources/` is what the watcher reads: the `Source` contract (`base.py`), Docker, an agent-read Docker host, Home Assistant, and `local.py`, which opens them from the database and keeps them in step (`LiveSources`).
- `pipeline/` turns log lines into issues: normalising, redaction (`redact.py` and `redaction/`), fingerprints, the owner's ignore rules (`ignore.py`), what became of a line the logs view shows (`became.py`, over `store/became.py`), the rule that tells which issues began together as a story (`stories.py`, over `store/stories.py`), the bursts a stream's lines come in, which routines are found from (`bursts.py`, over `store/bursts.py`), a routine's schedule and how the pass judges its slots (`routines.py`, over `store/routines.py`), candidate selection, observations, maintenance detection, the issue lifecycle, `runner.py` (one pass) and `scheduler.py` (the schedule, and the passes it admits on request).
- `triage/` asks the model about issues: requests, the parser, severity, the Strict privacy level, the topic tidy-up, a story's words (`story_request.py` building and parsing the request, `story_pass.py` the step after a pass's alerts), assessments on demand and their previews for programs, and dry runs.
- `model/` is the provider layer: presets, the Anthropic and OpenAI-compatible adapters, the spend budget and the model's status.
- `digest/` is the daily digest; `notify/` is alerts, notices, the courier, rendering, Apprise and the heartbeat.
- `learning/` is what the nightly step proposes to the owner: the producers that look for suggestions, one module each (`forgetting.py`, `calibration.py`, `rhythms.py`, `routines.py` for jobs that log on a schedule, found from a stream's bursts, `stale_facts.py` for facts no longer sent, `decisions.py` for facts proposed from the owner's reasons, with `decisions_request.py` building and parsing its request and checking each fact the model proposes, `upgrades.py` for fact changes proposed after an upgrade changes a stream, with `upgrades_request.py` its request, `reflection.py` for pins and fact changes proposed once a week from what the owner did with the week's verdicts, with `reflection_request.py` building and parsing its request) listed in `registry.py` and run by `producers.py`, stored by `store/suggestions.py`; `calls.py` holds the steps of a model call that the producers which call a model share; `task.py` runs them in a task beside the notifier.
- `rebuild/` is the configuration file that rebuilds a hub: the document, export and restore.
- `mcp/` is the MCP server programs reach at `/mcp` with a grant's token: `server.py` builds it over the official SDK's stateless Streamable HTTP transport, routed before the web app's fallback and run in the hub's lifespan, and shows and lets each grant use only the tools, resources and prompts its scopes allow; `registry.py` lists them, each with the scopes it needs, the result models it answers with and its budget, and a tool with the arguments model it reads its arguments with; `tools/` holds the tools (`read.py`: `overview`, `list_issues`, `get` and `doctor`; `logs.py`: `read_logs`; `act.py`: `note_issue` and `acknowledge_issue`, which add an assistant's own events to an issue's history through `store/actions.py`, events the owner's reasons and learning never read, `run_pass`, `assess_issue` and `propose`); `proposals.py` the kinds an assistant may propose (settle, snooze, ignore rule, fact, quiet hours), each checked as the owner's own form checks it and stored frozen as a suggestion through `store/suggestions.py`'s `offer_frozen`, within caps counted in `proposal_submissions`, and `appliers.py` what the owner's Accept and Undo do with each, registered when the app is made; `resources.py` the resources (digests, and the owner's facts and rules, which a grant under Strict is not offered) and the prompt `what-needs-attention`; `models.py` is the results' contract, which `pan` copies; `present.py` labels, redacts, strips, hides and bounds every result under a grant's `Presentation`, which the server builds for each call, and `aliases.py` gives a grant under Strict its own aliases, written nowhere; `audit.py` records every call and refusal through `store/audit.py`.

### Command-line client (`clients/cli/`)

`pan`, the distribution `panoptes-cli`, a member of the uv workspace, released with the hub under its version and never installed in the image. It is a client of the hub's MCP server and imports nothing of Panoptes: `main.py` reads the command line, signs in and out and runs a command; `oauth.py` signs `pan` in through the owner's browser with a loopback redirect, checking the hub's issuer, the answer's `state` and `iss`, and renews and revokes what it was given; `commands.py` is the table of commands, one for each tool and resource; `hub.py` connects, checks the hub's version before any call and turns failures into exit codes (`errors.py`); `stdio.py` is `pan mcp`, which serves a local client on standard input and output and forwards each request to the hub with the profile's grant, passing on the hub's answers and errors as it gave them; `profiles.py` keeps each hub's address and its credentials, in the keychain or a file only the user can read, under a lock per profile; `render.py` prints tables with every string from a hub cleaned for a terminal; `models.py` is a copy of the hub's `mcp/models.py`, and `LICENSE` a copy of the repository's, since a wheel carries only its own project's files. Each release attaches its wheel. Its tests, in `clients/cli/tests/`, run it against the hub's app served in the same process.

### Web app (`web/`)

TypeScript, Preact and Vite. `npm run build` writes `web/dist`, which the hub serves when `PANOPTES_WEB_DIR` points at it. `src/api.ts` is the one place that calls the hub; `app.tsx` chooses the screen and `router.ts` the page; each page has its own directory (`dashboard/`, `issues/`, `hosts/`, `logs/`, `digests/`, `rules/`, `learning/` with the facts panel in `facts.tsx`, `settings/`, `setup/`, `auth/`, which holds sign-in and `connect.tsx`, the consent page an OAuth client sends the owner to); `ui.tsx` holds the shared pieces and `style.css` the design tokens and every style, which `tokens.test.ts` holds to the design.

### Tests (`tests/`)

`unit/` for single modules, `integration/` against a real SQLite database and the HTTP app, `corpus/` the synthetic log lines the pipeline tests run over, and `fakes/` the fake APIs of everything Panoptes talks to (Docker, the agent, Home Assistant, Anthropic, OpenAI, webhooks, SMTP and a software passkey), and `fakes/mcp_client.py` a program reaching `/mcp` through the SDK's own client. Each milestone has an end-to-end `integration/test_*_journey.py`. `seed.py` writes rows straight into a database, and `scene.py` builds the made-up hub of the screenshots, whose hosts' logs `scene_logs.py` writes when they are read.

### Elsewhere

`docs/clients/pan.json` is `pan`'s client metadata document, which the hub knows by its published address (`oauth/clients.py`) and never fetches. `scripts/` holds the smoke and end-to-end tests of the image, the latter with a hub behind Caddy, the screenshots and the comparison with the redesign's reference pages (sharing the made-up hub in `scene_hub.py`), the audit and the release's version check. `Dockerfile` and `compose.yaml` are the image and the quick-start file; the image runs as uid 10001 with a read-only root filesystem and one writable volume at `/data`. `.github/workflows/` holds CI, the release, CodeQL and dependency review; every action is pinned to a full commit SHA, and `renovate.json` keeps the pins current.

## Invariants

These are not obvious from any one file. Each is held by a test; keep it true.

- The agent never imports the hub's modules, and the health check imports almost nothing, since under emulation it otherwise outran Docker's 5 s timeout (`tests/unit/test_cli_agent.py`).
- Every `/api/` route needs a session unless it is in `guard.py`'s `PUBLIC`, so a new route is protected by being registered (`tests/integration/test_guard.py`). Bodies are capped at 64 KiB, except the two restore routes.
- Every path finds its gate in `guard.py`'s `ROUTES` or is refused: a path holding a control character, `/mcp` with a trailing slash, in another case or after empty segments, and paths under `/oauth/` and `/.well-known/`, are never the web app's page. `/mcp` takes only POST, with only a bearer token for a grant made for the listener it came in on, and refuses a session cookie and a proxy's user header; `/api/` refuses any authorisation header that carries one of Panoptes's own tokens and ignores any other (`tests/integration/test_grant_gate.py`). A tool, a resource or a prompt names the scopes it needs, or the server is not built, and answers only with a result model of the contract, which the server presents under the calling grant and records; anything else fails the call (`tests/integration/mcp/test_server.py`, `test_resources.py`). The whole tool list, for every scope, stays under 6 KiB (`tests/unit/mcp/test_tool_list_size.py`).
- A result model holds text from outside Panoptes only in its `untrusted` group, and any other text is marked as Panoptes's own (`tests/unit/mcp/test_result_models.py`, which walks every model in `mcp/models.py`) A host's or stream's name in a group is marked as one (`HostName`, `StreamName`), so that Strict aliases it whole whether or not the hub still knows it.
- `pan`'s `models.py` is the hub's `mcp/models.py`, byte for byte, its `LICENSE` the repository's, and `pan` is versioned with the hub (`tests/unit/test_models_copy.py`, and `scripts/release_version.py` for a release's tag); `pan` reads results with it passing over fields it does not know, so that a patch release of the hub may add one, and refuses a hub of another minor version before any call (`clients/cli/tests/test_hub_answers.py`). A patch release may therefore add a field to a result model but never a new value to a `Literal`, which a `pan` of the same minor version would refuse: a new value waits for a minor release.
- `docs/clients/pan.json` says what the hub's entry for `pan` in `KNOWN_DOCUMENT_CLIENTS` says, under the client ID `pan` presents, and `pan login` takes an answer only with its own `state` and the hub's `iss` (`clients/cli/tests/test_login_oauth.py`).
- `pan mcp` writes nothing to standard output but the protocol, and passes on what the hub answers, refuses and errs unchanged, putting its own words only where the hub gave none (`clients/cli/tests/test_stdio.py`).
- Secrets are only ever written, never read back: a route that takes a key, token or address reads its own body, so that a refusal never repeats it, and answers only whether one is stored. The journey tests search every body, the log at DEBUG and the data directory for them.
- The hub reads forwarded headers itself, so Uvicorn's `proxy_headers` stays off, on both listeners.
- The public listener serves only the rows of `ROUTES` that name it, refuses a path that steps out of a listed one or a proxy's user header everywhere, sets its cookies as for https, and a credential works only on the listener it was made for, whatever `Host` says (`tests/integration/test_public_app.py`).
- Text from logs, sources or the model is rendered as text in the web app and escaped in every notification format.
- A change to a redaction rule needs a row in `tests/unit/pipeline/test_redact_matrix.py`.
- A fix printed by `panoptes doctor` names a settings page by a title in `web/src/settings/index.tsx`'s `PAGES` (`tests/integration/test_doctor.py`), and so does every "Settings, ..." in the hub's source and the docs (`tests/integration/test_access_api.py`).
- Only `notify/send.py` sends through Apprise, and only `sources/ha_client.py` talks to Home Assistant.
- The tests set `PANOPTES_DOCKER_HOST` to `none`, so that no test reads the Docker of the machine it runs on, and swap the password hasher for a cheap one.
- Keep this file a map. Update it when a top-level module, a document or a convention changes; behaviour belongs in the code, its tests and `docs/`.

## Commands

The Python tooling is [uv](https://docs.astral.sh/uv/) and the web app uses npm on Node 26; the targets below cover both. CI calls only `make lint-ci`: for the rest it runs the commands behind `make check`, `make build`, `make image`, `make smoke` and `make e2e`, split into jobs, and it also validates `compose.yaml`. Run `make check` before you push, and `make lint-ci` as well if you changed a workflow.

- `make setup` installs the locked dependencies, Python and web.
- `make lint` runs Ruff's checks and format check, then ESLint and Prettier's check over `web`.
- `make format` applies Ruff's fixes and formatting, and Prettier's.
- `make typecheck` runs mypy in strict mode over `src`, `tests` and `clients/cli`, and `tsc` over `web`.
- `make test` runs the Python tests with coverage, which fails below 90 %, then `pan`'s tests with its own coverage, then the web tests.
- `make build` builds the web app into `web/dist`.
- `make check` runs lint, typecheck and test.
- `make image` builds the container image as `panoptes:dev` for the host platform, with that tag as the `IMAGE` build argument, so that an agent's snippet names it; `make image IMAGE=<tag> PLATFORM=linux/amd64` builds another tag for another platform, and `make smoke` and `make e2e` take the same two variables. The handoff build is `make image IMAGE=ghcr.io/grovolis/panoptes:edge-<sha> PLATFORM=linux/amd64`, saved with `docker save` under that same tag. The Dockerfile sets `PANOPTES_IMAGE` from `IMAGE` (`ghcr.io/grovolis/panoptes:${VERSION}` by default), and the edge image is built with `IMAGE=ghcr.io/grovolis/panoptes:edge`.
- `make smoke` runs `scripts/smoke.sh` against `panoptes:dev`. To check another platform, build it with `docker buildx build --platform linux/amd64 --load -t panoptes:dev-amd64 --build-arg IMAGE=panoptes:dev-amd64 .` and run `scripts/smoke.sh panoptes:dev-amd64 linux/amd64`. The smoke test fails an image whose `PANOPTES_IMAGE` is not the tag it is given, since its snippet would name an image the agent's host does not have.
  An emulated platform is several times slower, so set `SMOKE_SLOWDOWN` (a whole number, 1 by default) to scale the script's waits and time-outs; above 1 it also doubles the agent's memory ceiling to 160 MiB, since Docker counts the emulator's own memory against the container.
- `make e2e` runs `scripts/e2e.sh` against `panoptes:dev` and this machine's Docker. It starts only containers, volumes, a network and a Compose project of its own, removes them however it ends, and stops after ten minutes.
- `make audit` checks the locked Python and web dependencies against the published advisories (`scripts/audit.sh`: `pip-audit` over the exported lock, `npm audit` at high and above). It needs the network, so it is not part of `make check`; CI runs it as the `audit` job. An advisory that cannot reach Panoptes is accepted in `audit-exceptions.toml` with a reason and a review-by date, after which the audit fails again.
- `make screenshots` builds the web app and retakes `docs/images/` with `scripts/screenshots.py`: a hub over `tests/scene.py`'s made-up data on a fixed evening, served without its lifespan so that nothing runs, photographed in both themes with Playwright from the `screenshots` dependency group, identical from run to run.
- `make compare` builds the web app and, with `scripts/compare.py` over the same made-up hub, photographs each reference page of the redesign and the matching page of the app in both sizes and themes, and writes them side by side with the differing pixels marked, `report.json` and a summary, into `.compare/`. It needs Playwright, so it is not part of `make check`, and CI does not run it; `--self-test` checks the comparison.
- `make lint-ci` lints the workflows with `actionlint`, run from its container image so that nothing needs installing. CI's `workflows` job runs it.
- `PANOPTES_DATA_DIR=data PANOPTES_HOST=127.0.0.1 uv run panoptes hub` runs the hub on this machine only, with its database in `data`; add `PANOPTES_WEB_DIR=web/dist` to serve the built web app, and `PANOPTES_DOCKER_HOST=none` not to watch this machine's Docker. `uv run panoptes status` and `uv run panoptes run-once`, with the same `PANOPTES_DATA_DIR`, print what it found and run a pass now.
- `docker compose exec panoptes panoptes doctor` says what is wrong with a hub and how to fix it, reading only; `--json` prints one object, and it exits 1 when any check fails. `uv run panoptes doctor`, with the same `PANOPTES_DATA_DIR`, runs it on this machine.
- `docker compose run --rm --no-deps --user 10001:10001 panoptes restore <copy>`, with the hub stopped, puts a copy of the database back (a path, or a name in `/data/backups`), moves the current files to `/data/before-restore-<time>` and ends every grant; it refuses while the hub runs, which holds `hub.lock` in the data directory for its whole life (`preflight.py`'s `take_hub_lock`). `tests/unit/test_restore_copy.py` and `test_hub_lock.py` cover it, and `tests/integration/test_restore_epoch.py` the epoch that catches a copy put back by hand.
- `docker compose exec -it panoptes panoptes reset-password` (or `reset-2fa`) is how an owner who has lost a credential gets back in; `reset-password --stdin` reads the password from one line of standard input. `tests/unit/test_cli_recovery.py` and `test_recovery.py` cover them without a terminal.
- `npm --prefix web run dev` runs the web app with hot reload on Vite's own port and proxies `/api` to a hub on port 7266.

## Tests

Add behaviour test-first. A change without a test needs a reason in the pull request.
