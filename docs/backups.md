# Backups and upgrades

Panoptes keeps everything it knows in one SQLite database, `panoptes.db` in its data volume (`/data` in the container). It copies that database by itself, so that an upgrade that goes wrong or a damaged file costs at most a day.

## What is copied, and when

- **Every night**, at 03:30 in the digest's time zone, or, when the hub was not running then, as soon as it runs later that day. A night missed while the hub was down is not made up, and a night whose copy fails is tried again only the next night, with a notice saying so.
- **Before every upgrade** of the database. When a new version of Panoptes starts on a database made by an older one, it copies the database before it changes anything. If the copy cannot be written, because the disk is full or `/data/backups` cannot be written to, the hub does not upgrade and does not start, and says why; the database is left exactly as it was. A copy needs free space of about the database's size.

The copies go to `/data/backups`, a folder only the user Panoptes runs as can open, each file readable by that user alone. Each copy is checked once it is written, and a copy that fails the check or is cut short is never kept under its name. They are named by kind, by when they were made and by the schema revision they hold:

- `panoptes-nightly-2026-11-19-r0012.db`, for the night of 19 November, in the digest's time zone.
- `panoptes-premigrate-20261119T082210Z-r0011-to-r0012.db`, made at 08:22:10 UTC before upgrading from revision 0011 to 0012. The copy is at revision 0011.

Panoptes keeps the seven newest nightly copies and the three newest made before an upgrade, and removes the older ones. The older copies made before an upgrade are removed only once the upgrade has succeeded. An upgrade that fails part of the way changes nothing in the database, so a hub that fails to start and starts again keeps the copy made at the first attempt and makes no more.

A copy made before an upgrade of a database older than revision 0007 still holds the authenticator's secret unsealed, as that database did, until later upgrades prune the copy. In the same way, what the nightly housekeeping prunes or forgets (old runs, resolved issues' samples, unused Strict placeholders) stays in the copies made before it ran: for up to seven days in a nightly copy, and until three later upgrades in a copy made before one.

`panoptes doctor` lists how many copies of each kind there are and how old the newest nightly copy is, and warns when it is more than 36 hours old or there is none, or when the data volume has too little free space for the next copy.

A copy is a whole database, with every issue, setting and sealed secret, compacted, so it is often smaller than `panoptes.db` itself.

## The secret key is not copied

The secrets in the database, such as the authenticator's secret, the provider keys and the channels' addresses, are sealed with the secret key, and a copy holds them sealed. The key itself, `secret.key` in the data volume or `PANOPTES_SECRET_KEY`, is never put in `/data/backups`. A copy opens only with the key it was made under, so keep the key apart from the copies, as [docs/secrets.md](secrets.md) explains. A copy restored without its key starts only after `reset-2fa`, which deletes the secrets that no longer open.

## Copying the backups somewhere else

The copies are in the same volume as the database, so they help against a bad upgrade or a damaged file, not against losing the disk. To keep copies elsewhere too, copy the files in `/data/backups` off the machine with whatever backs up the rest of it. Each file is complete on its own and is never changed once written, so copying them while the hub runs is safe.

## Restoring a copy

1. Stop the hub:

   ```sh
   docker compose stop panoptes
   ```

2. Open a shell on the data volume as the user Panoptes runs as:

   ```sh
   docker compose run --rm --no-deps --user 10001:10001 --entrypoint sh panoptes
   ```

3. Move the database and its companion files aside (`mv` may say that a companion is missing, which is fine), and copy the backup you want into its place:

   ```sh
   cd /data
   ls backups
   mkdir -p before-restore
   mv panoptes.db panoptes.db-wal panoptes.db-shm panoptes.db-journal before-restore/
   cp backups/panoptes-nightly-2026-11-19-r0012.db panoptes.db
   exit
   ```

4. Start the hub with the same secret key as when the copy was made:

   ```sh
   docker compose up -d
   ```

Everything Panoptes recorded after the copy was made is gone. Once the hub is working, delete `/data/before-restore`.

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
2. Restore the newest copy whose name starts with `panoptes-premigrate-`, as in the steps above. Its name shows the revisions it went from and to.
3. In `compose.yaml`, set `image` to the tag you ran before, and start it with `docker compose up -d`.

The older version cannot read the upgraded database, which is why the copy made before the upgrade is the way back. Whatever the newer version recorded after the upgrade is lost.
