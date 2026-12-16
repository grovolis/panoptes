# Contributing to Panoptes

Thank you for considering a contribution. Check the [open issues](https://github.com/grovolis/panoptes/issues) before starting on a feature, in case it is already planned or under way.

## Where to start

- The [good first issues](https://github.com/grovolis/panoptes/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) are small and self-contained, each with the files to look at.
- The [help wanted](https://github.com/grovolis/panoptes/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22) issues are larger, or need knowledge of a platform the maintainer does not run. Say on the issue that you are taking it, so that two people do not work on it at once.
- Questions, ideas and setups belong in [Discussions](https://github.com/grovolis/panoptes/discussions); an idea that takes shape there becomes an issue.
- You can try Panoptes in the [demo](https://panoptes-demo.rovolis.workers.dev), with made-up data, before you set up a working copy.

## Proposing a change

Open an issue first for anything beyond a small fix: a new feature, a change in behaviour, a new dependency, or a change to the design. Agreeing on the approach before the code is written saves time on both sides. Typo fixes and small, obvious bug fixes can go straight to a pull request.

The design for the first release is in [docs/specs/2026-11-10-panoptes-design.md](docs/specs/2026-11-10-panoptes-design.md). Read it before changing behaviour, and if your change departs from it, update the design in the same pull request. The rules every change must keep are in [AGENTS.md](AGENTS.md), and setting up a working copy is covered in [docs/development.md](docs/development.md).

Security vulnerabilities are not reported in issues; see [SECURITY.md](SECURITY.md).

## Sign-off (Developer Certificate of Origin)

Panoptes uses the [Developer Certificate of Origin](https://developercertificate.org/) (DCO). There is no contributor licence agreement. By signing off a commit you certify that you wrote the change, or otherwise have the right to submit it under the project's licence, AGPL-3.0-only.

Every commit in a pull request must carry a sign-off line with your real name and an email address you use:

```
Signed-off-by: Your Name <you@example.com>
```

`git commit -s` adds it from your Git configuration. To add sign-offs to commits already on your branch, run `git rebase --signoff main` and force-push. CI checks every non-merge commit in a pull request and fails if one has no sign-off.

## Commit messages and pull request titles

Commits follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):

```
type(scope): summary
```

The type is one of `feat`, `fix`, `docs`, `chore`, `build`, `ci`, `test`, `refactor` or `perf`. The scope is optional, in lower case, and names the area changed, for example `hub` or `web`. Add `!` after the type or scope for a breaking change. The summary is in the imperative, starts with a lower-case letter and has no full stop, for example `fix(hub): report a busy port in one sentence`.

Pull requests are squash-merged, so the pull request title becomes the commit on `main`. CI checks that the title follows these rules.

## Pull requests

A pull request is merged when:

- CI passes. Run `make check` locally first, `make smoke` if you changed the image or the hub's start-up, and `make e2e` if you changed how it reads Docker.
- It includes a test for the behaviour it adds or fixes. A change without a test needs a reason in the description.
- The documentation and the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md) are updated where users would notice the change.

Keep pull requests small and about one thing. Documentation and interface copy are in British English.

## No private data

The repository's history is public. Do not put real hostnames, IP addresses, tokens, log excerpts or personal details in code, tests, fixtures, commit messages or documentation. Test fixtures are synthetic.

The same applies to issues. Before pasting logs or configuration into an issue, remove tokens, passwords, API keys, hostnames, IP and email addresses, and anything else you would not publish.

## Code of conduct

Everyone taking part in the project is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
