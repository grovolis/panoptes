.PHONY: setup lint format typecheck test build site check image smoke e2e lint-ci audit screenshots tour demo

ACTIONLINT_IMAGE := docker.io/rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667

setup:
	uv sync --frozen
	npm --prefix web ci
	npm --prefix site ci

lint:
	uv run ruff check . && uv run ruff format --check .
	npm --prefix web run lint && npm --prefix web run format:check

format:
	uv run ruff check --fix . && uv run ruff format .
	npm --prefix web run format

typecheck:
	uv run mypy src tests clients/cli/src clients/cli/tests
	npm --prefix web run typecheck
	npm --prefix site run typecheck

# The hub's tests share the machine's cores, except the few that measure time, which run after
# them with the machine to themselves and add to the same coverage.
test:
	uv run pytest -n auto -m "not alone" --cov=panoptes
	uv run pytest -m alone --cov=panoptes --cov-append
	uv run pytest clients/cli/tests -n auto --cov=pan
	npm --prefix web test
	npm --prefix site test

build:
	npm --prefix web run build

# The public website, which is no part of the image: it reads the screenshots, the brand marks
# and the fonts from docs/ and web/ where they are.
site:
	npm --prefix site run build

screenshots: build
	uv run --group screenshots playwright install chromium
	uv run --group screenshots python scripts/screenshots.py

tour: build
	uv run --group screenshots playwright install chromium
	uv run --group screenshots python scripts/tour.py

demo: build
	uv run --group screenshots playwright install chromium
	uv run --group screenshots python scripts/demo.py

check: lint typecheck test

# The tag the image is built under is also the reference its agent snippet names, so that the
# snippet runs exactly the image that was built. `make image IMAGE=<tag>` changes both.
IMAGE ?= panoptes:dev
PLATFORM ?=

image:
	docker buildx build --load $(if $(PLATFORM),--platform $(PLATFORM)) -t $(IMAGE) --build-arg IMAGE=$(IMAGE) .

smoke:
	scripts/smoke.sh $(IMAGE) $(PLATFORM)

e2e:
	scripts/e2e.sh $(IMAGE) $(PLATFORM)

lint-ci:
	docker run --rm --volume "$(CURDIR):/repo:ro" --workdir /repo $(ACTIONLINT_IMAGE) -color .github/workflows/*.yml

# Needs the network, so it is not part of `make check`: a new advisory overnight must not fail
# unrelated work. CI runs it as its own job.
audit:
	scripts/audit.sh
