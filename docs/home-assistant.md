# Home Assistant

Panoptes reads the logs of a Home Assistant OS instance and asks it, once a pass, whether anything is wrong with itself. This page says how to set it up, what Panoptes reads and how, what each finding means, and what Panoptes never does.

Home Assistant OS only: the logs come through the Supervisor, which other installation types do not have.

## Minimum version

Home Assistant **2026.11.1**, the version the source was written and checked against. Older versions are untested, and may work or may not. If a version before this one gives you trouble, say so in an issue.

## Setting it up

Home Assistant has no read-only tokens. A long-lived access token acts as the user who made it, and the Supervisor's log endpoints are open only to an administrator, so the token has to be an administrator's. To keep that power apart from your own account, make a user for Panoptes alone, so that its token can be revoked without touching anything else.

1. In Home Assistant, open Settings, People, Users and add a user for Panoptes. Give it a long password you will not need again, and turn on **Administrator**.
2. Sign in as that user, open its profile, Security, and under Long-lived access tokens choose **Create token**. Name it `Panoptes`, and copy the token at once: Home Assistant shows it only once.
3. In Panoptes, add it in the setup wizard's Home Assistant step, or under Settings, Sources. Enter the address Panoptes can reach Home Assistant at, such as `http://192.0.2.10:8123`, and paste the token. The address is `http` or `https` with a host and an optional port, and nothing after it: no path, no user name or password, no query. Name it as you like.
4. Choose **Test**. Panoptes reads Home Assistant's configuration over its WebSocket API and the newest entry of the core log through the Supervisor, and if either fails it says which and why. The source is added only once the test passes.

An address that starts with `https` makes the WebSocket encrypted too. Behind a reverse proxy, give the address the proxy serves. The token is sent only to that address.

To cut Panoptes off, delete the token in the Panoptes user's profile or delete the user. The next pass finds the source unreachable and says the token was refused. To change the token or the address in Panoptes, use Settings, Sources; a new address is taken only together with its token, so that the stored token never goes to an address it was not entered for.

A new source has a learning period of its own, from when it was added, like the local Docker host. Its problems are recorded and not alerted while it learns, and the learning review shows what it took as normal.

## What Panoptes reads

### Logs

Each pass lists the streams and reads what is new in each.

| Stream | Where it comes from |
|---|---|
| `core` | Home Assistant Core, `/api/hassio/core/logs` |
| `supervisor` | the Supervisor, `/api/hassio/supervisor/logs` |
| `host` | the operating system's journal, `/api/hassio/host/logs` |
| `addon:<slug>` | each add-on, `/api/hassio/addons/<slug>/logs` |

An add-on that is stopped is not listed, since it has said what it had to say; one that is in any other state may still be failing, so it is. Each request is a `GET` with `Accept: text/plain`.

The Supervisor serves its journal by cursor. A request names a range of entries, `Range: entries=<cursor>:<skip>:<count>`, and the answer carries the cursor of its first entry. Panoptes keeps the cursor of the last entry it read for each stream, and on the next pass reads from there to the newest entry: what is new is read once and nothing is read twice, the journal running on across restarts, so a cursor from before one still reads through the rest of that boot and into the new one. Entries that arrive while a pass reads wait for the next. Panoptes never sends a range without a positive count, since `entries=:-0:` is the whole journal.

- A stream's first read, or one after the journal no longer holds its cursor, takes the newest 500 entries by default, a setting under Settings, Watching ("Home Assistant log entries to read the first time", 50 to 5 000).
- After a restart, a stream of core, the Supervisor or the host that is read for the first time reads the end of the boot before as well, the newest 200 entries of `/api/hassio/<target>/logs/boots/-1`, since the cause of a restart is usually there. Streams that already have a cursor do not need it.
- A line that starts with a date and time takes that time, in Home Assistant's own time zone when it has none; a line without one, such as a traceback's, takes the time of the line before. A time before 2000 or more than a day ahead counts as no time at all.
- A pass is held to the same limits as for Docker, on the events, the bytes and the length of a line. When a read passes the bytes it is allowed, Panoptes asks again for fewer entries, so that the next pass starts at the first one not delivered and loses none.

### Other reads

Every other read is a read-only WebSocket command. A pass opens two connections and closes each when it is done, one to list the streams and one for the health checks, and signs each in with the token, which is the connection's handshake (`auth`) and not a command. These are all the commands, and Panoptes refuses to send any other.

| Command | Used for |
|---|---|
| `get_config` | the version, the time zone, the connection test |
| `supervisor/api` with `method: get` | the add-ons, and the versions of the Supervisor and the operating system |
| `repairs/list_issues` | open repairs |
| `config_entries/get` | integrations and their state |
| `config/device_registry/list` | devices |
| `config/entity_registry/list` | the entities of each device |
| `config/label_registry/list` | the expected-offline label |
| `get_states` | which entities are unavailable, and the names of automations and scripts |
| `trace/list` | the runs of automations and scripts |

Each REST request has 10 seconds and each WebSocket command 15. A refused token, a lost connection, a time-out or an answer of 500 or more ends the source's pass, and the next pass tries again. A health check Home Assistant refuses, or answers in a shape Panoptes cannot read, is one of the pass's errors and leaves what the checks found as it was, while the logs are still read.

## Health checks

After listing the streams, each pass asks Home Assistant about itself. Every finding is an issue of the source as a whole, not of one stream, and goes to triage like a problem found in a log, with a title in Panoptes's words and the name from Home Assistant after a colon. None is a hard rule. A finding that stops being found clears once two passes in a row do not see it, and the issue resolves.

| What | Key | Meaning |
|---|---|---|
| A repair is open | `repair:<domain>:<issue_id>` | Settings, Repairs in Home Assistant lists it, and it has not been ignored there. |
| An integration is not working | `integration:<entry_id>` | Its state is `setup_error`, `setup_retry`, `failed_unload` or `migration_error`. The detail says which, and gives Home Assistant's reason when there is one. |
| A device is offline | `device_offline:<device_id>` | Every entity of the device that is in use is `unavailable`. |
| Many devices of one integration are offline | `devices_offline:<entry_id>` | More than 10 devices of one integration are offline at once. |
| An automation failed | `automation_error:<item_id>` | A run of it ended in an error. |
| A script failed | `script_error:<item_id>` | A run of it ended in an error. |

A repair or an integration stays until it is put right. An automation or a script is reported once for a failed run, by its friendly name, however many runs fail, and is let go once passes have gone by without another. A run that finished, stopped at a condition or was aborted did what it was told. After a hub restart Panoptes no longer remembers what it reported, so a run from the interval before the pass is taken as new, and one older than that is missed.

### Devices

Many entities are unavailable on a healthy instance, so only a whole device counts as offline: every one of its entities that is neither disabled nor hidden must be unavailable, and there must be at least one. A disabled device is skipped. A device in an integration that is reported as failed in the same pass is not reported, since the integration is its cause.

A bridge or a coordinator that goes down takes all its devices with it. When more than 10 devices of one integration are offline together, Panoptes raises one finding, "N devices of *the integration's title* are offline", with the names of the first 10 and a count of the rest, rather than one for each, and it clears as one when the devices come back. Ten or fewer are one finding each.

### The expected-offline label

Some devices are offline by design, such as a seasonal light or a phone that leaves the house. Give the device, or any of its entities that is in use (neither disabled nor hidden), a label in Home Assistant and Panoptes skips it. The label is matched by its id or by its name, in any case, and is `expected_offline` unless you change it: the setting is "Home Assistant label of devices expected to be offline", under Settings, Watching, of 1 to 60 characters. A change applies from the next pass. The label is a setting of the hub and applies to every Home Assistant source.

## Version changes

When a new version of core, the Supervisor, the operating system or an add-on is seen, Panoptes records an update, with the old and new version, at the time of the pass. It is shown beside the issues of that stream, which often start with the update, in the activity feed as "updated from X to Y", and told to triage with the problem. A version missing on either side is not a change, and one missing for a pass keeps the last known.

## What Panoptes never does

- It writes nothing to Home Assistant. It sends `GET` requests and the WebSocket commands listed above, and nothing that calls a service, fires an event, restarts, updates or changes anything. `supervisor/api` is sent only with `method: get`. It never opens a log's `follow` stream, which would hold a connection open for ever.
- It follows no redirect, since one would take the token to another address.
- It sends the token only to the address you entered for it. The token is sealed at rest, never returned by the API or shown in the web app, and never written to a log, an error, a notification or a model request, at any level. A refusal never repeats it. Settings shows only whether one is stored.
- It stores no raw logs. What it reads is redacted before it is kept or sent, as for any source, and what the model is sent is described in [privacy.md](privacy.md). The Strict privacy level does not hide the names of Home Assistant's entities, areas and devices, which findings carry, nor container names; that page lists what it leaves in.
