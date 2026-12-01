# Secrets at rest

Panoptes keeps a few secrets in its database: the authenticator's secret behind the second factor, the keys of the model providers you set up, the addresses of the notification channels you add, the token of a Home Assistant source and the token of each Docker host read through an agent. A channel's address holds whatever lets Panoptes send to it, such as an SMTP password, a Pushover user key and token or the token in an Apprise URL, so the whole address is sealed, under the channel's own name, and only ever opened to send. The outside monitor's address, which usually holds the monitor's token, is sealed the same way as `heartbeat_url`. The settings show only that an address is set, and a refusal of an address never repeats it. Each is sealed with AES-256-GCM under one secret key before it is written, and bound to what it is, so that a sealed value moved from one place to another does not open there. Passwords, recovery codes and session tokens are not secrets of this kind. They are stored only as hashes and are never opened again.

## Where the key comes from

Panoptes takes the key from `PANOPTES_SECRET_KEY` when it is set, and otherwise makes one the first time it starts and keeps it in the data directory as `secret.key`, readable only by the user Panoptes runs as.

- **The generated key** protects against a copy of the database file on its own, such as one attached to a bug report or left in a backup of that one file. It does not protect against a copy of the whole data directory, because the key sits beside the database there.
- **A key in the environment** protects a backup of the whole volume too, as long as the key is kept somewhere else, such as a password manager or the secrets of whatever deploys Panoptes.

`PANOPTES_SECRET_KEY` must be at least 32 characters. To make one:

```sh
openssl rand -base64 32
```

Set it in the `environment` of the `panoptes` service in `compose.yaml`, or in an `.env` file beside it that is not committed anywhere. Panoptes never prints the key, logs it or repeats it in an error, and a key that is too short is refused with a sentence that names the variable without the value.

## Losing or changing the key

At every start Panoptes checks that the key opens what the database holds. If it does not, because `PANOPTES_SECRET_KEY` changed, was added or removed, or `secret.key` was deleted or replaced, the hub refuses to start and says so in one sentence. It never falls back to reading anything as plain text.

There are two ways back:

- Put the old key back, as `PANOPTES_SECRET_KEY` or by restoring `secret.key`, and start the hub again.
- Start again with the new key by running `reset-2fa` from a terminal on the host:

  ```sh
  docker compose exec -it panoptes panoptes reset-2fa
  ```

  It sets up a new authenticator and new recovery codes under the new key, and deletes every secret sealed under the old one, since none of them can be opened any more: the provider keys, the notification channels' addresses, the outside monitor's address, the Home Assistant token and the agents' tokens. The channels and Home Assistant sources themselves stay, each without its address or token until you enter it again: the keys and addresses in Settings, and the Home Assistant token on the Hosts page, once you are signed in. A Docker host read through an agent is out of reach, saying that its token could not be read, until you revoke it on the Hosts page and add it again, with its new snippet. `reset-2fa` also deletes every passkey, since the lost device may have held one. Nothing else is lost: issues, history, settings and the password stay as they were.

To move to a key of your own from a generated one, set `PANOPTES_SECRET_KEY`, run `reset-2fa` as above, and then delete `secret.key`, which is no longer read.
