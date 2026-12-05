# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Learning that carries on after a source's first days. Each night Panoptes may leave suggestions on the Learning page, which you accept or dismiss and can take back with Undo; nothing changes unless you accept it. A dismissed suggestion is not offered again for 90 days, one left untouched lapses after 30, each kind adds at most three a day (the weekly reflection five), and the daily digest says how many new ones wait. The review of the first days keeps its place on the page.
- Forgetting: Panoptes counts what each ignore rule matches and suggests deleting a rule more than 30 days old that has matched nothing for 30 days in which its logs could be read, and the rules of a container gone for 30 days. Undo puts the rules back as they were.
- Calibration: when you mute, ignore or lower the pin of at least 80 % of a container's delivered alerts over 30 days (three or more), Panoptes suggests sending its log issues to the digest only; when you pin two or more of its issues to alert, it suggests alerting on all of them. A pin from a suggestion applies to log issues only, so crashes, out-of-memory, failing health checks and lost contact still alert; a pin you set by hand works as before and makes the pin yours. Pins now record who set them and what they replaced, the issue and host pages say when a container's pin came from a suggestion, and an exported configuration leaves such pins out.
- Quiet hours and rhythms. During a container's quiet hours the alerts for its log issues and other problems that are not hard rules wait until the hours end, and a log issue not seen in their last quarter of an hour resolves without an alert if its logs can be read then; crashes, out-of-memory, failing health checks and lost contact still alert at once. Rhythms suggests them for a container whose problems come in bursts in the same one to four hours on 5 of the last 7 days, or on the same weekday in 3 of the last 4 weeks, and are few at other times. Only hours in which its logs were read whole count, so it needs runs kept for 30 days and starts about four weeks after you upgrade. The Learning page lists the quiet hours that are set and lets you remove one, which lets what it held go out at the next pass. An exported configuration carries them, and a restore makes them yours. Panoptes 0.1.0 refuses an exported file that holds quiet hours.
- Facts. Short notes about your setup, for a stream, a host or the whole hub, which triage sends with the problems they concern, 2 KiB at most, hidden by the privacy level as your note about the setup is and never able to make a hard rule matter less. You add, edit and remove them on the Learning page. Panoptes also suggests facts from the reasons you give when you resolve, mute or ignore an issue, each night and only for a host you gave one on, and suggests forgetting a fact whose stream has been gone for 30 days or that has not been given to triage in 60 days in which a model was set up; nothing is kept or removed unless you accept it, and Undo takes it back. Learning now runs in a task of its own, so a slow night never holds up a delivery. An exported configuration carries every fact, and a restore makes them yours. Panoptes 0.1.0 refuses a configuration file that holds facts or quiet hours.
- Relearning after an upgrade. A day after a container's image changes, or a part of Home Assistant is updated, Panoptes compares the log patterns of the day after with the week before, and when something is new or gone it asks the model once what that changes: facts to add about the container, or its facts that no longer hold. Each is a suggestion on the Learning page that you accept or dismiss, and Undo takes it back; once the container has been upgraded again, an earlier suggestion can no longer be accepted. It needs the container's logs read for most of the week before and the day after, and runs and resolved issues kept for at least 14 days. The next daily digest that is sent says what an upgrade changed in one line.
- A weekly reflection. On the first night of each week, in the digest's time zone, Panoptes asks the model once to compare the last whole week's verdicts with what you did with them, for the containers whose issues you muted, ignored, resolved or pinned, and suggests up to five changes: a pin to the digest or to alert, a fact to add about a container or its host, or a fact to forget. It suggests a pin only where your own actions in the week point that way, and a pin from it still lets crashes, out-of-memory, failing health checks and lost contact alert. Your reasons are not sent. Each suggestion says why in Panoptes's words, and shows the model's own reason beneath it as a quotation. Nothing changes unless you accept it, and Undo takes it back. The severity it sends for each issue is its latest, which an assessment after the week may have changed. It needs at least two issues you acted on in the week, the logs of their containers read for most of it, and runs and resolved issues kept for at least 14 days, and it passes over a week part of whose history has already been deleted.
- Stories. Issues that began together, within five minutes on one host or naming the same host, or later while two of them were still going, are told as one row on the Issues page, which opens on them, with a sentence saying why they belong together and a lane for each. When a model is set up it words each story with a title and a sentence of what its issues likely share, in one request for each story after the alerts, under the same spending cap and privacy level as triage; without one the story keeps Panoptes's own words. A story is kept until 90 days after its last issue resolves, as long as resolved issues' samples.
- Routines. Panoptes notices a container that logs only when a job runs on a schedule, such as a backup every evening, and offers it on the Learning page; once you accept it, a run that does not come is told in the daily digest, or at once if you choose, and a run going far longer than usual is assessed like any other problem. A missed run is never judged while its host is out of reach or its logs were not read, and a silent container is told once, not for every run it misses. The Hosts page lists each host's routines with how they ran this week, where you rename one, choose how a miss is told or forget it, and the configuration file carries them.
- `panoptes restore <copy>` puts a copy of the database back, with the hub stopped, in place of the steps by hand. It checks the copy first, refuses while the hub is running, from any container that shares its volume, moves the current files to a `before-restore-` folder of their own and ends every grant for programs the copy holds. `reset-password` and `reset-2fa` end every grant as well as every session, and a hub whose database was copied back by hand ends every grant when it starts. A second hub started on the same data volume refuses to start.

### Changed

- `/mcp` asks for a token (401) rather than showing the web app's page, and answers only POST, and `/mcp/`, other cases of it and paths under `/oauth/` and `/.well-known/` are answered with 404. The web app's interface refuses a request whose authorisation header carries a Panoptes token, and ignores any other authorisation header, as before.
- Redaction also hides tokens shaped like those Panoptes will issue to programs: `pno_`, `pna_`, `pnr_` or `pnc_` followed by 43 letters, digits, hyphens or underscores, wherever they appear in a line. Log lines read after the upgrade are stored and sent with such a token replaced by the redaction marker.
- A redesigned web app. The pages sit in a sidebar, with what needs you counted beside Issues and the suggestions waiting beside Learning.
- The overview draws what is happening on each host as a timeline of the last 24 hours or of the week from midnight six days back, in place of the hosts' lanes and the funnel: a bar for each issue that needs you, is still going on or was alerted on, the windows of maintenance, and the lines read and sent to the model in each hour. Choosing a bar shows the issue beside it. Handled today lists the windows of maintenance and the alerts whose issues have all resolved since, and says when an alert never reached you.
- The Issues page is a list drawn on the same 24 hours or week, a table with each issue's last seven days, and Where it hurts, each service's trouble over the last 30 days a day at a time, with the maintenance that explained the rest. A row opens in place, or in a panel beside the table.
- The Hosts page holds every host and the one you choose, with the week of its reach, each period out of reach and each window of maintenance to the minute, its services' changes and their lines each day. The upgrade fills the history of reach from the observations of a host out of reach stored before it, so periods before the upgrade start and end some minutes late. The old address of a host's page opens it here.
- The Logs page says what became of each line: ignored by one of your rules, seen before, new and judged harmless or not yet judged, or part of an issue. It folds the lines into their patterns, shows a sample of each pattern over periods of 15 minutes, an hour or 24 hours, and narrows to what is new or part of an issue, a level or one pattern. An address with the six-hour or one-day period opens the last 24 hours.
- The daily digest email shows each host's last hours as a strip, shaded as on the dashboard, and what needs you as the dashboard's list at the period's end, with one line for what can wait and a count of what was fixed. Its subject says how many need you, and a digest is sent whenever something needs you, even with the all-clear turned off. The model's summary and the full list stay on the digest's page, which the email links to.
- Emails have a dark version, which Apple Mail and other clients that follow the system's appearance show in dark mode.
- The Issues page loads faster on a busy hub. It works out its totals once rather than for every group, sends a story's set-aside members without their rows, opens Where it hurts without first reading the list, and fills the host and service filters from a light read of the hosts rather than the whole overview.
- The Issues table shows 50 rows a page with Previous and Next, sorted and grouped by the hub over every issue that matches, so a sort or a group's count is true of them all. When a page is all ticked, you can select every issue that matches, and an action takes the first 1,000.

### Fixed

- Where it hurts counted one hour too many in today's cell in a time zone half an hour or three quarters of an hour off UTC, such as India's or Nepal's, so trouble seen in every hour so far never read as all day, and a service with trouble every day never read as every day this month.
- Where it hurts says that trouble seen in every hour of today so far went on "since midnight", not "all day", which just after midnight was a few minutes.

## [0.1.0] - 2026-12-03

The first release. Panoptes reads the logs and health of Docker hosts and Home Assistant, uses a language model of your choice to decide what matters, and sends an alert or a daily digest only when something needs attention.

### Added

#### What it watches

- The Docker host it runs on, through the Docker socket or a socket proxy, with `GET` requests only. Each container is a stream, named by its Compose project and service; a container labelled `panoptes.ignore=true` is listed but not read, and Panoptes's own container is left out.
- Other Docker hosts, through the Panoptes agent (`panoptes agent`, from the same image). The Hosts page gives the Compose snippet for each host, with a token of its own, and pairs it by the fingerprint of the agent's self-signed certificate, which the hub pins and checks before it sends the token. The agent relays only the four Docker reads Panoptes makes, takes the containers' environment out of what it relays, locks out an address after ten wrong tokens, and refuses a revoked token from then on. [docs/agents.md](docs/agents.md) covers it line by line.
- Home Assistant OS 2026.11.1 or later, through a dedicated user's long-lived token: the logs of core, the Supervisor, the host and each add-on, read by cursor through the Supervisor's journal, and health checks over the read-only WebSocket commands (open repairs, integrations that failed to set up, devices whose every entity is unavailable, unless labelled as expected to be offline, and automations and scripts whose runs ended in an error). [docs/home-assistant.md](docs/home-assistant.md) says what is read and what is never done.
- Each source can carry a network label, the owner's own name for where it is, which groups the hosts on every page.

#### From log lines to issues

- A pass every five minutes by default, reading only what is new in each stream, one pass at a time whether from the hub or the command line.
- Lines are cleaned, joined into events (Python tracebacks, Java stack traces, Go panics, Node's uncaught exceptions, indented continuations), given a level from JSON, logfmt, syslog or the styles of common loggers, and redacted before anything is stored or sent: tokens and keys recognisable on their own, credentials in URLs and after `Bearer`, `Basic` and SMTP `AUTH`, password flags, and the values of keys such as `password`, `secret`, `token` and `cookie` in pairs, JSON, YAML, XML, query strings and connection strings.
- Each event is reduced to a template, so that one problem with different identifiers is one issue, and a JSON line with a message is told by its level, logger and message alone. Issues are new, worse, resolved after a quiet period, returned or flapping, and keep a few redacted samples each.
- Observations from a container's state and its log: unhealthy, restarting in a loop, killed for running out of memory, stopped with an error, flooding its log, gone quiet after logging steadily, and a source out of reach.
- A learning period, three days by default, in which a new source's log issues are recorded but alert only for crashes and health checks. The Learning page shows what was taken as normal, lets you ignore noisy patterns and ends learning early.
- Maintenance awareness. A Docker upgrade, a host reboot, a Docker restart, a container restarted, recreated or given a new image, and a Home Assistant update or restart open a window of maintenance. The issues that begin in it on any host it reaches are held from alerting, resolve sooner once they stop, and are told in one message when the window settles, saying what changed and how many issues followed and stopped.
- Ignore rules for a whole stream, a pattern (matched under a time limit, so that a slow pattern cannot stall a pass) or an issue's own line, and pins that set a stream's or an issue's severity whatever the model says.

#### Triage with a model

- 18 provider presets: Anthropic, OpenAI, OpenRouter, Ollama, LM Studio, llama.cpp, vLLM, LocalAI, Groq, DeepSeek, Together AI, Fireworks AI, Cerebras, Google Gemini, xAI, Mistral, Azure OpenAI and any OpenAI-compatible address. Triage and the digest can use different ones, and a local model keeps everything on your network. [docs/providers.md](docs/providers.md) lists them.
- The model judges each new or changed problem as an alert, a digest item or noise, with a summary, a likely cause, a next step, a topic that relates issues across hosts and one suggestion of what to do in Panoptes. Hard rules (an unhealthy container, a crash loop, running out of memory, a host out of reach) alert whatever a log line or the model says.
- Volume presets (Frugal, Balanced, Thorough) with an estimate of what the last 24 hours would have sent and cost under each, and monthly spending caps in dollars and in tokens, reserved before each call so that calls made together cannot pass a cap.
- Two privacy levels. Standard sends redacted text; Strict also replaces email, IP and MAC addresses and hostnames with placeholders that the model's answer is mapped back from locally. [docs/privacy.md](docs/privacy.md) says what each sends and what Strict does not hide.
- A dry run, in the hub or with `panoptes run-once --dry-run`, that shows what would be sent and sends nothing.
- Assess now, on an issue's page, and Copy details for your agent, a text for your own AI agent built from a fixed template with everything from the logs and the model fenced off as untrusted.

#### Notifications

- Email, Pushover and every service [Apprise](https://github.com/caronc/apprise) supports, each channel taking alerts, the digest, system notices or several. Addresses are sealed at rest and never shown again.
- Alerts once a pass ends, one message per stream, related problems on several hosts in one, with a cool-down, an hourly cap whose overflow goes in one roll-up, and a failed delivery tried again five times over about five hours.
- A daily digest at the time and in the zone you choose: what broke, what is still broken and what can wait, written by the model or, without one, as a list.
- System notices for a spending cap, a source out of reach, a delivery that failed for good, a failed digest or nightly copy, and a failing heartbeat.
- An email layout of its own, with a plain-text part, that loads nothing remote.

#### The web app

- The overview: a verdict, each host's lane of its last three days, the day's funnel from lines read to alerts sent, and what needs attention.
- The Issues page, grouped by what to do (Needs you, Still happening, Can wait, Stopped, Set aside), with what changed since you last looked, related issues folded together, the model's suggestions to review one at a time, Undo on every action, keyboard shortcuts and a layout for phones.
- A page for each issue, each host and each digest, the logs of any stream read on demand and redacted, the ignore rules, the learning review and the settings.
- Light and dark themes, set in Geist, with nothing loaded from another site.

#### Sign-in and security

- A first-start wizard that needs the setup code from the hub's log, then a password, an authenticator app and ten recovery codes, and asks the rest (the Docker host, Home Assistant, the model, volume and privacy, notifications), each of which can be skipped.
- Passkeys, at a hostname served over HTTPS, in place of the password and code or of the code alone. [docs/sign-in.md](docs/sign-in.md) covers them.
- Sign-in through an authenticating proxy such as Authelia or Authentik, trusted only with a shared secret and from the proxies you name.
- Lockouts per address and across all addresses, CSRF protection, `SameSite=Strict` session cookies, security headers and an optional list of allowed host names. Every secret is sealed at rest with AES-256-GCM. [docs/threat-model.md](docs/threat-model.md) sets out what is defended and how.
- `panoptes reset-password` and `panoptes reset-2fa`, run in the container, for an owner who has lost a credential.

#### Running it

- A copy of the database every night and before every upgrade of its schema, the newest kept, and nightly housekeeping so that a hub left for months keeps a steady size. [docs/backups.md](docs/backups.md) says how to restore, upgrade and roll back.
- Export and restore of the configuration as a file with no secret in it, to rebuild a hub from Settings or the setup wizard (`panoptes export-config` and `import-config` too).
- A heartbeat to an outside monitor such as Healthchecks.io or Uptime Kuma, so that a hub that stops is noticed by something that is not the hub.
- `panoptes doctor`, which checks a hub and says what to fix, reading only; `panoptes status` and `panoptes run-once`.
- An image for `linux/amd64` and `linux/arm64` that runs as uid 10001 with a read-only root filesystem and one volume at `/data`, signed with cosign and carrying its build provenance and an SPDX SBOM. [SECURITY.md](SECURITY.md) has the commands to verify it.

[Unreleased]: https://github.com/grovolis/panoptes/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/grovolis/panoptes/releases/tag/v0.1.0
