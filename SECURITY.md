# Security policy

## Supported versions

Panoptes has not had a release yet. Once it has, security fixes go into the latest release only, and the fix is published as a new release. The `edge` image, built from `main`, is for testing and is not supported.

## Verifying an image

Each released image is signed with [cosign](https://docs.sigstore.dev/cosign/) by the release workflow of this repository, with no key of its own: the signature is tied to the workflow's identity and recorded in Sigstore's public transparency log. Check it before you run a version:

```sh
cosign verify ghcr.io/grovolis/panoptes:0.1.0 \
  --certificate-identity-regexp '^https://github\.com/grovolis/panoptes/\.github/workflows/release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Each also carries the build's provenance and an SPDX SBOM, both attested with GitHub's artifact attestations, which the GitHub CLI checks:

```sh
gh attestation verify oci://ghcr.io/grovolis/panoptes:0.1.0 --repo grovolis/panoptes
gh attestation verify oci://ghcr.io/grovolis/panoptes:0.1.0 --repo grovolis/panoptes \
  --predicate-type https://spdx.dev/Document/v2.3
```

The `edge` image is not signed.

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue, pull request or discussion for a vulnerability.

Include as much of the following as you can:

- the version or image tag, and how you run it;
- what an attacker can do, and what they need first (network access, an account, control over a log line);
- steps to reproduce, or a proof of concept;
- any logs or output that show the problem, with tokens, passwords, hostnames and addresses removed.

You will get an acknowledgement within 7 days.

## Threat model

[docs/threat-model.md](docs/threat-model.md) says what Panoptes protects and from whom, the boundaries it defends and the control at each, with the module that implements it, the known gaps, and what is out of scope.

## Scope

The [design](docs/specs/2026-11-10-panoptes-design.md) (section 11) makes three promises that bear on security. A way to break any of them is a vulnerability:

- **Read-only towards everything it watches.** It only issues `GET` requests to Docker, makes only read-only calls to Home Assistant, and the Panoptes agent is a read-only relay.
- **Log text is untrusted input.** It is redacted before it is stored, sent only to a model that has no tools, and escaped wherever it or the model's output is displayed or sent. Text in a log may affect at most the severity of issues in its own stream, and cannot suppress the alerts that do not depend on the model.
- **Outbound calls go only to what you configure**: your sources, your model provider, your notification channels and the outside monitor, if you set one. There is no telemetry and no update check.

## The logs view

The logs view reads a stream's logs from its source at the moment of asking (for Home Assistant, its latest 500 entries) and stores nothing it reads. Each event is redacted with the same rules as the pipeline before it leaves the hub, and the filter is matched against the redacted text, so that it cannot be used to find a secret the view does not show. Redaction sees a secret only inside the event that holds its key, so the view also reads up to 128 lines from the minute before the window, joins and redacts them with the window, and shows only the events that begin inside it. Where a read was cut to its newest lines, or the lines before the window were, the event at the cut may be missing its start, so it is left out, with any lines after it that could be the rest of a private key block, up to 128 lines, and the answer says that some were left out. Docker counts the parts of a long line in its tail, and so does the view when it decides whether a read was cut; a line too long for those parts to be counted makes the read count as cut. A read covers at most 7 days and returns at most 1 000 events, has 10 seconds to finish, and at most two run at once. A way to get a secret out through the view, or to make it store what it reads, is a vulnerability.

## The Docker socket

The example `compose.yaml` mounts the Docker socket. Access to the socket is access to the whole Docker API, whatever the mount's `:ro` flag says: it reveals every container's configuration, environment variables included, and allows starting, stopping and creating containers, which amounts to root on the host. Panoptes sends only `GET` requests, so a way to make it send anything else is a vulnerability. To limit what a compromised Panoptes could do, put a socket proxy that allows only `GET` requests in front of Docker and point `PANOPTES_DOCKER_HOST` at it instead of mounting the socket.

The container starts as root with only the `SETUID` and `SETGID` capabilities, joins the socket's group, switches to uid 10001 and refuses to run if it could become root again. A way for it to keep or regain root after that is a vulnerability too.

## Secrets at rest

The authenticator's secret, the keys of the model providers, the notification channels' addresses, the Home Assistant token, the agents' tokens and the heartbeat's address are sealed with AES-256-GCM under a key from `PANOPTES_SECRET_KEY` or, without it, a key generated into the data directory. The generated key protects a copy of the database file on its own, not a copy of the whole data directory; a key kept outside the volume protects a backup of it too. If the key changes, the hub refuses to start rather than read anything as plain text, and `panoptes reset-2fa` starts again under the new key. [docs/secrets.md](docs/secrets.md) has the details. A way to read a sealed secret without the key, or to make the hub accept a key other than its own, is a vulnerability.

## Signing in

Every route under `/api/` needs a session except the health check, the sign-in state, sign-in itself, the options route that gives a sign-in with a passkey its challenge, passkey sign-in and the two steps of the first-start setup. A path under `/api/` that matches no route is refused in the same way, so that a signed-out client cannot tell which routes exist. WebSocket connections under `/api/` are refused for now. A way to reach any other route without a session is a vulnerability.

- **First start.** Until an account exists, the hub writes a setup code to its own log each time it starts, a new one each time, and the account can be made only with it, so that only whoever can read the hub's log can claim it. A wrong setup code counts as a failed sign-in for the address. The account is written only once its authenticator code is confirmed: until then the step is held in memory under a cookie of its own, for 30 minutes at most, and is forgotten after five wrong codes, each also a failure for the address, or when the hub restarts. Once an account exists, both steps are refused.
- **Sign-in** takes the user name (compared without regard to case), the password and either the current code from an authenticator app, one of the ten recovery codes or a passkey in place of the code, or a passkey alone, which signs in without the user name and password when the authenticator has verified the user. A passkey goes through the lockout and the limit on all addresses below as a password does: it takes its place under them before it is verified and a failure counts against the address. Each code is accepted once: a code from the app cannot be used again, even within its 30 seconds, and a recovery code is spent when it is used. Every wrong answer is the same answer, whichever part was wrong, and a wrong user name costs as long as a wrong password.
- **Passkeys** belong to the hostname they were made at, which is the hostname of the request's `Host` header, and work only there; none is made or offered for an IP address, for plain HTTP other than at `localhost` or for a name ending in a dot. A challenge is random, held in memory for five minutes, good for one answer and bound to what it was asked for and to the address or session that asked, so that one cannot be replayed, kept or used by another; at most 100 are held for each purpose, and a restart drops them. An answer to a challenge that is missing, expired or pushed out by others' requests is refused without counting as a failure, before the password is checked, so that anyone asking for challenges cannot lock the owner out; an answer to a live challenge that does not verify counts. The authenticator must have verified the user, an answer without that is refused, and a counter that goes backwards is refused and logged by the passkey's id. A wrong password with a right passkey and a right password with a wrong passkey are refused alike. Adding one asks for the password. Removing one asks for the password and a code, a recovery code or another passkey, never the passkey being removed, and a wrong answer counts as a failure for the address. `panoptes reset-2fa` deletes every passkey, and `panoptes reset-password` keeps them. [docs/sign-in.md](docs/sign-in.md) is the owner's page. A way to sign in with a passkey that was not made here, without verifying the user, or with an answer used before, or to add or remove one without the password and a second factor, is a vulnerability.
- **Sign-in through a proxy** is off unless `PANOPTES_PROXY_USER_HEADER`, `PANOPTES_PROXY_SECRET` (32 printable ASCII characters or more) and `PANOPTES_TRUSTED_PROXIES` are all set; the secret and the trusted proxies without the user header leave it off and gate the forwarded headers alone. A request is the proxy's only when it comes from a trusted address and carries the secret exactly once, compared in constant time, since a trusted address alone is also any other container on the network or the host behind its gateway; the user header on any other request is ignored. A single user header equal to the account's user name, in its case, opens a session, on the page's read of the sign-in state alone, that the hub checks again on every `/api/` request and ends the moment the proxy stops vouching for it, and no failure of these checks counts towards the lockout. The secret is never logged, stored or repeated. On such a session changing the password, making new recovery codes and adding or removing a passkey take a code or a passkey, never the password alone. A way to sign in by a header without the secret, from an address that is not trusted, or to keep a proxy session once the proxy has stopped vouching for it, or to change the account from one without a code or passkey, is a vulnerability. [docs/sign-in.md](docs/sign-in.md) is the owner's page.
- **Sessions** are random tokens in an `HttpOnly`, `SameSite=Strict` cookie, marked `Secure` when the hub is reached over HTTPS. The database keeps only a hash of each. A session ends after 72 hours without use, and 30 days after sign-in whatever its use. Signing out ends this session, signing out everywhere ends them all, and changing the password ends every session but the one that changed it.
- **Requests that change something** (any method but `GET`, `HEAD` and `OPTIONS`) are refused when the browser says they come from another site (`Sec-Fetch-Site: cross-site`), when their `Origin` is not the hub's own, or when they lack the `X-CSRF-Token` header that matches the page's session, or before sign-in a token the hub set in a cookie. A way for another site to make a signed-in browser change something is a vulnerability.
- **Lockout.** After five failed sign-ins from one client address (an IPv6 client counts by its /64 network, since it can use any address in it, and an IPv4-mapped IPv6 address counts as its IPv4 address), each further failure locks that address out for a minute, doubling with each failure up to an hour; the count is forgotten a day after the last failure, and a successful sign-in clears it. While locked, even the right details are refused, and the attempt costs the hub no password hash. A wrong current password when changing the password, making new recovery codes or adding a passkey counts as a failure too. Attempts from one address, in that sense, are checked one at a time, from the lock to the failure they record, so that a burst of them cannot all slip in before the first failure counts. Across all addresses, more than 30 failures within a minute refuse every sign-in for the rest of that minute (an attempt still being checked counts towards the 30, so that attempts side by side cannot pass it together), except from an address that has signed in successfully within the last 30 days: the hub remembers the last 100 such addresses (an IPv6 one as its /64 network) in memory, until it restarts, so that an attacker with many addresses cannot keep the owner out by failing on purpose. Those addresses are still under their own lockout.
- **Request size.** A request to `/api/` that declares a body over 64 KiB is refused with 413 before its session or its token is looked at. A body sent in chunks, without a length, is counted as it arrives and refused with 413 once it passes 64 KiB. The two restore routes, which take a configuration file, allow 1 MiB with room around it in place of 64 KiB. The settings route refuses more than 16 KiB. No password is hashed and no failure is counted for a request refused this way.
- **Behind a reverse proxy**, set `PANOPTES_TRUSTED_PROXIES` to the proxy's address or network (comma-separated, for example `172.18.0.2` or `172.18.0.0/16`). The hub itself, not Uvicorn, then takes the client's address from `X-Forwarded-For` and the scheme from `X-Forwarded-Proto`, but only on connections from those addresses; unset, it trusts no one and both headers are ignored. Behind a proxy that serves HTTPS this is required, not optional: without it the hub sees plain HTTP, so it refuses every change the page asks for (the page's origin is `https://`, the hub's own `http://`), does not mark its cookies `Secure`, and counts every failure against the proxy's address, so that one person's failures lock everyone out. The proxy must also pass on the original `Host` header, since the page's origin is compared with it, and send `X-Forwarded-Proto` and `X-Forwarded-For`: Caddy does all three by default, and nginx sends none of them unless told to, with `proxy_set_header Host $host;`, `proxy_set_header X-Forwarded-Proto $scheme;` and `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. When a request is refused for either reason, the hub's log says which, once. Trust only the proxy itself: any address in the list can claim to be any client, and a list that covers every address, whether as one network (`0.0.0.0/0`, `::/0`) or as several that add up to it (`0.0.0.0/1` with `128.0.0.0/1`), is refused. Name the proxy's own address rather than a whole network where you can, and when the proxy reaches the hub over the Compose network, remove the hub's `ports`: a client that reaches the hub directly from a trusted address can name its own address in `X-Forwarded-For` and step round the lockout for each address. Setting `PANOPTES_PROXY_SECRET` closes that, since the headers are then believed only from a trusted address that also sends the secret.

- **Host names and framing.** With `PANOPTES_ALLOWED_HOSTS` set, a request for any other host name than those listed and the loopback names is refused with 421 before it is read, against DNS rebinding; unset, any name is answered. Every answer carries `Content-Security-Policy: frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`, so that no other page, a sibling subdomain's included, can frame the hub and have a signed-in owner press its buttons. A way to frame the hub or reach it under an unlisted name is a vulnerability.

- **Recovery** is from inside the container: `panoptes reset-password` and `panoptes reset-2fa` ask for no proof of identity, because whoever can run a command there already holds the database. Each ends every session and clears every lockout. `reset-2fa` refuses to run without a terminal and stores the new authenticator only once a code from it is right, so that a mistyped scan cannot lock the owner out; it prints the new secret and recovery codes on that terminal and nowhere else. Neither command prints or logs a password. Access to the container, and so to Docker on the host, is access to the account.

Passwords are hashed with Argon2id, at most two at a time so that a burst of sign-ins cannot exhaust a small host's memory. No password, code, session or token is written to the log or repeated in an error.
