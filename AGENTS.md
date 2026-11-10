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
- Panoptes never writes to a system it watches. Docker access is `GET` only, Home Assistant calls are read-only, and agents are read-only relays.
- Log text is untrusted input. Redact it before storing it, send it to a model that has no tools, and escape anything derived from logs or the model wherever it is displayed or sent.
- Comments explain why, never what the code already says.

## Layout

- `docs/specs/` holds the design for the first release.

The Python hub, the web app, the image and CI arrive with the build, and this section grows with them.

## Commands

The Python tooling is [uv](https://docs.astral.sh/uv/); the targets below are what CI runs, so run them before you push.

- `make setup` installs the locked dependencies.
- `make lint` runs Ruff's checks and its format check.
- `make format` applies Ruff's fixes and formatting.
- `make typecheck` runs mypy in strict mode over `src` and `tests`.
- `make test` runs the tests with coverage; it fails below 90 %.
- `make check` runs lint, typecheck and test.
- `uv run panoptes hub` runs the hub; set `PANOPTES_DATA_DIR` to a directory you can write to.

## Tests

Add behaviour test-first. A change without a test needs a reason in the pull request.
