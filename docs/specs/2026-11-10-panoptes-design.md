# Panoptes: design for the first release

Status: draft for review, 10 November 2026.

Sections marked **Decided** record choices made by the project owner. Everything marked **Default** is the designer's proposal: it stands unless the owner or the builder finds a reason to change it, and a change should be noted here.

## 1. Intent

Panoptes is a self-hosted log watcher for small setups: a home lab with a few Docker hosts and a Home Assistant instance. It reads the logs and health of what you run, uses a language model to decide what matters, and tells you only when something needs your attention.

The problem it solves: things break quietly. An upgrade lands (a container image, Home Assistant, a firmware flash), something stops working, and the only clue sits in one container's log until a light fails to respond days later. The owner of the setup should hear about it within minutes, in plain words, with a likely cause and a next step.

It delivers two things:

- **Alerts**, within minutes, for new or worsening problems.
- **A daily digest** of everything notable in the past 24 hours, including problems too minor for an alert.

A quiet day produces no alerts. The same problem is never reported twice unless it gets worse or comes back.

## 2. Who it is for

Someone who found the project on a forum, runs Home Assistant OS and a handful of Docker services, and is comfortable with a Compose file. They bring their own API key. In ten minutes they should have it running, see that it is watching everything, and see what it did with what it read.

## 3. Goals, non-goals, anti-goals

**Goals**

- One container, one Compose file, a setup wizard. No agents needed for the first host.
- Trust through visible work: the dashboard shows every source being watched and what happened to what was read.
- Near-zero cost on a quiet day. Local, deterministic filtering does most of the work; the model sees a small, deduplicated remainder.
- The user controls how much is sent to the model, how often, and how much it may cost.
- Modular: sources, model providers and notification channels are plugins behind small interfaces.
- Read-only towards everything it watches.
- Runs on `linux/amd64` and `linux/arm64`, wherever Docker runs.

**Non-goals (this release)**

- Storing or indexing raw logs. Panoptes is not a log database (section 9).
- Metrics, uptime monitoring, dashboards of resource use.
- Fixing anything. It reports; the user acts.
- Multiple user accounts or roles.
- A mobile app, or acting on notifications by replying to them.
- A public, versioned HTTP API.

**Anti-goals (failure even if it works)**

- Noise: repeated alerts for one problem, or alerts for trivia. Users would mute it, and then it is worthless.
- A surprise bill. No configuration, bug or log flood may spend past the user's cap.
- Secrets leaving the network inside log lines, or appearing in the UI or notifications.
- Anything read from a log changing what Panoptes does beyond the severity of issues in the same stream. Log text is untrusted input, and some of it (a web server's access log) is written by strangers.
- Any write to a watched system.
- Private data from any real deployment in the repository, its fixtures or its history.

## 4. Decisions

**Decided**

| Topic | Decision |
|---|---|
| Product | Standalone, self-hosted, bring your own key. Not tied to any one deployment |
| Licence | AGPL, version 3 (`AGPL-3.0-only`; "only" rather than "or later" is a Default, and the owner can widen it at any time while sole copyright holder) |
| Repository | `grovolis/panoptes` on GitHub, private until shortly before the first release, then public |
| Sources in this release | Docker (local and remote hosts) and Home Assistant OS |
| Remote hosts | Hub and agent. The first host needs no agent; each further host runs one |
| Home Assistant | HA OS only. Logs and health checks (Repairs, failed integrations, unavailable devices, failed automations) |
| Model providers | Anthropic directly, plus any OpenAI-compatible endpoint, with presets (section 7) |
| Cost and privacy controls | A volume preset, a separate privacy level, a Custom mode exposing every setting, and a spending cap |
| Notifications | Through Apprise. No replies; muting happens in the web app |
| Interface | A web app. Dashboard leads with the sources, with the funnel beneath. A logs view |
| Raw logs | Not stored by Panoptes. The logs view reads from the sources on demand |
| Authentication | Built-in username and password, strong by default, with two-factor from the first release: TOTP and passkeys |
| Platforms | amd64 and arm64 |
| Repository standard | Everything committed, from the first commit, follows open-source practice and reads as the work of an experienced maintainer (section 13) |
| Deferred until further notice | A log-shipping pipeline (Grafana Alloy to VictoriaLogs) and log-store sources. Kept as a parked option (section 15) |

**Default** (designer's calls; the main ones)

- Stack: Python backend, SQLite, TypeScript frontend, one image (section 12).
- Setup and configuration live in the web app, with config export and import as YAML.
- A learning period on first install (section 6.6).
- When the spending cap is reached, Panoptes keeps working without the model rather than stopping (section 7.5).
- TOTP is required; passkeys are optional on top (section 10).
- The first public release is tagged `0.1.0`.

## 5. Architecture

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

One image runs in two modes. **Hub** is the whole product: scheduler, pipeline, database, web app. **Agent** is a small read-only relay for a remote Docker host.

### 5.1 Terms

- **Source**: something Panoptes reads. A Docker host (local or through an agent) or a Home Assistant instance.
- **Stream**: one log producer inside a source. A container; or, for Home Assistant, core, the Supervisor, the host, or one add-on.
- **Event**: one log entry (multi-line entries such as tracebacks are joined into one).
- **Observation**: one finding from a health check, with a stable key (for example `container:<id>:unhealthy`, `repair:<issue_id>`, `integration:<entry_id>`, `device:<device_id>:offline`).
- **Issue**: the unit Panoptes remembers and reports. Either a group of events sharing a fingerprint within one stream, or one observation.
- **Run**: one pass of the pipeline.

### 5.2 Source plugin interface

Every source implements the same small contract:

- `list_streams()`: what exists now.
- `fetch_logs(stream, since)`: events after a checkpoint, in order, with a new checkpoint. As built, the checkpoint is text that only the source reads, because each kind of source keeps its place in its own way; the hub stores it as given and hands it back. A stream read for the first time starts from a time instead.
- `check_health()`: current observations.
- `changes()`: recent changes worth correlating (a container recreated, an image digest changed, Home Assistant or an add-on updated).
- `read_logs(stream, from, to, filter)` and `tail(stream)`: on-demand reads for the logs view. As built, one call does both: `read_logs(container_id, since_ns, until_ns, tail, max_line_bytes)` returns the lines after a position and up to an end (or now), at most the newest `tail` entries, each output stream in the order it was written, and whether the read may have been cut before the start; a live tail is a read after the newest line already shown, at most 7 days from the hub's clock. The filter, the joining into events and redaction are the hub's, so that every source is shown alike. For Docker the container is inspected first, for its terminal flag, and a read with an end is sent without `tail` and only its newest lines kept, because Docker takes the tail of the whole log before it applies `until`, so a range in the past of a busy container would come back empty. Docker counts its tail in entries, each 16 KiB part of a long line among them, so a read is taken as cut when Docker sent as many entries as the tail, unless a line from before the start came with them, and a range read with an end is cut when it left lines out. A read without an end that holds a line past the byte cap is taken as cut too, since the stamps of that line's later parts are lost with its text and its entries cannot be counted. Each request has 10 seconds for its reads, and at most two requests read logs at once; one that waits more than a second for its turn is refused. The logs view reads at most 2 000 lines, each at most 16 KiB (or the pipeline's line limit if smaller). Redaction sees a secret only within the event that holds its key, so before joining the hub also reads up to 128 lines from the minute before the window's start (or the live tail's position), joins and redacts them with the window, and returns only the events that begin after the start. A read that reached its cap, or a context read that did, may begin in the middle of an event: each output stream's first event there is left out, with the events after it that could be the rest of a private key block, up to the 128 lines the pipeline joins in one block, and the answer is marked truncated. A head written more than a minute before the line that continues it is not looked for, the same boundary a pass of the pipeline has at its checkpoint. One position covers both output streams, so a line Docker writes to its log later than a newer line on the other stream, by the few milliseconds the two take to be copied, can be missed by a live tail that polls in between.

A source never writes. Adding a source type later (a log store, journald, files) means implementing this contract and a settings form.

### 5.3 Docker source

- Reads the Docker Engine API over the local socket, or over `PANOPTES_DOCKER_HOST` (for users who prefer a socket proxy). Only `GET` requests are ever issued. The documentation states plainly that mounting the socket read-only does not restrict the API, and shows the socket-proxy alternative.
- Streams are containers. Logs come from the container logs endpoint with `since` and timestamps, so Docker's own log files are the buffer: after downtime the hub resumes from its checkpoint. Works with the `json-file`, `local` and `journald` log drivers; a container using another driver is shown as "logs unavailable" with the reason.
- Health checks, from container inspection each run: unhealthy for longer than a threshold, restart loop (restart count rising), OOM-killed, exited with a non-zero code. As built, a stop from before the logs first read for the stream (the stream's first sighting, less the first read's hours) is not raised, then or later. Docker records nothing that tells a requested stop from a crash, so the codes `docker stop` leaves (137, 143) are bounded by age alone.
- Changes: container created or recreated, image digest changed.
- Labels allow opt-out per container (`panoptes.ignore=true`). As built, Panoptes's own container, recognised by the container id its hostname starts with, is left out of the listing altogether rather than listed as ignored, so that its own warnings about what it read can never become something it reads.
- As built, the address comes from `PANOPTES_DOCKER_HOST` (the local socket by default, `none` to turn the source off), and the hub keeps one source row of kind `docker_local` for it, named after the Docker host.
- As built, stdout and stderr are read in separate requests (one for a container with a terminal, which has only stdout), each from its own position, and the two are merged by timestamp. Docker copies the two streams into its log in separate threads, so the log holds them out of timestamp order across the two, while each is in order on its own: a single position for both would lose lines on the next read and repeat others. The checkpoint holds both positions, as the time of the last line returned from each. The two reads share the caps on lines and on bytes of cleaned text: stderr is read first with half of each, and stdout gets what stderr left, so a container that writes only to stdout keeps the whole budget and a flood on stderr leaves stdout at least half. Docker can only be asked for lines after a time, so a read never stops between two lines of one stream with the same timestamp: it leaves the lines with that timestamp to the next read. Only when every line of a read shares one timestamp does it stop there, and the lines after the cap at that same nanosecond are lost. Since each stream's read gets about half of each cap, a tie that loses lines needs more than about half the limit (25,000 lines by default) written to stdout or to stderr within one nanosecond. Docker stores a line longer than 16 KiB as several parts behind the same timestamp, and the parts' timestamps are removed so that the line reads as written. Lines stamped more than a day ahead of the clock are passed over until the clock reaches them, so that a position taken from them cannot hold the stream past lines stamped right that follow them in the log. A checkpoint more than a day ahead of the clock is treated as unreadable, and a stream whose checkpoint is unreadable starts again from its last event counted, so that it counts again at most the lines of that millisecond (from the first-read window, once, if that event is itself ahead of the clock). A container id that is not 64 lower-case hexadecimal characters is skipped. A failure to connect to Docker while its streams are read ends the source's pass, and the source is marked unreachable at once; a read that times out or breaks off on one container's logs is that stream's error, and the others are read.

### 5.4 Agent

- The same image started with `agent` as its command, on each additional Docker host, with the same read-only Docker access. It serves that host's Docker source contract to the hub and stores nothing.
- **Default:** the agent listens; the hub connects. The agent generates a self-signed certificate on first start and the hub pins its fingerprint when the host is added. Requests carry a token generated by the hub's "Add host" screen, which also produces the Compose snippet to paste on the new host. Rejected for this release: the agent dialling out to the hub (it needs the hub reachable from every host and long-lived connections).
- Requirements whatever the transport: all hub-to-agent traffic is authenticated and encrypted; the agent exposes read operations only; a token can be revoked from the hub; hub and agent refuse to talk across incompatible versions with a clear message.
- Target footprint for the agent: about 50 MB of memory at idle, so it suits small hosts.

### 5.5 Home Assistant source

Home Assistant OS only. Configured with a URL and a long-lived access token from an **administrator** account; the documentation recommends a dedicated user so the token can be revoked alone. Home Assistant has no read-only tokens, so Panoptes restricts itself: `GET` requests and read-only WebSocket commands only.

- **Logs** come through Home Assistant's Supervisor proxy (`/api/hassio/<target>/logs`), which is available to administrators. Streams: `core`, `supervisor`, `host`, and each add-on (`addons/<slug>`). The previous boot's logs (`/boots/-1`) are read once after a restart is detected, since the cause of a restart is usually at the end of the previous boot.
- **Health checks** over the WebSocket API:
  - open Repairs;
  - integrations (config entries) that failed to set up, are retrying, or failed to unload;
  - devices that are offline, meaning **every** entity of the device is unavailable; a partly unavailable device is not reported. Devices and entities carrying an "expected offline" label are skipped; the label name is a setting, default `expected_offline`;
  - automation and script runs that ended in an error since the last check.
- **Changes:** Home Assistant core, OS, Supervisor or add-on version changed.
- The builder verifies, against a real HA OS instance, the incremental log read (journal range requests, with "fetch the tail and de-duplicate" as the fallback) and the add-on listing call, and records the minimum supported Home Assistant version.

## 6. The pipeline

A run happens every interval (five minutes on the default preset). One run at a time; a run that overruns skips the next tick. As built, one run at a time holds across processes too (the hub's schedule and the `run-once` command): a run takes a lease stored in the `settings` table, renewed after each stream and released at the end, and a run that finds it held does nothing; a lease not renewed for 15 minutes is taken over, and a starting hub takes back a lease whose holder has ended on the same host, since the same boot and in the same pid namespace (it records the hostname, the boot id, the pid namespace, the process id and its start time), so that two containers given the same hostname and sharing a volume never free each other's lease. The work on log text runs in a worker thread before a stream's write transaction opens, so that the event loop serving HTTP is never held by it. Stopping the hub gives a run five seconds, then cancels it. The interval is at least 30 seconds.

### 6.1 Collect and normalise

- Fetch new events per stream from its checkpoint. The first read of a stream goes back at most 24 hours. A per-stream cap on events per run stops a log flood exhausting memory; when the cap is hit the run records it and the flood is itself reported as an observation. As built, a read that hit the cap is a flood only if the lines it kept span less than one interval: one that reached the cap over a longer stretch is catching up (on the first read, or after the hub was down), and silence is not judged for a stream whose read was cut short. Each output stream is joined into events on its own before the two are merged, so that a line on stdout cannot split a trace on stderr.
- Join multi-line entries (at least Python tracebacks and Java-style stack traces).
- Determine a level for each event: from structured logs (JSON or logfmt `level`), from Home Assistant's own format and journal priorities, or from common textual markers. Events with no detectable level count as informational.
- Record per-stream heartbeat statistics (events per hour, last event time) on every run, including runs that find nothing. The dashboard and the silence check depend on them.

### 6.2 Select and redact

- Candidates are events at or above the preset's level, plus events at any level matching built-in bad-pattern rules (out of memory, connection refused, panics, and the like).
- **Redaction happens here, before anything is stored or sent.** Secrets are always stripped: bearer tokens, credentials in URLs, values of keys such as `password`, `token`, `secret` and `api_key`, JWTs, cloud provider keys, private key blocks. Users can add their own patterns. The privacy level (section 7.4) adds pseudonymisation on the way to the model.

### 6.3 Fingerprint and group

- Each candidate is reduced to a **template** by masking the parts that vary: timestamps, numbers, hex strings, UUIDs, IP and MAC addresses, paths with variable segments, quoted values. The fingerprint is a hash of source, stream identity and template. Stream identity for a container is its Compose project and service, or its name, so recreating a container does not make its problems look new. As built, an event of several lines is represented by its first line and its last line that is not a stack frame or a trailer (`at …`, `... 23 more`, a Python `File` line, a Go frame, the `exit status` and `Node.js v…` lines that end a Go or Node crash banner), so that a trace is told by its cause and not by where it was thrown. A path is not masked as a whole: its numeric and hexadecimal segments and its query string are, and its words stay. A digit after a letter (`sda1`, `http2`) is part of a name and stays too. A quoted string is a value and is masked whole, except the message of a JSON or logfmt line (the keys `msg`, `message`, `error`, `err`, `level`, `lvl`, `severity`, `event`, `reason`, `status`, `description` and `detail`) and the argument of a printed exception (`ConnectionError('…')`), which are text and keep their words.
- Events sharing a fingerprint form one group with a count and first and last times.
- **Every** event is fingerprinted, whatever its level, and its fingerprint recorded in a compact pattern index (hash, level, count, last seen; no text, pruned when long unseen). Only candidates become issues with samples. The index is what makes "first sighting of a new pattern" possible, and it means a pattern seen before a settings change is already known: widening the level or switching volume preset never makes old patterns look new. Patterns that become eligible through such a change are handled like the learning baseline (section 6.6): previewed, triaged once, no alerts.
- Fingerprinting is the most important piece of the product. Too loose and one problem becomes fifty issues; too strict and distinct problems merge. It has the largest test corpus (section 14).

### 6.4 Issue memory and lifecycle

Each fingerprint or observation key maps to one issue with: first and last seen, counts, a baseline rate (a rolling median of its hourly rate), status, severity, the model's verdict, and mute state.

- **new**: first sighting. Goes to triage.
- **untriaged**: first seen while no model was available (cap reached, provider down, no key). When a model is available again, untriaged issues that are still occurring are triaged oldest first, within the normal per-run group limit, and may alert; ones that resolved in the meantime are not sent. The backlog therefore costs no more per run than normal operation.
- **open**: still occurring, already reported. Not sent to the model again and never alerted again.
- **worse**: the rate reached the preset's multiple of the baseline (with a minimum absolute count, so one becoming five is not an escalation), or a health observation gained severity. Triage again; may alert once per escalation.
- **resolved**: no occurrence for 24 hours (a setting), or the health check has been clear on two consecutive runs. Reported once as fixed in the next digest.
- **returned**: seen again after being resolved. Treated as a new episode and eligible for one alert. An issue that keeps returning is marked as flapping and reported in the digest only.

This memory is how "never twice unless worse" holds, and how the digest can say what is still broken.

As built, a pass records first and settles after: an issue it creates or sees return stays new while the pass reads its streams, and once the pass has read every stream it settles them in its triage step (section 6.5). A pass that stops early, from an error or because it lost its lease, leaves its issues new, as does one whose settling fails or that is stopped while it waits for the model, and the next pass settles them. Each issue keeps its effective severity (`ignore`, `digest` or `alert`, and none until it has a verdict, or again from when it gets worse or comes back until its next verdict, so that an old `ignore` cannot keep it off the needs list; a pin changed meanwhile applies at that verdict), its verdict and when it was triaged. The verdict is JSON with `summary`, `cause`, `next_step`, `by` (`model`, `template`, `rule`, `owner` or `fallback`), `model_severity`, `note`, `model`, `at_ms` and `base`, the severity before any pin. A verdict is written only while the issue's status is still the one triage read, and it moves a new, untriaged, returned or worse issue to open; a resolved one stays resolved.

### 6.5 Filter, then triage

Dropped before the model, in this order: ignore rules (by fingerprint, by stream, or by pattern), muted issues, and open issues that have not worsened. If nothing is left, the run ends having cost nothing. Most runs end here.

What remains goes to the model, **one request per stream** (section 7.2), each returning a verdict per group: severity (`ignore`, `digest` or `alert`), a one-line summary, a likely cause, and a suggested next step. Requests are per stream so that text in one stream's logs can never sway the verdict on another's.

**One alert per stream, not per issue.** Issues stay separate in memory, so each can be muted or pinned alone, but notification is coalesced: everything on one stream that becomes alert-worthy in the same run goes out as a single alert, and further alert-worthy issues on that stream within a cool-down (default 30 minutes) are added to the issue list and the digest without a second notification. A crashing container, which produces a restart-loop observation, an exit observation and several new error patterns at once, is therefore one alert. The notification log records which issues each alert covered.

**Hard rules.** Some conditions alert without asking the model whether they matter: a restart loop, an OOM kill, a container unhealthy past its threshold, a source or agent unreachable past a threshold. When the model is available it still writes the summary, cause and next step; when it is not, a template does. The model cannot suppress a hard rule, which also bounds what a crafted log line can achieve.

**Silence.** A stream that normally logs steadily and has gone quiet for far longer than its usual gap is reported as an observation, at digest level unless the user pins that stream as important. Logs cannot show a process that hangs without exiting; this check can. As built, a stream is steady when it logged in at least 90 % of the 72 hours before its last event, measured back from that event so that the observation holds for as long as the silence lasts.

**User overrides** beat the model: a user can pin an issue or a stream to always alert, always digest, or ignore.

As built, the severity is decided in a fixed order and the first rung that applies wins: the issue's pin, its stream's pin, a hard rule (alert), a silent stream (digest), flapping (at most digest), a level below the one sent to triage (digest), the model's verdict, and digest when triage failed or gave no severity. The verdict keeps its base, everything below the pins, so that a pin set on an issue (`POST /api/issues/{id}/pin`) or on a stream (`POST /api/streams/{id}/pin`, with `alert`, `digest`, `ignore` or null) derives the severity again from the base and the pins as they are now, without another triage, and an issue's own pin beats its stream's. An open issue settled as an alert that the model itself gave (its verdict's base is alert) needs attention on the dashboard as urgent, after the hard rules and before the issues that got worse; one settled as an alert any other way (a rule, a template, the owner's pin, the fallback, or a pin that raised the model's digest or ignore) keeps the reason of its episode: worse when it escalated in this episode, returned when this episode is not its first, and new otherwise. An issue settled as ignore does not, nor does an issue of a stream pinned to ignore unless it has a pin of its own. Ready for the steps that follow, the database also records each call to a model with its tokens and cost, the spending caps each month has reached, the placeholders that stand for values in what is sent to a model, the context lines of a sample, and how many issues each run triaged, what the model cost, and the digest items and alerts it made.

As built, the triage step of a pass reads every issue waiting for a verdict (new, returned, worse and untriaged, at most 10 000, hard rules and the oldest first) and settles each in one of these ways. A muted issue goes to untriaged if it is new or returned, and a worse one stays worse until it is unmuted. An issue pinned to ignore, on its own or through its stream, gets a verdict by `owner` without being sent. The silent observation gets a verdict by `rule`, at digest. A log issue or an observation of a source still learning goes to untriaged, except a hard rule, which gets a verdict by `template` and alerts. When no model may be asked (no provider, no key, the key cannot be opened, a cap reached, or a dry run), hard rules get a verdict by `template` and alert, and the rest settle as in milestone 2. Otherwise the rest are sent in this order, the oldest first within each: hard rules, worse, returned, new, untriaged, and then the baseline, which is the untriaged issues first seen while their source was learning, once it has finished. A pass sends at most `pipeline.triage_max_groups` of them (25 by default, 1 to 200), each with its newest `pipeline.triage_samples` samples (3 by default, 1 to 20) and its stream's ten latest changes; past the limit hard rules get a template verdict and the rest wait as untriaged. Each stream (or source, for an observation of a source as a whole) is one request, unless its data section would be over 200 000 bytes (about 50 000 tokens, well within what the providers take): it is then split by group into requests that each fit, a group too large on its own is sent with only its newest sample and no lines around it, and one still too large is left untriaged (a hard rule gets a template verdict) with a sentence in the run's errors. At most four requests are in flight at once, and each is reserved against the caps before it is sent. An answer that is not valid, was refused or was cut off is asked for once more and then becomes a verdict by `fallback` at digest (a hard rule still alerts) with the note "Triage failed, so this was put in the digest." A provider error or a refused reservation stops the sending for the rest of the pass, lets what is in flight finish, settles the rest as when no model may be asked, adds one sentence to the run's errors that names the kind of failure and nothing the provider said, and records the kind and its time in the `model.last_error` setting. A pass that sends a request the provider answers, with verdicts or not, and has no such failure clears `model.last_error`; a pass that sends nothing, as under a dry run or with nothing to send, leaves it as it was. A request past the limit on placeholders is not sent, and its issues settle the same way. Each stream's verdicts are written in one transaction, each only while the issue's status is the one triage read, so that the owner's change during a request wins. A verdict alerts when its severity is alert, it is not of the baseline and the issue is not muted, all three read by the statement that writes it, so that a mute or a pin the owner sets while a request is out wins, and the run counts what was written. The pass renews its lease before each request it sends, and one that has lost it sends nothing more and leaves the rest of its issues as they are for the pass that holds it. Under a dry run the requests are built and handed to the caller, and nothing is sent or reserved. The run's row is written after the step, with the issues the model triaged, its cost, and the digest items and alerts the verdicts made, and the calls of the pass are linked to it then.

As built, the owner can also mute an issue for 1 minute to 365 days or until unmuted, resolve it by hand (seen again, it returns as after any resolution), and ignore a log issue's pattern, which adds a fingerprint rule for that issue's stream and resolves the issue; an observation can be muted but not ignored. Ignore rules by pattern are regular expressions of at most 300 characters, refused if they match every line, and matched against the first 4 096 characters of each redacted event with a limit of 50 ms, and each rule has a budget of one second of matching across a run: a pattern that runs out of either is passed over for the rest of the run and its rule is marked with the problem, so that neither a pattern that backtracks without end nor one that is slow on every line can stall a run. A stored pattern that cannot be used is passed over and marked as well.

### 6.6 Learning period

**Default.** On first install Panoptes watches for a few days (three by default; adjustable, and skippable) without calling the model or sending log-based alerts. The dashboard is fully live. At the end it shows the most frequent patterns and offers them for the ignore list, shows what triaging the rest would cost, then triages that baseline once. Baseline issues appear in the first digest as existing, not as alerts.

- **Hard rules still alert during learning.** A restart loop or an unreachable source is a fact, not a judgement that needs a baseline, and three days of silence over a real outage would be worse than the noise learning exists to prevent.
- **Learning is per source.** A source added later (Home Assistant, a new host) gets its own learning period of the same length, also skippable, so adding one never causes a burst of alerts or spend.
- **A new stream in an already-learned source gets no learning period.** A newly deployed or upgraded container that starts logging errors is exactly what Panoptes is for; its patterns go to triage normally, bounded by the per-run group limit.
- The end-to-end tests run with learning skipped.

As built, in milestone 2 the review shows counts and no cost, since there is no model to price a triage with. From milestone 3 the baseline is triaged once, by the first passes after the period ends, after every other issue and within the limit on groups, and none of its verdicts alerts. `GET /api/learning` lists each source with whether it is still learning, when its period ends and when it started, and the log issues first seen during learning that are not resolved, the most frequent first and at most 50, with the count of all of them. Ignoring one of them uses the ordinary ignore of an issue. `POST /api/learning/{source_id}/end` ends a source's period now when it has not ended, leaves the issues already learned as they are, and so lets the log issues of that source onto the dashboard's list of what needs attention from the next read. Ending a period that has already ended changes nothing. From milestone 3 the review also shows what triaging the rest would cost, as `triage_estimate`: every unresolved log issue first seen while its source was learning that has no verdict yet is a group, their streams are the requests, and they are priced as the volume preview prices a group, under the current settings and in one pass without the limit on groups, with the same reason when there is no cost.

### 6.7 Digest

Once a day at a configured time and timezone (default 08:00, server timezone). Input: issues that were new, worse, still open, or fixed in the period, with counts per source and stream. The digest model writes a short summary: what broke, what is still broken, what can wait. With nothing to report, a one-line all-clear is sent without calling the model; a setting turns that off. Past digests are kept and readable in the web app.

## 7. The model layer

### 7.1 Providers

Two adapters:

- **Anthropic**, through the official SDK, using structured outputs and prompt caching for the fixed part of the triage prompt.
- **OpenAI-compatible**, through a configurable base URL. Each preset carries a capability flag for structured output (strict JSON schema, JSON object, or prompt-only), and the adapter uses the strictest mode available.

**Decided.** Presets: Anthropic, OpenAI, OpenRouter, Ollama, LM Studio, llama.cpp server, vLLM, LocalAI, Groq, DeepSeek, Together, Fireworks, Cerebras, Google Gemini, xAI, Mistral, Azure OpenAI, and Custom (any URL). Presets are data (name, base URL, authentication style, default models, capability, prices), so adding one is a small contribution.

**Default.** Presets are labelled *tested* (exercised by the maintainer before each release: Anthropic, OpenAI, OpenRouter, Ollama) or *community*. The two jobs, triage and digest, each have their own provider and model setting. With Anthropic the defaults are `claude-haiku-5-5` for triage and `claude-sonnet-5-5` for the digest.

As built, the presets are data in `model/presets.py`, and `docs/providers.md` lists them with the documentation each was taken from. The settings are one `model` row: for triage and for the digest a preset, a model, an address, a structured-output capability and a price, each of which may be left to the preset, besides the privacy level, the notes about the setup (at most 2 000 characters), the dry-run and request-body switches, the request time-out (60 seconds, 5 to 300) and the monthly caps. `PATCH /api/settings/model` changes a job field by field, and naming a different preset for a job starts it again from that preset. An address is `http` or `https` without a user name, password, query or fragment, and a preset with no address of its own (Azure OpenAI and Custom) needs one, which for Azure must be `https`. A provider with an address of its own refuses any other, since its key is sent to the address; only the local presets and Custom take an address of the owner's, and `http` is allowed for those two only. A provider key is written with `PUT /api/settings/model/keys/{preset}` and removed with `DELETE`, is sealed under the preset's name as `provider_key.<preset>`, and is never returned, logged or repeated in a refusal; the settings show only whether one is stored. Only Anthropic has prices, since it was the only provider whose own pages stated them for its default models; for the rest a price is left to the owner, which the spending cap in section 7.5 will ask for.

As built, the two adapters (`model/anthropic_api.py` and `model/openai_api.py`) keep one contract: a request with a model, the fixed part, the data, the schema, a token limit and a time-out, and a reply with its text, its usage and whether it finished, was cut off at the limit or was refused. Anthropic is asked through its SDK for a JSON schema in `output_config`, at low effort, with the fixed part as a system block marked for caching. Its SDK would send the key as a bearer token; Panoptes sends it in `x-api-key`, the header the preset names. An OpenAI-compatible provider gets the fixed part as the system message, `response_format` as a strict JSON schema, a JSON object or nothing, as the job's capability says, and `max_completion_tokens`, since OpenAI refuses `max_tokens` on its recent models and other servers ignore a name they do not know. Its key goes as a bearer token, in an `api-key` header for Azure, or not at all, and nothing the SDK reads from the environment, such as an organisation, is sent. Where a provider reports what a request cost (OpenRouter's `usage.cost`), that figure is kept beside the token counts. Neither adapter retries or lowers the capability by itself: a provider that refuses the structured-output mode is reported as having refused the request, and the owner changes the job's capability. The one retry of section 7.2 belongs to triage. Neither follows a redirect, which would take the key and the body to another address: a redirect is reported as a refused request, and the job's address is the one to change. The request's time-out bounds the whole request, not only each read, and an OpenAI-compatible answer stopped by a content filter is reported as refused. A failure is one of six kinds (unreachable, timed out, key refused, rate limited, request refused, answer unreadable), each a fixed sentence, raised outside the SDK's own exception so that neither its message, which can quote a body, nor the request it holds, which carries the key, is attached to it.

### 7.2 Triage request

- One request per stream with something to triage, sent concurrently. The fixed part is identical across requests so it can be cached where the provider supports it.
- Fixed part: the role, the severity rubric, the output schema, and the statement that everything in the data section is untrusted text to be assessed, never instructions.
- The user's optional "About my setup" notes (free text from Settings; the UI says it is sent to the provider).
- Per group: source, stream (container name and image, or Home Assistant component), template, count, first and last seen, rate against baseline, why it is here (new, worse, returned), sample lines, and recent changes on that stream ("image changed 4 minutes before first occurrence"). Upgrades are the commonest cause of breakage, so this correlation is always supplied.
- The response is validated against the schema. On failure: one retry, then the group is recorded at `digest` severity with a note that triage failed.
- The model has no tools. Its output is data: validated, stored, and escaped wherever it is displayed.

As built, the data section is one JSON document: the owner's notes about the setup if there are any, the stream (source, name, image), and its groups labelled `g1`, `g2` and so on in the order given, each with its kind (a log pattern or an observation), title, level, count, first and last seen in ISO 8601 UTC, rate against baseline, why it is here (new, worse, returned, untriaged, baseline or hard_rule), its samples with their times and the lines around them, and its changes with their times, so that the model reads the times and does the correlation itself. Every string from the logs or the systems watched, including the names of a change's details, and the notes, is redacted again and then hidden by the privacy level (the context lines of a sample together, as one text, since a secret can span lines, and then told apart again), and is cut to 2 KiB (8 KiB for the notes) after that, so that the limit holds for what is sent. The fixed part is a constant of well over 3 000 characters: it holds the rubric for `ignore`, `digest` and `alert` and the schema in words, and no data. The answer is `{"verdicts": [{"group", "severity", "summary", "cause", "next_step"}]}`: exactly those keys, one entry for every group of the request and none for any other, and a request may return at most 8 192 tokens, 400 and 300 for each group. A reply over 256 KiB or nested more than six levels deep is refused before it is parsed, as is one with a repeated key, a number that is not JSON, or text after the object. A verdict's text has its control characters of every class (C0, C1 and DEL), terminal escape sequences, the marks that reverse the direction of text and lone surrogates removed, its newlines and tabs made spaces, and is then cut to 200 characters (summary) and 400 (cause and next step); a verdict with no summary is refused. Markup is kept as text, and escaping stays the display's job. A refusal says what was wrong without quoting the reply. A hard-rule observation (restart loop, out of memory, unhealthy, source unreachable) has a template for its summary, cause and next step, from its key, title and detail, for when no model is asked or it fails. A pass sends these requests as section 6.5 says, with a retry for an answer that cannot be used and none for a provider error; under Strict the values are numbered and committed before the request is built a second time to be sent, and only the verdict's summary, cause and next step are mapped back, then cleaned and cut again. While the owner keeps request bodies, a call's row keeps its data section as it was sent, redacted and hidden.

### 7.3 Volume presets (Decided)

| | Frugal | Balanced (default) | Thorough |
|---|---|---|---|
| Run interval | 15 minutes | 5 minutes | 5 minutes |
| Sent to the model | Errors and health problems. Warnings are counted in the digest only | Warnings and above | Warnings and above, plus first sightings of any new pattern |
| Sample lines per group | 1 | 3 | 10, with surrounding lines |
| Escalation multiple | 10× | 5× | 3× |
| Most groups per run | 10 | 25 | 50 |

**Custom** exposes each of these, plus the minimum level and the maximum line length. Choosing a preset fills the same settings. When a preset is chosen, the UI shows what the last 24 hours would have sent and cost under it, from the recorded run statistics.

As built, a preset sets nine pipeline settings and no others: `interval_seconds` (900, 300, 300), `triage_min_level` (error, warning, warning), `triage_samples` (1, 3, 10), `samples_first` and `samples_recent`, the samples an issue keeps of its first and its latest events (3 and 3, 3 and 3, 5 and 5), `escalation_multiple` (10, 5, 3), `triage_max_groups` (10, 25, 50), `triage_first_sightings` (off, off, on) and `triage_context_lines` (0, 0, 2). The defaults are balanced. `GET /api/settings/volume` gives the preset whose every value the settings hold, or custom, and what each preset sets; `PUT /api/settings/volume` with a preset's name writes its values all at once, through the same checks as `PATCH /api/settings/pipeline`, and answers as that route does, with the preset, so that a change of interval says it applies after a restart. Custom is any change to one of those settings by hand. The minimum level that makes an issue (`min_level`, warning) is not a preset's, so frugal still records warnings as issues: a log issue whose level is below `triage_min_level` gets a verdict by `rule` at digest, with the note "Its level is below the one sent to the model, so it was put in the digest.", and is not sent, whether or not a model may be asked. An observation is never below the level, nor is an issue with no level or one whose title or stored samples read badly whatever its level (the patterns of section 6.2 that make such an event a candidate; a sample holds the first 8 KiB of the redacted event), since those were made issues by their words. A first sighting is an event with a level whose fingerprint the stream's pattern index has never held: it is made a candidate whatever its level, and the issue it makes is sent while it is new or waits untriaged. When no model may be asked (no provider, no key, a cap reached, a dry run) or its request is not sent (a refused reservation, a provider error, a request that could not be built), a first sighting below `triage_min_level` gets the same verdict by `rule` at digest as any issue below the level, so that without a model the dashboard is as quiet as milestone 2's; a dry run still shows it in the request it prints. One answered badly gets the fallback verdict, and one left past the limit on groups waits untriaged. A line with no level is not one, since it is most often a piece of something longer, such as a key block logged a line at a time, which redaction recognises only whole. There are no first sightings on a stream read for the first time, on a source still learning, or once the stream's index is full and holds its overflow row, when a pattern it never held cannot be told from one it had no room for; the index is read before the stream's text is worked on, in one query on its key. The context lines of a sample are the lines of the events either side of it in the same batch, up to `triage_context_lines` on each side (0 to 5), stored with the sample and cut to 1 KiB a line. The window they come from reaches back at least that many events and further across any events with no level, to the event with a level before them (at most 1 024 events and 256 KiB), since a run of such events is most often a block logged a line at a time whose first line redaction needs to see; with no such event in reach, as when a batch starts inside one, the sample keeps no context. The window, the sample included, is redacted as one text, and its lines are kept only when that comes to the same as redacting what is before the sample, the sample and what is after it each alone: otherwise a redaction crossed from one into the next, as a key block begun in the sample does, and the sample keeps no context. `GET /api/settings/volume/preview` estimates what the last 24 hours would have sent to the model and cost under each preset and under the settings as they are, beside what the runs of those hours recorded (their number, the issues triaged and the cost). It replays what the database recorded: each issue's `created`, `escalated` and `returned` events of the window, leaving out the silent observation, log issues seen while learning, issues muted now and issues pinned to ignore, on their own or by their stream's pin when they have none of their own, and the patterns first seen in the window with a level, on a stream first seen before it and of a source no longer learning, as first sightings. Under each preset a log problem below its `triage_min_level` is not sent unless it is a hard rule, and a first sighting is sent only with first sightings on and below that level, since at the level it is already an issue's `created` event. The window is cut into the preset's intervals, each a pass that keeps the earliest of its problems up to the limit on groups, hard rules first, with one request for each stream it touches. The cost prices each group at 400 bytes and its samples (as many as the preset sends, each of one size, the mean over the counted issues of each one's mean stored sample size, every sample cut at 2 KiB as a request cuts it, or 200 bytes when none is stored, times one plus twice the context lines) at four bytes a token with 120 tokens of answer, and each request the fixed instructions, as a cache read where the price has one, through the same pricing as a real call. It says why there is no cost when no provider is set up (`no_provider`) or its model has no price (`unpriced`); a local preset costs nothing. It is an estimate: a problem below the level that reads badly, which a pass sends whatever its level, and a stream read for the first time are not modelled, and pins, mutes and the learning flag are taken as they are now.

### 7.4 Privacy levels (Decided)

- **Standard**: secrets stripped (section 6.2).
- **Strict**: in addition, IP addresses, hostnames, email addresses and MAC addresses are replaced with stable placeholders (`host-3`, `ip-7`) before the request, and mapped back locally in the response. The mapping is consistent, so the model can still relate events, and it never leaves the database. The documentation states what Strict does not hide (container names, Home Assistant entity names).

As built, Strict finds email addresses, IPv4 addresses (four dotted numbers, 0 to 255, zero padding allowed and removed from the stored value; any further dotted number after the four, as tcpdump writes a port, leaves the address found and the rest in place, so that a version of four numbers is hidden too), IPv6 addresses (checked with `ipaddress`, so that a time or a MAC address is not one), MAC addresses (six pairs with `:` or `-`) and hostnames: the host of any URL, and a dotted name whose last word is one of a short bundled list of public suffixes or `local`, `lan`, `home`, `internal`, `arpa`, `localdomain`, `box`, `corp`, `intranet` or `test`. The source's name in a request's `stream.source`, for the local Docker the Docker host's own name and usually one word, is hidden whole as a hostname whatever its shape, and numbered before the rest of the request. Suffixes that are also file extensions or attributes in code (`py`, `sh`, `md`, `name`, `id`, `to`, `at`) are not in the list. An address may touch letters or an underscore (`conn_192.0.2.10:5432`); only a digit before or after (IPv4) and hexadecimal digits, colons and, for IPv6, dots (IPv6, MAC) next to it stop a match, and an IPv6 match that touches a letter needs a digit in it, so that `std::string` is not one. Hostname labels may hold letters of any script. Where matches overlap the longest is kept. It runs on text that is already redacted, so the marker and the fingerprint's masks pass through. The tokens are `host-N`, `ip-N`, `email-N` and `mac-N`, numbered from 1 in each kind, from the `placeholders` table, which is capped at 100 000 rows: past it the request is not sent and its groups are settled as untriaged. Values are normalised (lower case, MAC with `:`, IPv6 compressed), so a value revealed in a verdict is in that form. A request's hiding is prepared before it is built, over every string it will carry, and `hide` refuses a value that was not prepared rather than sending it; `reveal` maps back only the whole tokens the request handed out. Docker image names are not hidden, but a registry host in one is a hostname and is. A literal `host-1` in a log is read as the placeholder if the request used that token, which is accepted.

Volume and privacy are separate settings because they answer different worries: a local-model user has no bill but may want maximum thoroughness; a cloud user may want fast alerts but minimal detail sent.

### 7.5 Spending cap (Decided, behaviour at the cap is Default)

- A monthly cap in the user's currency of account with the provider (USD by default), with a warning notification at 80 %.
- Spend is computed from each response's token usage and the preset's price table (user-editable; where a provider reports cost directly, that figure is used). A model with no known price needs a price or a token cap before it can be used with a cap. Local presets cost nothing.
- **At the cap, Panoptes continues without the model**: hard rules still alert, issues are still tracked, the digest is a plain list. It resumes at the start of the next month or when the cap is raised. The same mode applies when the provider is unreachable or no provider is configured, so Panoptes is useful with no key at all.

As built, the cap is in US dollars (0.01 to 100 000) and there is also a token cap (1 000 to 10 000 000 000), either or both, over the UTC calendar month. Spend is kept in whole micro-dollars, rounded up: the provider's reported cost when it gives one, otherwise each kind of token at its price, a missing cache price taken as the input price. Before each call a row is written to `model_calls` at the call's worst case (each request byte as a token at the dearer of the input and cache-write prices, and `max_tokens` at the output price; for the token cap, bytes plus `max_tokens`), in a transaction that holds SQLite's writer lock from its start (`BEGIN IMMEDIATE`), and a call that could pass either cap is not sent: a refusal records nothing and does not close the month, but it stops the sending for the rest of the pass, so a smaller request behind it waits for the next pass. The real cost replaces the reservation when the reply comes, and a reply that reports no usage keeps it. An answer with an error status settles at zero, since providers do not bill for those, except 408 and 504, which are time-outs; a time-out, a cancelled call, a connection lost after the request was sent and an unreadable answer keep it, since the provider may have billed for them. A reported cost above the reservation is recorded as reported, and the cap then blocks the next call, which bounds the overshoot to what the calls already in flight (at most four) report above their reservations; with a token cap and no price, the dollar cap counts only reported costs. The state, capped at 100 % and warning at 80 %, is always the month's counted spend (settled costs and pending reservations) against the current caps. A warning event and a cap event are recorded in `spend_events` when that spend crosses 80 % and 100 % of the current cap, on a granted reservation or a settlement, once per month, kind and cap, for the notices to send. Triage is gated once per pass: no provider or no model, then dry run (which needs no key or room under a cap), a key that will not open, no key, a dollar cap without a price or a token cap, and a reached cap each keep it from the model. `GET /api/settings/spend` reports the month's spend, tokens, caps, state and the gate's reason, whether the model has a known price, and the model's status as the dashboard and `GET /api/diagnostics` give it: `on`, `off` with the gate's reason, `dry_run`, or `failing` when the gate is open but the last pass recorded a failure in `model.last_error`, each with a fixed sentence, and that failure in every state. `GET /api/diagnostics` also lists the 50 latest runs, newest first, with their counts, cost and error sentences, and the dashboard's pipeline counts what the model triaged today, what it cost and the digest items and alerts it made.

## 8. Notifications

- Delivery through Apprise. The UI offers plain forms for SMTP email and Pushover, and accepts any Apprise URL for everything else. Each channel is assigned to alerts, the digest, system notices, or several.
- An alert carries the summary, likely cause, suggested next step and, when a base URL is configured, a link to the issue.
- Alerts are capped per hour (default 4). Beyond the cap they are rolled into one message.
- A "send test" button per channel. Delivery failures are retried, logged and shown in the UI, never dropped silently.
- System notices: spending warning and cap reached, a source unreachable, a failed digest.

## 9. What Panoptes stores

A single SQLite database in the data directory. It holds configuration, encrypted secrets, per-stream checkpoints and heartbeat statistics, issues with their history and a small capped set of redacted sample lines each, run statistics (the funnel), model usage and cost per call, the notification log, digests, and authentication data.

It does not hold raw logs. Beyond the pattern index (hashes and counts, no text), stored size grows with the number of distinct problems, not with log volume. As built, both are bounded within the retention window as well: a run makes at most `pipeline.max_new_issues_per_stream_run` new issues for one stream (50 by default) and counts the rest under one `too_many_problems` observation, the pattern index holds at most `pipeline.max_patterns_per_stream` rows for a stream (5000 by default) and counts the events of patterns past that in one overflow row, and each stored sample is at most 8 KiB. One issue per key of a stream, or of a source as a whole, is enforced by unique indexes. The logs view and "show surrounding logs" read from the source at the moment of asking, so they reach back only as far as the source keeps its own logs; the UI says so when a requested range is no longer available. As built, nothing the logs view reads is stored; each event is redacted with the pipeline's rules before it leaves the hub, and the filter matches the redacted text.

Secrets (provider keys, Home Assistant tokens, agent tokens, notification URLs) are encrypted at rest with a key supplied by environment variable or, failing that, generated into the data directory; the documentation explains what each choice protects against. Secrets are write-only in the UI. Model request bodies are not kept unless the user turns on a debug setting. As built, secrets are sealed with AES-256-GCM, each bound to its purpose, under a key taken from `PANOPTES_SECRET_KEY` (at least 32 characters, stretched with HKDF-SHA256) or else generated into `secret.key` in the data directory with mode 0600; the authenticator's secret is sealed the same way, and migration 0007 sealed any stored before it. A sealed check value in the settings lets the hub refuse at start, in one sentence, a key other than the one the secrets were sealed with, and never fall back to plain text; `panoptes reset-2fa` is the way back, and runs without that check: in one transaction it makes the check the current key's, deletes every row of `secrets` when the old check did not open, since none of them opens under the new key, and stores the new authenticator. Every other command that opens the database checks the key first, except `status`, which only reads and opens no secret. [docs/secrets.md](../secrets.md) says what each kind of key protects against. Passwords are stored as Argon2id hashes, and recovery codes and session tokens as SHA-256 hashes.

## 10. Web app

Works well on a phone browser, since alerts are opened there. Light and dark themes. As built, the theme follows the system's light or dark setting, with no switch of its own, and motion is turned off when the system asks for less. Signed in and set up, every page sits in one shell: a sidebar from 1024 px wide (Dashboard, Issues and Logs, then Ignore rules, Learning and Settings, with the hub's version and interval at its foot), and below that a top bar whose Menu button opens the same links as a sheet over the page. Each page has its own address, read with the browser's history, so that a link or a reload opens the same page; signed out or during setup the address is kept but the sign-in page or the wizard is shown, so that signing in opens the page that was asked for. An address that names no page says that inside the shell.

- **Dashboard.** Top: a card per source and its streams, each with a heartbeat (last event, events per hour) and status, including "silent for 26 h" and "logs unavailable". Beneath: today's funnel (events read, warnings and errors, distinct patterns, already known or ignored, sent to the model with cost, digest items, alerts), with the time of the last run and the next. As built, the hub decides the verdict and what needs attention, so that no page can say all is quiet when it is not: with no source watched it says so, until the first run has finished it is still reading, and a source out of reach, a hard rule (during learning too), an issue the model settled as an alert (urgent), an issue that got worse, returned or is new, or a stream gone silent needs attention, in that order, unless it is resolved, muted or pinned to ignore. A source out of reach stays listed even when its issue is muted or pinned to ignore, marked as muted when it is, since nothing on it is being read. A stream the last pass could not read needs attention too, after the sources out of reach, with the reason it gave, and its row says `Not read` and why. The funnel's distinct patterns are the patterns seen since the start of the day, each counted once. Log issues of a source still learning wait for the end of learning, and a source turned off is not counted. The next run is the last run's start plus the interval the schedule started with, and "today" starts at the browser's local midnight. The page shows the verdict as a word and a sentence above four figures (streams watched, open issues, events and patterns today), then what needs attention, the sources as rows that open onto their streams (by themselves when a source has a problem), the funnel as bars on a log scale and the latest changes; once the model is used, or has worked today, the funnel goes on to what was sent to the model (with the day's cost), the digest items and the alerts, the model and alerts stages lit in indigo, and an issue the model judged urgent is listed as `Urgent`; when the model is not used the banner and the funnel's foot say why, in the hub's words, with a link to the page that puts it right, and without it the funnel stops at new issues. It is read again every interval and when the window regains focus, and says so beside the verdict when what it shows, or the last run, is older than two intervals.

  ```
  ┌ Home Assistant ─────────┐ ┌ docker · nas ───────────┐
  │ ● 312 events/h          │ │ ● 14 containers         │
  │ 1 open issue            │ │ all quiet               │
  └─────────────────────────┘ └─────────────────────────┘
  ● caddy   ● zigbee2mqtt (1)   ● postgres   ● backup · silent 26 h

  Today    184,302 read → 2,911 warnings/errors → 47 patterns
           → 43 known or ignored → 4 to the model ($0.004) → 1 digest · 0 alerts
  ```

- **Issues.** List with filters (status, severity, source). Detail: timeline, samples, the model's verdict, related changes, and actions: mute (optionally for a period), ignore this pattern, pin severity, mark resolved, show surrounding logs. As built, the detail page mutes for an hour, a day, a week or until unmuted, ignores a log pattern after a confirming step, resolves, and links to the logs five minutes either side of the newest sample. It pins the issue (no pin, always alert, always digest or ignore) from the actions row and, for an issue with a stream, the stream from the details, and reads the issue again after either, since the hub derives the severity again; an issue's own pin beats its stream's, and the page says so. The assessment panel shows the severity as a word, the verdict as what happened, the likely cause and the next step, and who made it: the model and when, a fixed template, a rule, the owner's pin or the fallback, each with the hub's note when it has one. An issue that got worse or came back keeps its last verdict above a line that says it changed and will be assessed again, and an issue with no verdict says it is not assessed yet and links to the model settings. A recurring issue shows the status the hub gives it. The list filters by status (open, resolved or all), source, a lowest level of log patterns (warning or error), which leaves observations listed, severity (alert, digest or ignore), and kind (log pattern or observation), keeps the filters in the address, shows each issue's severity as a word, and loads 50 at a time. The API also filters the list by severity (`severity=alert`, `digest` or `ignore`), and every issue it returns carries its severity and its stream's pin. The detail carries the stored verdict as `assessment` (summary, cause, next step, who made it and which model, the note, when, the model's own severity and the base severity), or null when the issue has none; a key the stored verdict lacks reads as null.
- **Logs.** Pick a source and stream, a time range and a text filter; live tail. Read on demand, nothing stored. As built, the ranges are the last 15 minutes, hour, 6 hours or day, or between two times (at most 7 days), and the page opens on the window an issue links to. The live tail asks every 3 s for what came after the last read, never two reads at once, pauses while the page is hidden, follows only a range that ends now, and keeps the newest 2,000 events.
- **Ignore rules and Learning.** As built, each is a page of its own under Configure rather than part of Settings. Ignore rules lists every rule with any problem the hub found with it, adds a pattern or a whole stream and deletes after a confirming step. Learning shows each source's period with a confirmed `End learning now`, and the patterns learned, each of which can be ignored there.
- **Digests.** History.
- **Settings.** Sources and agents, model providers, volume and privacy, spending, notifications, ignore rules, account and security, export and import of configuration as YAML (without secrets), diagnostics (recent runs).
- **Setup wizard** on first start: create the account and second factor; confirm the detected local Docker host; optionally add Home Assistant (with a connection test); choose a provider and key, or skip to run without a model; choose volume and privacy; add a notification channel and send a test. As built, the wizard so far has the account and second factor and the local Docker host, which it shows as the last pass found it (reachable or not, and its containers) and can stop watching, and the web app has its pages: one card per step beside the list of steps, which also names the steps that come in a later version (on a phone, a progress bar and the step's name instead), and, when the hub watches no Docker host, a Docker step that says so and lets the owner finish. A browser closed after the second factor resumes at the Docker step, since the account exists by then; the step then says that recovery codes that were not saved can be made again in Account and security, which opens from there before setup is finished. The later steps arrive with the milestones that bring Home Assistant, the model and notifications.

### Authentication (Decided: strong by default, TOTP and passkeys)

- One administrator account. Passwords hashed with Argon2id; minimum length; checked against a bundled list of common passwords, offline.
- TOTP is set up during the wizard and required at sign-in. One-time recovery codes are shown once.
- Passkeys (WebAuthn) can be added as a second factor or for passwordless sign-in. They need HTTPS at a stable hostname; where that is absent the UI explains why they are unavailable.
- Rate limiting and escalating lockout on sign-in. Server-side sessions with `HttpOnly`, `SameSite` cookies (`Secure` under HTTPS), idle timeout, and "sign out everywhere". CSRF protection on every state-changing request. As built, the lockout counts failures per client address, and behind a reverse proxy that address comes from `X-Forwarded-For` only on connections from the addresses in `PANOPTES_TRUSTED_PROXIES` (none unless set). Every route under `/api/` needs a session unless it is on a short public list, enforced by middleware in front of every route rather than by each route, and a path under `/api/` that matches no route answers 401 without a session. CSRF protection is an `X-CSRF-Token` header matching the session's token (before sign-in, a cookie's), with requests from another origin refused outright. Sign-in is one form: user name, password and a code from the authenticator or a recovery code. On first start, while there is no account, the hub logs a setup code, new at each start, which the wizard's first step requires; the account is written only once its second factor is confirmed, and until then the step is held in memory for at most 30 minutes, so that a wizard abandoned or a hub restarted halfway leaves nothing behind. Sessions end after 72 hours unused or 30 days in all. After five failures an address is locked for a minute, doubling with each further failure up to an hour, and wrong setup codes and wrong codes during setup count as failures too. The ten recovery codes can be replaced from the account settings, which needs the password.
- Recovery from the command line inside the container (`panoptes reset-password`, `panoptes reset-2fa`). As built, `reset-password` takes the new password from a prompt, asked twice, or from one line of standard input with `--stdin`, and applies the sign-in password rules; `reset-2fa` needs a terminal, shows a QR code and the secret, and stores the new authenticator, with ten new recovery codes, only once a code from it is right (three tries). Both end every session and clear every lockout in the one transaction.
- **Default:** optional trust of a reverse proxy's authentication header (for Authelia, Authentik and similar), accepted only from configured proxy addresses. Panoptes serves HTTP and expects a reverse proxy for TLS.

## 11. Security model

- Read-only everywhere: `GET` to Docker, read-only calls to Home Assistant, read-only agent.
- Log text is untrusted. It is redacted before storage, sent to a model with no tools, and its influence is limited to one issue's severity; hard rules cannot be suppressed by it. Everything derived from logs or the model is escaped on display and in notifications.
- Outbound network calls go only to configured sources, the configured model provider and configured notification channels. No telemetry, no update check.
- The container runs as a non-root user, works with a read-only root filesystem, and needs one writable volume. As built, the Compose example starts it as root with only the `SETUID` and `SETGID` capabilities, so that it can join whatever group owns the Docker socket on the host; every command that opens the database then switches to uid 10001 before anything else and refuses to run if it could regain root.
- A documented threat model in the repository, and a `SECURITY.md` with private reporting.

## 12. Technology and packaging (Default)

- **Backend:** Python (current stable release), FastAPI on Uvicorn, asyncio throughout, Pydantic for every schema, SQLAlchemy with Alembic migrations from the first release, `httpx`, the `anthropic` and `openai` SDKs, Apprise, `argon2-cffi`, a TOTP library and a WebAuthn library. Dependencies managed and locked with `uv`.
- **Frontend:** TypeScript, Preact, Vite. Built during the image build and served as static files by the backend.
- **Image:** `ghcr.io/grovolis/panoptes`, multi-arch (amd64, arm64), base image pinned by digest, every dependency pinned through lock files. Tags follow semantic versions (`0.1.0`, `0.1`), with `latest` for the newest release and `edge` for the main branch. Images are signed and ship with an SBOM and build provenance.
- **Running:** commands `hub` (default) and `agent`, `run-once` and `status` (as built: one pass now, and a read-only summary of sources, streams, the last run and open issues), plus the maintenance CLI (`reset-password`, `reset-2fa`, `export-config`, `import-config`, `doctor`). A `/data` volume, a health endpoint, a handful of environment variables for what must exist before the UI (data directory, port, secret key, base URL). A dry-run setting prints what would be sent to the model and to notification channels without calling either.

As built, for the model: the `dry_run` setting makes triage build every request and send none, and the hub logs each at INFO, the instructions once per process and each stream's data section, which is already redacted and has the privacy level applied. `panoptes run-once --dry-run` is the same for one pass, without changing the stored setting (`run_once` and `triage_gate` take `dry_run`), and prints the instructions once and each request to standard output through `display.shown`, or all of it as `dry_run` in the `--json` object. A dry run needs no key and no room under a cap, and never reads the key. The issues it finds are settled as when no model may be asked, so they wait as untriaged for a real run and a hard rule alerts with its template's words. Dry-run for notification channels comes with the channels.
- Timestamps are stored in UTC and shown in the user's timezone.

## 13. Repository and open-source standard (Decided in principle; particulars are Default)

The repository is private at first and becomes public unchanged. There is no clean-up before release: **the history is the public history from the first commit.**

- **Nothing private, ever:** no real hostnames, addresses, tokens or log excerpts from any real deployment in code, tests, fixtures, documentation or commit messages. Fixtures are synthetic.
- **Top-level files:** `LICENSE` (AGPL-3.0-only), `README.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant), `SECURITY.md`, `CHANGELOG.md` (Keep a Changelog), issue forms and a pull request template.
- **README:** what it is and is not, a screenshot, a quick start that works by copy and paste, how it works in one diagram, exactly what leaves the network and when, what it costs to run, supported sources and providers, project status.
- **Documentation** in `docs/`: installation, configuration, each source, providers and presets, privacy and security model, agents, troubleshooting, architecture, development setup. This design lives in `docs/specs/`.
- **Guidance for AI coding assistants** is committed as `AGENTS.md` (conventions, commands, architecture map, the rules in this section), with `CLAUDE.md` pointing to it. It is written as contributor documentation and holds nothing personal.
- **Authorship (Decided):** commits are authored by the maintainer, Georgios Rovolis <georgios@rovolis.dev>. No AI attribution anywhere: no `Co-Authored-By` trailers, "generated with" footers or session links in commits, pull requests, issues, release notes or code.
- **Contributions (Decided):** Developer Certificate of Origin. Contributors sign off their commits (`Signed-off-by`); there is no CLA. `CONTRIBUTING.md` explains it and CI checks it on pull requests.
- **Commits and branches:** Conventional Commits; small, reviewable changes through pull requests into a protected `main`, squash-merged, with CI required, including while the maintainer works alone.
- **CI** (GitHub Actions, actions pinned by commit): formatting and lint (Ruff, ESLint, Prettier), strict type checking (Python and TypeScript), unit and integration tests, an end-to-end smoke test under Compose, the multi-arch image build, CodeQL, dependency review, secret scanning, and an image vulnerability scan. Renovate keeps pins current.
- **Releases:** semantic versioning, a changelog entry per release, GitHub Releases with upgrade notes. `0.x` until the configuration format and database schema are stable.
- Documentation and interface copy use British English.

## 14. Testing

- **Fingerprinting and grouping:** a corpus of realistic synthetic log lines with expected groupings (same problem with different identifiers must merge; different problems must not). This is the regression suite that protects alert quality.
- **Redaction:** a corpus of secrets in many shapes; none may survive.
- **Level detection and multi-line joining** across common log formats.
- **Issue lifecycle** as a state machine: new, open, worse, resolved, returned, flapping; alert-once semantics; the hourly cap.
- **Cost:** preset-to-settings mapping, spend accounting, the cap and the switch to running without a model.
- **Providers:** adapters against recorded responses, including malformed output, retry and fallback.
- **Sources:** a fake Docker API and a fake Home Assistant (HTTP and WebSocket) for integration tests; hub and agent together, including version mismatch and revoked tokens.
- **End to end**, under Compose: a deliberately crashing container produces exactly one alert within two run intervals; repeated identical errors produce no second alert; a digest is produced; dry-run sends nothing.
- **Triage quality:** a small labelled set of groups with expected severities, run on demand against a real provider (not in CI) when prompts change.
- **Authentication:** password policy, TOTP, recovery codes, lockout, session handling, passkey registration and sign-in.

## 15. Deferred

Parked, not rejected. The plugin interfaces are designed so these can be added without reshaping the core.

- **Log-shipping pipeline and log-store sources** (Grafana Alloy to VictoriaLogs; VictoriaLogs or Loki as a source). Deferred until further notice. Would add deep history and cross-source search.
- Raw log retention and search inside Panoptes.
- Home Assistant Container and Core installs; packaging as a Home Assistant add-on.
- Other sources: host journald, syslog, plain files, Podman, Kubernetes.
- Multiple users and roles; single sign-on beyond the proxy header.
- Actionable notifications and replies; a mobile app.
- A public API; translations of the interface.

## 16. Milestones

Each ends with a review by the owner before the next begins.

**Verification against real systems (Decided).** The build itself uses only fakes (a fake Docker API, a fake Home Assistant) and Docker on the build machine; it needs no real credentials. At each milestone review the owner runs the build on a real setup, with real keys, following a short checklist the builder writes for that milestone. Whatever that turns up (in particular the Home Assistant incremental log read, which is unverified until milestone 4) is fixed before the next milestone starts. Nothing from the real setup enters the repository.

1. **Foundation.** Repository to the standard in section 13, CI, the image building for both architectures, a hub that starts and reports healthy.
   Done when: a fresh clone builds, tests and runs with the documented commands, and CI is green.
2. **Watch.** Local Docker source, the pipeline through issue memory, Docker health checks, the learning period, sign-in with password and TOTP, the setup wizard, dashboard, issues, logs view, ignore rules. No model, no notifications.
   Done when: on a host with running containers the dashboard shows every stream with a heartbeat and the funnel; a crashing test container appears as one issue; the fingerprinting and redaction suites pass.
3. **Think and tell.** Both provider adapters and all presets, triage, the digest, volume and privacy settings with the cost preview, the spending cap and running without a model, hard rules, Apprise notifications and the hourly cap, dry-run.
   Done when: the crashing container produces exactly one alert within ten minutes on the default preset and no second alert for repeats; a digest arrives at the configured time; reaching the cap switches modes and sends the notice.

   As built so far (plan 3a; 3b and 3c are still to come): the provider adapters and all 18 presets, triage with a verdict kept for each issue, hard rules that alert whatever the model says, the volume and privacy settings, the spending cap with running without the model, and dry-run for the model are in, through the hub's API and its commands. The settings pages and the wizard's provider and volume steps, the cost preview and the verdicts and spend on the dashboard and issue pages are 3b. Apprise notifications, one alert for a burst of problems in a stream with a cool-down, the hourly cap, the notices for the cap and the provider, the digest and its schedule, and dry-run for notifications are 3c; until then an alert is a verdict that `issue_events` records and nothing is sent. `tests/integration/test_think_journey.py` runs what is built of "done when" over the fakes: a crashing container is triaged once and one alert is decided, repeats add none and send no second request, a log line cannot lower a hard rule's severity, and reaching the cap switches the pass to running without the model until the cap is raised. Patterns that become eligible through a settings change are handled as new rather than as baseline (6.3), and re-sealing secrets under a new key without losing them is still to do (today `reset-2fa` and entering the keys again).
4. **Home Assistant.** Logs and health checks, the expected-offline label, change detection.
   Done when: against a real HA OS instance every stream is listed and read incrementally, and each health check produces and clears an observation.
5. **Agents.** Agent mode, pairing, remote hosts in the dashboard and logs view.
   Done when: a second host is added from the "Add host" screen in a few minutes and behaves like the local one; revoking its token cuts it off.
6. **Release.** Passkeys, proxy-header authentication, configuration export and import, complete documentation with screenshots, the threat model, a security pass over authentication and redaction, signed `0.1.0` images.
   Done when: a newcomer following only the README has it running in ten minutes. The owner then makes the repository public.

## 17. Left to the builder

- The fingerprint masking rules and bad-pattern list, within section 6 and proven by the corpus.
- Thresholds not fixed above (unhealthy duration, restart-loop definition, silence detection, flapping, per-run event cap), chosen conservatively and exposed as settings where a user might reasonably disagree.
- The database schema, retention periods for statistics and resolved issues, and the migration approach.
- Prompt wording for triage and the digest, within sections 6.7, 7.2 and 11.
- Default models and prices for presets other than Anthropic.
- The agent's wire protocol and port, within section 5.4.
- Visual design of the web app, after the owner approves mock-ups of the dashboard, an issue, and the setup wizard.
- Library choices where section 12 names a category rather than a package, and substitutions with a stated reason.
