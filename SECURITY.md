# Security policy

## Supported versions

Panoptes has not had a release yet. Once it has, security fixes go into the latest release only, and the fix is published as a new release. The `edge` image, built from `main`, is for testing and is not supported.

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue, pull request or discussion for a vulnerability.

Include as much of the following as you can:

- the version or image tag, and how you run it;
- what an attacker can do, and what they need first (network access, an account, control over a log line);
- steps to reproduce, or a proof of concept;
- any logs or output that show the problem, with tokens, passwords, hostnames and addresses removed.

You will get an acknowledgement within 7 days.

## Scope

The [design](docs/specs/2026-11-10-panoptes-design.md) (section 11) makes three promises that bear on security. A way to break any of them is a vulnerability:

- **Read-only towards everything it watches.** It only issues `GET` requests to Docker, makes only read-only calls to Home Assistant, and the Panoptes agent is a read-only relay.
- **Log text is untrusted input.** It is redacted before it is stored, sent only to a model that has no tools, and escaped wherever it or the model's output is displayed or sent. Text in a log may affect at most the severity of issues in its own stream, and cannot suppress the alerts that do not depend on the model.
- **Outbound calls go only to what you configure**: your sources, your model provider and your notification channels. There is no telemetry and no update check.

## The logs view

The logs view reads a stream's logs from Docker at the moment of asking and stores nothing it reads. Each event is redacted with the same rules as the pipeline before it leaves the hub, and the filter is matched against the redacted text, so that it cannot be used to find a secret the view does not show. Redaction sees a secret only inside the event that holds its key, so the view also reads up to 128 lines from the minute before the window, joins and redacts them with the window, and shows only the events that begin inside it. Where a read was cut to its newest lines, or the lines before the window were, the event at the cut may be missing its start, so it is left out, with any lines after it that could be the rest of a private key block, up to 128 lines, and the answer says that some were left out. Docker counts the parts of a long line in its tail, and so does the view when it decides whether a read was cut; a line too long for those parts to be counted makes the read count as cut. A read covers at most 7 days and returns at most 1 000 events, has 10 seconds to finish, and at most two run at once. A way to get a secret out through the view, or to make it store what it reads, is a vulnerability.

## The Docker socket

The example `compose.yaml` mounts the Docker socket. Access to the socket is access to the whole Docker API, whatever the mount's `:ro` flag says: it reveals every container's configuration, environment variables included, and allows starting, stopping and creating containers, which amounts to root on the host. Panoptes sends only `GET` requests, so a way to make it send anything else is a vulnerability. To limit what a compromised Panoptes could do, put a socket proxy that allows only `GET` requests in front of Docker and point `PANOPTES_DOCKER_HOST` at it instead of mounting the socket.

The container starts as root with only the `SETUID` and `SETGID` capabilities, joins the socket's group, switches to uid 10001 and refuses to run if it could become root again. A way for it to keep or regain root after that is a vulnerability too.

## Secrets at rest

The authenticator's secret, and the keys of the model providers once they can be set, are sealed with AES-256-GCM under a key from `PANOPTES_SECRET_KEY` or, without it, a key generated into the data directory. The generated key protects a copy of the database file on its own, not a copy of the whole data directory; a key kept outside the volume protects a backup of it too. If the key changes, the hub refuses to start rather than read anything as plain text, and `panoptes reset-2fa` starts again under the new key. [docs/secrets.md](docs/secrets.md) has the details. A way to read a sealed secret without the key, or to make the hub accept a key other than its own, is a vulnerability.

## Signing in

Every route under `/api/` needs a session except the health check, the sign-in state, sign-in itself and the two steps of the first-start setup. A path under `/api/` that matches no route is refused in the same way, so that a signed-out client cannot tell which routes exist. WebSocket connections under `/api/` are refused for now. A way to reach any other route without a session is a vulnerability.

- **First start.** Until an account exists, the hub writes a setup code to its own log each time it starts, a new one each time, and the account can be made only with it, so that only whoever can read the hub's log can claim it. A wrong setup code counts as a failed sign-in for the address. The account is written only once its authenticator code is confirmed: until then the step is held in memory under a cookie of its own, for 30 minutes at most, and is forgotten after five wrong codes, each also a failure for the address, or when the hub restarts. Once an account exists, both steps are refused.
- **Sign-in** takes the user name (compared without regard to case), the password and either the current code from an authenticator app or one of the ten recovery codes. Each code is accepted once: a code from the app cannot be used again, even within its 30 seconds, and a recovery code is spent when it is used. Every wrong answer is the same answer, whichever part was wrong, and a wrong user name costs as long as a wrong password.
- **Sessions** are random tokens in an `HttpOnly`, `SameSite=Strict` cookie, marked `Secure` when the hub is reached over HTTPS. The database keeps only a hash of each. A session ends after 72 hours without use, and 30 days after sign-in whatever its use. Signing out ends this session, signing out everywhere ends them all, and changing the password ends every session but the one that changed it.
- **Requests that change something** (any method but `GET`, `HEAD` and `OPTIONS`) are refused when the browser says they come from another site (`Sec-Fetch-Site: cross-site`), when their `Origin` is not the hub's own, or when they lack the `X-CSRF-Token` header that matches the page's session, or before sign-in a token the hub set in a cookie. A way for another site to make a signed-in browser change something is a vulnerability.
- **Lockout.** After five failed sign-ins from one client address (an IPv6 client counts by its /64 network, since it can use any address in it, and an IPv4-mapped IPv6 address counts as its IPv4 address), each further failure locks that address out for a minute, doubling with each failure up to an hour; the count is forgotten a day after the last failure, and a successful sign-in clears it. While locked, even the right details are refused, and the attempt costs the hub no password hash. A wrong current password when changing the password or making new recovery codes counts as a failure too. Attempts from one address, in that sense, are checked one at a time, from the lock to the failure they record, so that a burst of them cannot all slip in before the first failure counts. Across all addresses, more than 30 failures within a minute refuse every sign-in for the rest of that minute (an attempt still being checked counts towards the 30, so that attempts side by side cannot pass it together), except from an address that has signed in successfully within the last 30 days: the hub remembers the last 100 such addresses (an IPv6 one as its /64 network) in memory, until it restarts, so that an attacker with many addresses cannot keep the owner out by failing on purpose. Those addresses are still under their own lockout.
- **Request size.** A request to `/api/` that declares a body over 64 KiB is refused with 413 before its session or its token is looked at. A body sent in chunks, without a length, is counted as it arrives and refused with 413 once it passes 64 KiB. The settings route refuses more than 16 KiB. No password is hashed and no failure is counted for a request refused this way.
- **Behind a reverse proxy**, set `PANOPTES_TRUSTED_PROXIES` to the proxy's address or network (comma-separated, for example `172.18.0.2` or `172.18.0.0/16`). The hub then takes the client's address from `X-Forwarded-For` and the scheme from `X-Forwarded-Proto`, but only on connections from those addresses; unset, it trusts no one and both headers are ignored. Behind a proxy that serves HTTPS this is required, not optional: without it the hub sees plain HTTP, so it refuses every change the page asks for (the page's origin is `https://`, the hub's own `http://`), does not mark its cookies `Secure`, and counts every failure against the proxy's address, so that one person's failures lock everyone out. The proxy must also pass on the original `Host` header, since the page's origin is compared with it, and send `X-Forwarded-Proto` and `X-Forwarded-For`: Caddy does all three by default, and nginx sends none of them unless told to, with `proxy_set_header Host $host;`, `proxy_set_header X-Forwarded-Proto $scheme;` and `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. When a request is refused for either reason, the hub's log says which, once. Trust only the proxy itself: any address in the list can claim to be any client, and a list that covers every address (`0.0.0.0/0`, `::/0`) is refused. Name the proxy's own address rather than a whole network where you can, and when the proxy reaches the hub over the Compose network, remove the hub's `ports`: a client that reaches the hub directly from a trusted address can name its own address in `X-Forwarded-For` and step round the lockout for each address.

- **Recovery** is from inside the container: `panoptes reset-password` and `panoptes reset-2fa` ask for no proof of identity, because whoever can run a command there already holds the database. Each ends every session and clears every lockout. `reset-2fa` refuses to run without a terminal and stores the new authenticator only once a code from it is right, so that a mistyped scan cannot lock the owner out; it prints the new secret and recovery codes on that terminal and nowhere else. Neither command prints or logs a password. Access to the container, and so to Docker on the host, is access to the account.

Passwords are hashed with Argon2id, at most two at a time so that a burst of sign-ins cannot exhaust a small host's memory. No password, code, session or token is written to the log or repeated in an error.
