# Backups and upgrades

Panoptes keeps everything it knows in one SQLite database, `panoptes.db` in its data volume (`/data` in the container). It copies that database by itself, so that an upgrade that goes wrong or a damaged file costs at most a day.

## What is copied, and when

- **Every night**, at 03:30 in the digest's time zone, or, when the hub was not running then, as soon as it runs later that day. A night missed while the hub was down is not made up, and a night whose copy fails is tried again only the next night, with a notice saying so.
- **Before every upgrade** of the database. When a new version of Panoptes starts on a database made by an older one, it copies the database before it changes anything. If the copy cannot be written, because the disk is full or `/data/backups` cannot be written to, the hub does not upgrade and does not start, and says why; the database is left exactly as it was. A copy needs free space of about the database's size.

The copies go to `/data/backups`, a folder only the user Panoptes runs as can open, each file readable by that user alone. Each copy is checked once it is written, and a copy that fails the check or is cut short is never kept under its name. They are named by kind, by when they were made and by the schema revision they hold:

- `panoptes-nightly-2026-11-19-r0012.db`, for the night of 19 November, in the digest's time zone.
- `panoptes-premigrate-20261119T082210Z-r0011-to-r0012.db`, made at 08:22:10 UTC before upgrading from revision 0011 to 0012. The copy is at revision 0011.

Panoptes keeps the seven newest nightly copies and the three newest made before an upgrade, and removes the older ones. The older copies made before an upgrade are removed only once the upgrade has succeeded. An upgrade that fails part of the way changes nothing in the database, so a hub that fails to start and starts again keeps the copy made at the first attempt and makes no more.

A copy made before an upgrade of a database older than revision 0007 still holds the authenticator's secret unsealed, as that database did, until later upgrades prune the copy. In the same way, what the nightly housekeeping prunes or forgets (old runs, resolved issues' samples, periods a host was out of reach, the bursts a stream's lines came in and the judged runs of routines, stories whose issues all resolved long ago, resolved noise nobody touched, unused Strict placeholders, a container gone for longer than it is remembered, with its resolved issues) stays in the copies made before it ran: for up to seven days in a nightly copy, and until three later upgrades in a copy made before one.

A power cut or a killed container never damages the database, but it may lose what Panoptes wrote in the last moments before it, which the next pass reads again from the hosts' logs. The night also refreshes the statistics SQLite uses to choose how to answer a read, once its pruning is done.

`panoptes doctor` lists how many copies of each kind there are and how old the newest nightly copy is, and warns when it is more than 36 hours old or there is none, or when the data volume has too little free space for the next copy.

A copy is a whole database, with every issue, setting and sealed secret, compacted, so it is often smaller than `panoptes.db` itself.

## The secret key is not copied

The secrets in the database, such as the authenticator's secret, the provider keys and the channels' addresses, are sealed with the secret key, and a copy holds them sealed. The key itself, `secret.key` in the data volume or `PANOPTES_SECRET_KEY`, is never put in `/data/backups`. A copy opens only with the key it was made under, so keep the key apart from the copies, as [docs/secrets.md](secrets.md) explains. A copy restored without its key starts only after `reset-2fa`, which deletes the secrets that no longer open.

## Copying the backups somewhere else

The copies are in the same volume as the database, so they help against a bad upgrade or a damaged file, not against losing the disk. To keep copies elsewhere too, copy the files in `/data/backups` off the machine with whatever backs up the rest of it. Each file is complete on its own and is never changed once written, so copying them while the hub runs is safe.

## Restoring a copy

`panoptes restore` puts a copy back in place of the database, with the hub stopped.

1. Stop the hub:

   ```sh
   docker compose stop panoptes
   ```

2. Choose a copy. This lists them:

   ```sh
   docker compose run --rm --no-deps --user 10001:10001 --entrypoint ls panoptes /data/backups
   ```

3. Restore it, by its name in `/data/backups` or by its path in the container:

   ```sh
   docker compose run --rm --no-deps --user 10001:10001 panoptes restore panoptes-nightly-2026-11-19-r0012.db
   ```

4. Start the hub with the same secret key as when the copy was made:

   ```sh
   docker compose up -d
   ```

The restore checks the copy before it changes anything, and refuses a file that is not a Panoptes database, one that fails its check, and one made by a newer Panoptes than the image it runs from. It refuses while the hub is running: a running hub holds a lock on `/data/hub.lock` for as long as it runs, which the restore sees from any container that shares the volume, and the restore holds the same lock while it works, so the hub cannot start beneath it. A second hub started on the same volume refuses for the same reason. The restore also refuses while a pass holds the run lease, which happens after a pass was cut short, while `panoptes run-once` runs, or while a hub older than this version runs, since an older hub holds no lock; it says when the lease runs out. Run it with `docker compose run` as above rather than `docker compose exec`, which would run it beside the hub. It does not upgrade the copy: the hub does that when it starts, as after any upgrade, so a copy made before an upgrade can be restored for the version it was made with (see Rolling back).

The database and its companion files are moved into a folder of their own, `/data/before-restore-` followed by the time in UTC, such as `/data/before-restore-20261119T082210Z` (with `-2`, `-3` after it for a second restore in the same second), and the copy is put in their place. A restore that fails part of the way puts them back. A restore cut off outright, by a power cut or a killed container, leaves `/data/panoptes.db.restoring` behind, and the hub then refuses to start until `panoptes restore` is run again. Everything Panoptes recorded after the copy was made is gone. Once the hub is working, delete the `before-restore-` folder.

The restore ends every grant for programs that the copy holds, with its tokens and the open proposals its assistant made, since the copy may hold a grant you revoked after it was made. It also deletes the copy's authorisation codes, connector clients and clients that registered themselves, so that a client you removed after the copy was made does not come back. Registration, which lets clients register themselves, is off after a restore whatever the copy held; turn it on again in Settings, Access, if you need it. Make new tokens and connectors in Settings, Access, and sign each connector in again. A proposal you already accepted or dismissed stays, without the grant.

A database copied back by hand, rather than with `panoptes restore`, is caught when the hub starts: the hub keeps a mark in the database and the same mark in `/data/grants.epoch`, changes both whenever a grant is revoked, and ends every grant when the two differ, saying so in its log.

**On a file system that keeps no locks**, as some network mounts, the hub starts with a warning that the restore cannot tell whether it is running, and the restore refuses. Restore by hand there, with the hub stopped:

```sh
docker compose stop panoptes
docker compose run --rm --no-deps --user 10001:10001 --entrypoint sh panoptes
cd /data
mkdir before-restore
mv panoptes.db panoptes.db-wal panoptes.db-shm panoptes.db-journal before-restore/
cp backups/panoptes-nightly-2026-11-19-r0012.db panoptes.db
exit
docker compose up -d
```

`mv` may say that a companion file is missing, which is fine. The hub ends every grant when it starts, as for any database copied back by hand.

**Restoring the whole data volume**, from a backup of the volume or of the machine, brings back `grants.epoch` with the database, so the two agree and every grant the volume held when it was copied works again, including any you revoked since. After restoring a volume, choose **Revoke all** in Settings, Access, and make new tokens for the programs you still use.

## Upgrading

1. Pull the new image and start it:

   ```sh
   docker compose pull
   docker compose up -d
   ```

2. The hub copies the database to `/data/backups` before it upgrades it, and then starts as usual. If it cannot write the copy, it says so and does not start; free some space or fix the folder's permissions and run `docker compose up -d` again. If the copy failed because the database itself could not be read, check the database file and, if it is damaged, restore a copy as described under Restoring a copy.

A hub refuses a database made by a newer Panoptes than itself, naming the database's schema revision, its own version and the newest revision it knows, rather than guess at a schema it does not know.

## Rolling back

To go back to the version you ran before an upgrade:

1. Stop the hub with `docker compose stop panoptes`.
2. Restore the newest copy whose name starts with `panoptes-premigrate-` with `panoptes restore`, as in the steps above, using the newer image you are leaving. Its name shows the revisions it went from and to.
3. In `compose.yaml`, set `image` to the tag you ran before, and start it with `docker compose up -d`.

The older version cannot read the upgraded database, which is why the copy made before the upgrade is the way back. Whatever the newer version recorded after the upgrade is lost.

## Rebuilding from an exported file

The copies above hold everything, but they live on the same disk as the hub. If that disk is lost with its copies, a configuration file exported beforehand gets a new hub watching the same things again in a few minutes: a new hub, the file, and the secrets typed again. The file is for rebuilding your own hub, not for sharing a setup.

### What is in the file

Everything you set up and chose, by name:

- the pipeline, model and notification settings, every one of them, changed or not;
- the hosts: the local Docker host (whether it is watched, and its network), each Docker host read through an agent (its name, address, port and network) and each Home Assistant instance (its name, address and network), each with whether it was turned on, every host under a name of its own and every Home Assistant at an address of its own;
- the streams you pinned or wrote a rule for, or that have quiet hours, facts or a routine, by their host and their name;
- the channels, each with its name, kind, what it takes and whether it was turned on;
- the ignore rules;
- the facts on the Tuning page;
- which hosts depend on which, under `dependencies`, each as the `host` that depends and the host it depends `on`, by name, whether you set it or accepted it from a suggestion; a restore makes them all yours, and leaves out one that names the local Docker host a hub without one cannot have. A version before 0.3.0 refuses a file that holds them;
- whether you turned off the changes Panoptes makes without asking, written as `changes_alone: false` and left out while they are on, as on a new hub;
- whether a heartbeat address was set.

A pin or quiet hours that Panoptes set by itself and that are still on trial are not in the file: they are not yet your choice, and a restore would make them yours for good.

A stream pin set from a suggestion you accepted is not exported. Calibration may offer such a pin again once the rebuilt hub has gathered enough evidence.

Quiet hours are in the file, on their host or their stream, whether you set them or accepted them from a suggestion, and a restore makes them all yours.

Each entry gives its `days` (`mon` to `sun`), its `start` and its `minutes`. Write a start time you add by hand in quotes, as in `start: "22:00"`, as you would `digest_time`, since YAML reads a time such as `22:00` without them as a number, which is refused. Panoptes 0.1.0 refuses a file that holds quiet hours, so restore such a file into a hub of a later version.

Facts are in the file too, each with the host and stream it is about, if any, whether you wrote them or accepted them from a suggestion, and a restore makes them all yours. Panoptes 0.1.0 refuses a file that holds facts, as it does one that holds quiet hours, so restore such a file into a hub of a later version.

A routine you accepted is in the file on its stream, under `routines`: its `name`, `every_minutes` (60, 120, 180, 240, 360, 480, 720, 1440 or 10080 for a week), its `days`, the time it runs `at`, its `tolerance_minutes`, `usual_minutes` and `on_miss` (`digest` or `alert`). A routine kept by UTC's clock rather than your digest's time zone has `clock: utc`, and its `at` is UTC's; one Panoptes has not yet told apart has `clock: either` with `offset_minutes`, how far your zone was ahead of UTC when it was learned. A routine without `clock` keeps your digest's time zone. A routine of a period under a day runs every day, and a weekly one on one. Its runs are history and are not in the file, so a restored routine is judged from the restore on, and a restore makes it yours. Write `at` in quotes, as you would a start time. A version before routines refuses a file that holds one.

It is YAML, and starts with two comments saying which version wrote it and that it holds no secret. An example, shortened (a real file lists every setting, one to a line):

```yaml
# Panoptes configuration, exported 2026-11-30 from version 0.1.0.
# It holds no password, key, token or address of a channel: you type those again after restoring.
format: 1
settings:
  pipeline: {interval_seconds: 300, silence_after_hours: 3}
  model: {privacy: strict}
  notifications: {digest_time: '07:30'}
hosts:
- {kind: docker_agent, name: Kitchen Pi, enabled: true, network: Home, address: 192.0.2.10, port: 7267}
- {kind: home_assistant, name: House, enabled: true, network: Home, url: 'https://ha.example.test:8123'}
streams:
- {host: Kitchen Pi, key: grafana, pin: digest}
channels:
- {name: Phone, kind: pushover, alerts: true, digest: false, notices: true, enabled: true}
ignore_rules:
- {kind: stream, host: Kitchen Pi, stream: watchtower, note: Noisy by design}
- {kind: regex, host: null, stream: null, value: 'health ?check', note: null}
- {kind: title, host: Kitchen Pi, stream: backup, value: 'ERROR job <n> failed', note: null}
heartbeat: true
```

The text of a pattern rule and of a title rule is under `value`.

### What is not in the file, and why

- **No secret of any kind**: no provider key, Home Assistant token, agent token or certificate, channel address (which holds the channel's password or token) or heartbeat address, and no hash of any of them. The file can be kept anywhere, and a lost copy gives nobody a way into your hub or your channels.
- **No history**: no issues, verdicts, topics, stories, logs, runs, spending, digests, deliveries, periods a host was out of reach, the bursts a stream's lines came in, or a routine's runs. A rebuilt hub starts fresh and learns its hosts again.
- **Not the account**: no user name, password, authenticator, recovery codes or passkeys. The new hub's setup wizard makes the account first, as on any new hub.
- **No access for programs**: no tokens, grants, connector clients or registered clients, and registration is off on the new hub until you turn it on. Make tokens and connectors again in Settings, Access.

An ignore rule made with Ignore on an issue matches that issue's exact pattern, which cannot be carried to another hub, so the file holds it as a title rule: it ignores the lines of its stream whose title, the pattern as the Issues page shows it, is the rule's text. Two patterns can share a title, so a title rule can ignore a little more than the press it came from. A rule whose issue is gone is left out, and the export says how many were.

### Exporting

Export from the Rebuild page under Settings, which downloads `panoptes-config-<date>.yaml`, or from the command line, which prints the file and says on standard error what it holds:

```sh
docker compose exec -T panoptes panoptes export-config > panoptes-config.yaml
```

Export again after you change something you would want back, and keep the file away from the hub's disk.

### Restoring

A file is restored only into a new hub, one whose setup has not been finished and that holds nothing added by hand. A hub already in use refuses it, and a file is never merged into one. The whole file is checked first, by the same checks the settings pages make, and then written all at once or not at all: a refusal names each problem by its place in the file, such as `hosts[2].port`, and writes nothing.

**In the setup wizard**, which is the way to prefer: start a new hub, make the account and its second factor, then choose Restore from a file. The wizard shows what the file will set up, writes it when you confirm, and then lists what still needs a secret.

**From the command line**, `import-config` does the same while setup is not finished, and leaves the account and finishing to the wizard. Run it only on a hub that has started once, so that its local Docker host is there to restore onto, and that is then stopped, so that a running hub is not left unaware of what was written:

```sh
docker compose up -d
docker compose stop panoptes
docker compose run --rm --no-deps -v ./panoptes-config.yaml:/config.yaml:ro panoptes import-config /config.yaml
docker compose up -d
```

The file must be readable by the user Panoptes runs as (uid 10001). When the new hub watches no local Docker host, what the file says of the local host's streams, any quiet hours set on the local host itself and every fact on the host or its streams is left out. The summary counts each of those streams, each rule of theirs, each set of quiet hours and each fact on the host or its streams as one, and says how many were left out.

### After restoring

Everything that needs a secret comes back turned off, since it cannot work without one:

- **The model keys.** Triage and the digest run without the model until each key is typed again on the Model providers page.
- **The channels.** Type each channel's address again on the Notifications page.
- **Home Assistant.** Type its token again on the Hosts page.
- **The heartbeat.** Type the monitor's address again on the Heartbeat page.

Each one given its secret turns on again if it was on when the file was exported, and stays off if it was off. A channel or Home Assistant cannot be turned on by hand before its secret is typed.

**Each Docker host read through an agent** comes back waiting for pairing, with a new token, since the old token went with the old hub. On the Hosts page, choose Show the snippet again, replace the agent's service on its host with the new snippet and restart it, then choose Continue pairing and pair it by its fingerprint as when it was first added. Until the agent runs with the new token it refuses the new hub. A host that was off when the file was exported stays off after pairing.

The pins, rules, quiet hours, facts and routines of a host's streams are kept until the host first lists each stream, and apply from that stream's first read. Every restored host has a first read of its own once a pass reads it, and a first look after it; the local Docker host keeps the first read it had when the hub first started. A file written by a version that had a learning period may name `learning_days`, which is read and left out.
