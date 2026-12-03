# Threat model

This page is for an owner deciding whether to trust Panoptes with their hosts, and for anyone reviewing its security. It says what Panoptes protects, from whom, where the boundaries are, which control defends each one and where in the source that control lives, and what Panoptes does not try to defend against. Where a control is partial, or a gap is known, it says so. [SECURITY.md](../SECURITY.md) is how to report a vulnerability, and the pages it links to describe each control at more length for the owner.

## In short

- **Panoptes holds the keys to what it watches.** The hub can read the Docker socket, which is root on the host, and holds a Home Assistant administrator's token, the agents' tokens, the model providers' keys and the channels' addresses. Most of what follows is about keeping those from anyone who is not the owner.
- **It only reads.** Docker is sent `GET` requests alone, Home Assistant only reads, and an agent relays four Docker reads and nothing else. A compromised hub could still use the socket it holds; a socket proxy that allows only `GET` limits that.
- **Log text and model answers are hostile input.** Any container can write anything to its log. Panoptes redacts what it reads before it stores or sends it, gives the model no tools, treats the model's answer as hostile, and escapes both wherever they are shown or sent. A log line can at most change how loudly the problems of its own stream are reported, and cannot silence the alerts that do not depend on the model: a topic it steers can merge another stream's alert into a message that names both, never keep one from being sent.
- **Signing in is guarded as for a service on the internet**: a password and a second factor (an authenticator code, a recovery code or a passkey), a lockout per address, sessions in strict cookies, and a CSRF check on every change. Sign-in through an authenticating proxy is off unless it is set up in full, with a shared secret.
- **Secrets at rest are sealed** under a key that, kept outside the data directory, protects a copy of it too. Passwords, recovery codes and session tokens are stored only as hashes.
- **Redaction is not perfect.** It knows the shapes of secrets and the keys that announce them, within one log event. A secret it does not recognise is stored and sent as it was logged. The known gaps are listed below.
- **Out of scope**: root on the host, a compromised Docker daemon, a malicious image you run yourself, physical access, and what a model provider does with what it is sent.

## What is worth protecting

| Asset | Where it lives | Why it matters |
|---|---|---|
| The account: password, authenticator secret, recovery codes, passkeys | The database: the password and recovery codes as hashes, the authenticator secret sealed, each passkey's public key | Whoever holds the account sees every log Panoptes has kept and changes what it watches and whom it tells |
| Sessions | A random token in the browser's cookie; its hash in the database | A session is the account until it ends |
| The secret key | `PANOPTES_SECRET_KEY`, or `secret.key` in the data directory | It opens every sealed secret below |
| Sealed secrets | The database's `secrets` table, each sealed with AES-256-GCM and bound to its name | Model keys spend money; channel addresses hold SMTP passwords and service tokens; the Home Assistant token is an administrator's; the agent tokens open the agents; the heartbeat address holds the monitor's token |
| The Docker socket | Mounted into the hub, and into each agent | Access to it is root on that host |
| The logs themselves, and what is derived from them | The database: redacted samples, titles, the model's verdicts and topics; the Strict placeholder mapping holds real addresses and hostnames | Logs describe your network and can hold personal data |
| The configuration file | Wherever the owner keeps an export | It names the hosts, their addresses, the rules and the notes about the setup, though no secret |

## Who might attack it

- **Someone on the local network** who can reach the hub's port, an agent's port or Home Assistant.
- **Someone on the internet**, when the hub is exposed, usually through a reverse proxy.
- **A compromised container** on a watched host, which writes whatever it likes to its own log, and so into Panoptes's pipeline, its model requests, its pages and its notifications.
- **A hostile model answer**: a provider that is compromised, or a model steered by text in a log, answering with anything at all.
- **A compromised reverse proxy**, or another container on the proxy's network.
- **Someone with a stolen session**, or with a copy of the data directory or of a backup.
- **Someone who hands the owner a configuration file** to restore.

## The boundaries

```text
 browser ──── reverse proxy (optional) ──── hub ──── Docker socket (local host)
                                             │
                                             ├──── agent (TLS, pinned) ──── Docker socket (remote host)
                                             ├──── Home Assistant (REST and WebSocket, read-only)
                                             ├──── model provider (HTTPS, or local)
                                             └──── notification services, outside monitor
```

Each section says what crosses the boundary, what can go wrong and which controls stand there. Module paths are under `src/panoptes/` unless they say otherwise.

### The browser and the hub

What crosses: the owner's credentials, session cookies, every page's data, and every change.

- **Every route needs a session but a short list.** `api/guard.py`'s `Guard` checks every request under `/api/`. Only the routes in its `PUBLIC` set (the health check, the sign-in state, sign-in, the passkey options and passkey sign-in, and the two account steps of the first-start wizard) are answered without one, and a path that matches no route is refused as a protected one is, so that a new route is protected by being registered. `tests/integration/test_guard.py` walks every registered route to hold this. The restore routes of the wizard come after the account and its second factor, so they need a session too.
- **WebSockets under `/api/` are refused.** The guard checks no WebSocket session or origin yet, so it closes every WebSocket handshake under `/api/` before accepting it. The logs view's live tail polls over HTTP instead.
- **Changes are checked for their origin.** Any method but `GET`, `HEAD` and `OPTIONS` is refused when `Sec-Fetch-Site` says `cross-site`, when `Origin` is not the hub's own (`_foreign_origin`), or without an `X-CSRF-Token` header matching the session's token, or before sign-in a token the hub set in a cookie (`_token_matches`).
- **Sessions** are random tokens (`auth/sessions.py`'s `new_token`) in an `HttpOnly`, `SameSite=Strict` cookie, `Secure` over HTTPS (`guard.py`'s `set_cookie`). The database keeps only `token_hash` of each. A session ends after 72 hours idle or 30 days after sign-in.
- **Sign-in** (`api/auth.py`'s `attempt_sign_in`) takes the password and a second factor, or a passkey alone. Passwords are hashed with Argon2id two at a time (`auth/passwords.py`); a code from the app is accepted once (`auth/totp.py`); a recovery code is spent when used (`auth/codes.py`, claimed by one conditional update in `store/auth.py`). Every wrong answer is the same answer.
- **Lockout** (`auth/throttle.py`): after five failures from one address (an IPv6 one counted by its /64, `lockout_key`) each further failure locks it out for a minute, doubling to an hour; more than 30 failures a minute across all addresses refuse every sign-in but from an address that signed in lately. Attempts from one address are checked one at a time (`api/auth.py`'s `serialised`). The limit across addresses covers sign-in; a confirmation of the owner has a limit of its own (below), and the setup code only the lockout for its address.
- **Passkey challenges** for sign-in can be asked for by anyone, so each address keeps at most five, losing its own oldest first (`MAX_PER_BINDING`), and a flood from one address cannot push out the owner's while they are at the authenticator.
- **Passkeys** (`auth/passkeys.py`) belong to the request's hostname (`party_of`, none for an IP address or plain HTTP other than at `localhost`), require user verification, and answer a challenge that is random, good for five minutes and one answer, and bound to its purpose and to the address or session that asked (`Challenges`). `verify_assertion` refuses a credential or relying party that is not the stored passkey's and a counter that goes backwards, and `PasskeyRefused` carries no message, so nothing of the answer travels in an error.
- **Changing the account needs more than a session.** Changing the password, new recovery codes and adding a passkey ask for the password; removing a passkey, and moving a paired agent host to another address, ask for the password and a code or another passkey, never the passkey being removed (`api/auth.py`'s `confirm_owner`, `api/passkeys.py`, `api/hosts.py`). A wrong answer counts towards the lockout for its address; confirmations on one session are checked one at a time and five wrong ones end the session (`auth/throttle.py`'s `SessionFailures`), and each takes a place under a limit across addresses of its own (`confirm_limit`), so that a session whose requests name many addresses still gets few guesses and sign-in failures from strangers cannot use up the owner's.
- **Request size.** The guard refuses a body over 64 KiB: a declared length before the session is read, a body without one as it is counted arriving; the two restore routes take a configuration file of up to 1 MiB with room around it (`RESTORE_BODY_BYTES`).
- **Answers are not cached.** Every answer under `/api/` carries `Cache-Control: no-store`.
- **Framing and host names.** Every answer carries `Content-Security-Policy: frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin` (`api/headers.py`'s `SecurityHeaders`), since `SameSite` counts a sibling subdomain as the same site and would let a page there frame the signed-in hub. With `PANOPTES_ALLOWED_HOSTS` set, `HostCheck` refuses any other `Host` than those listed and the loopback names with 421 before anything reads the request, so that a page whose own name was made to resolve to the hub (DNS rebinding) cannot reach even the public routes; unset, any name is answered.
- **The web app renders text, never HTML.** Every string from the API, log text and the model's words among them, is rendered by Preact as text; nothing in `web/src` uses `dangerouslySetInnerHTML` or `innerHTML`. Secrets typed into the pages (the sign-in password, keys, channel addresses, the heartbeat address, tokens) live in uncontrolled password fields emptied as they are sent, never in a component's state.

A stolen session can read every page and change any setting until it ends, and on a session opened by password or passkey it can download the configuration file without a further factor, since that file holds nothing a session cannot already read. It cannot change the password, the second factor or the passkeys without the password, move a paired agent host to an address of its own without the password and a second factor, or send a stored model key to a server of its own (below). It can make the hub open a connection to an address it names, a TLS handshake for an agent's fingerprint or Home Assistant's connection test, and learn from the fixed sentence whether something answered there: a probe of the hub's network, accepted (see the known gaps). Recovery is from inside the container (`recovery.py`, `panoptes reset-password` and `reset-2fa`), which ends every session.

The `Content-Security-Policy` sets only `frame-ancestors`; the defence against injected script is the rendering of every string as text.

### A reverse proxy

What crosses: the client's address and scheme in `X-Forwarded-For` and `X-Forwarded-Proto`, and, with sign-in through a proxy, a user name in a header.

- **Forwarded headers are believed only from a trusted address.** `api/forwarded.py`'s `Forwarded`, the outermost middleware, reads them only on a connection from `PANOPTES_TRUSTED_PROXIES`, taking the rightmost entry that is not itself trusted, and ignores them from anyone else. Uvicorn's own `proxy_headers` is off (`commands.py`'s `server_options`). `config.py` refuses a list whose networks together cover every IPv4 or every IPv6 address.
- **A secret narrows trust to the proxy itself.** With `PANOPTES_PROXY_SECRET` set, the headers are believed only from a trusted address that also sends exactly one matching `X-Panoptes-Proxy-Secret`, compared with `hmac.compare_digest`, so that another container on the proxy's network cannot name a client. The header is stripped from every request whatever its value, so that nothing after the middleware can read or log it.
- **Sign-in by header is off unless set up in full** (`auth/proxy.py`'s `proxy_settings`: the user header, the secret and the trusted proxies, all valid). The guard's `_vouch` then opens a session only for a request `Forwarded` marked as the proxy's, carrying exactly one user header equal to the account's user name in its case, and only on the read of the sign-in state, so that a cross-site POST through the proxy writes nothing. A proxy session ends on the first request the proxy does not vouch for. No failure of these checks counts towards the lockout, so that nobody on the proxy's network can lock the owner out.
- **A proxy session is weaker by design.** It cannot sign out (the proxy would sign it in again), and changing the password, new recovery codes, adding or removing a passkey and exporting the configuration file each ask it for a code or a passkey (`confirm_owner`).

A compromised proxy that holds the secret is the owner as far as Panoptes can tell: it can read every page and change settings. It cannot change the account's credentials or export the file without a code or a passkey, and since it names the client's address it is the per-session limit and the confirmations' own limit across addresses, never sparing a proxy session, that bound its guesses at a code: five a session, and thirty failures a minute in all. Without the secret, a trusted address alone can name any client address in `X-Forwarded-For` and so step round the lockout for each address; [docs/sign-in.md](sign-in.md) says to set the secret and remove the hub's published port when a proxy is in front.

### The hub's own data

What crosses: whatever can read the data directory or a backup.

- **Sealed secrets.** `crypto.py`'s `SecretBox` seals each secret with AES-256-GCM, its purpose as associated data, so that a value moved to another name does not open. `check_key` makes the hub refuse to start under a key that is not the database's, rather than read anything as plain text.
- **Where the key is decides what a copy reveals.** A generated `secret.key` sits beside the database, so a copy of the whole data directory opens every secret; a key in `PANOPTES_SECRET_KEY`, kept elsewhere, protects such a copy too ([docs/secrets.md](secrets.md)).
- **Backups** (`backup.py`'s `write_backup`) are written to `backups/` beside the database, the directory mode 0700 and each copy 0600, and do not copy the key ([docs/backups.md](backups.md)).
- **Logs are stored redacted**, but the redacted logs, the issues and the Strict placeholder table, which maps placeholders back to real addresses and hostnames, are in the database unsealed. A copy of the database is as private as a copy of your logs.
- **Privileges.** The container starts as root with only `SETUID` and `SETGID`, joins the socket's group, switches to uid 10001 and refuses to go on if it could become root again (`privileges.py`'s `drop_privileges`). The image's root filesystem is read-only, with one writable volume.

### The hub and the agent

What crosses: the host's token, the four Docker reads and their answers, the hello and the revocation.

- **The hub talks only to the agent it was shown.** Pairing reads the agent's self-signed certificate over an unverified handshake that sends nothing after it (`sources/agent_client.py`'s `read_certificate`) and shows its fingerprint; the owner compares it with the agent's log (`agent/keys.py`'s `fingerprint`). From then on the hub trusts exactly that certificate (`pinned_context`), and sends the token only over a handshake that matched it. A changed certificate makes the host unreachable until the owner checks the fingerprint again. Pinning sends the token to the address the fingerprint was read at, so a re-pin of a paired host at another address needs the password and a second factor (on a proxy session a code or a passkey), and a stolen session cannot point the host at a machine of its own and receive the token (`api/hosts.py`'s `CONFIRM_TO_MOVE`).
- **The agent relays four reads and nothing else** (`agent/relay.py`'s `create_relay`). It checks the token in constant time before it reads the path, parses the path as it arrived and the query strictly, refuses an unknown path (404), another method (405), and an unknown or repeated parameter or a malformed container id (400), and rebuilds the request to Docker from what it checked, with none of the caller's headers. It never follows a log.
- **Guessing the token is bounded** by its length: 43 random characters. Ten wrong tokens from one connection address in ten minutes lock that address out for ten minutes, which spares the agent's log and nothing more; the right token passes even from a locked address, and an address that presented it within the hour is never locked (`VOUCHED_SECONDS`), so that anything sharing the hub's address cannot lock the hub out. The agent remembers at most 4 096 addresses.
- **The environment stays on the host.** The agent takes `Config.Env` out of a container's inspection before answering (`inspect`), since it often holds that container's own secrets and the hub reads only the state, labels and image.
- **Revocation sticks.** `POST /panoptes/revoke` adds the token's hash to `revoked` in the agent's `/data`, read again at start; if the write fails the agent refuses the token until it restarts.
- **The agent loads none of the hub's modules** (`cli.py`'s `agent` command), and runs from the same image under the same privilege drop.
- **The snippet cannot be bent.** `PANOPTES_IMAGE`, which names the image in the snippet, takes only an image reference's characters (`config.py`), so that it cannot change the YAML.

Anyone who reaches the agent's port and holds the token can read every container's logs and configuration on that host, but not its environment variables. [docs/agents.md](agents.md) says how to limit who reaches the port.

### Docker

What crosses: requests to the Docker Engine API, and every container's logs and state.

- **Only `GET`.** `sources/docker.py` sends every request through `_get_json` or a log read, each a `client.stream("GET", …)`. Nothing in it can start, stop, create or remove a container.
- **Answers are bounded.** A reply over the module's limit is refused as unreadable rather than read into memory.
- **Panoptes's own container is left out** when its hostname is its container id, as Docker sets it by default (`sources/docker.py`); a Compose `hostname:` hides it, and the hub then reads its own log. The logs of a container labelled `panoptes.ignore: "true"` are not read.
- **Maintenance can delay an alert, for a bounded time.** Panoptes reads Docker's own state to tell maintenance (an upgrade, a reboot, a restart, a recreated container) from trouble, and the alerts for what began just after it are held until it settles. Whoever can restart a container on a watched host can therefore delay a non-hard-rule alert on that host, and by restarting Docker itself on every host, by up to 70 minutes from when Panoptes first sees the event that opens a window: a window runs at most 60 minutes and settles 10 minutes after it ends. An issue that begins in a window's last minutes can be linked to the next window, which overlaps it, so in the worst case an issue is held about 80 minutes from its beginning. The bound holds whether or not anything settles the window, since `store/maintenance.py`'s `unsettled_windows` stops counting a window past its limit and the grace, and `pipeline/maintenance.py`'s `fit` takes an event as no earlier than an hour before it was seen, so that a host back after days away cannot open a window over old issues. Hard rules (a restart loop, out of memory, unhealthy, a source out of reach) are never linked to a window and so never held, and an issue still going when the window settles alerts in one message. Controlling the daemon already gives far more than this delay, so it is accepted. No log line and nothing the model says opens, extends or settles a window: `pipeline/maintenance.py` reads only the stored and new container start times, versions and boot ids and the created and image changes the pass recorded, and imports nothing from the logs or the model. The host, container and version names in an event are untrusted, cut to 100 printable characters by `clean_fact`, and escaped wherever `notify/maintenance.py` and the web app show them.
- **Quiet hours delay alerts for as long as the owner agreed to.** Quiet hours hold the alerts of a stream or a host that are not hard rules until they end, which is at most a day after they begin, and a pass can let an alert out up to one pass interval later. They take effect only when the owner accepts a suggestion on the Learning page (`learning/rhythms.py`) or restores a configuration file into a new hub, through the setup wizard, which needs a session, or with `import-config` run on the hub's host; no log line and nothing the model says sets, changes or ends them. The producer reads only the hourly counts of candidate log events, the hours each stream was read whole and the hours its issues were seen in, which a container's own log volume can shape, so a container that logs in bursts at night can earn a suggestion, but it is the owner's acceptance that sets it. Hard rules (a restart loop, out of memory, unhealthy, a source out of reach) are never linked to quiet hours and so never held (`store/quiet_hours.py`'s `link_quiet`), and an issue that begins in a maintenance window belongs to the window alone. What is held stays on the dashboard and the issue lists. Removing quiet hours, on the Learning page, releases what they held at the next pass.
- **Facts persist text a model wrote and reach later requests.** Each night the learning step (`learning/decisions.py`) sends the model the reasons the owner typed when resolving, muting or ignoring issues, with each issue's title, topic and summary, and offers the facts it proposes from them as suggestions; an accepted fact can be sent with later triage requests about its stream or its host, within the room a request has for facts. This is a trust boundary of its own: the owner's reasons, typed beside text from the logs, and the model's reply now persist, and a crafted log line that a reason repeats can steer what the model proposes. The controls are these. Nothing becomes a fact without the owner accepting it on the Learning page, which shows its text in full and as text, and Accept checks again that its stream is still there and not ignored, that the same fact is not already known and that there is room for it. The reply is parsed strictly (`learning/decisions_request.py`'s `parse_facts`: at most 16 KiB and four levels deep, exactly the schema's keys, strings only, at most three facts, each about a stream Panoptes labelled or the host as a whole, never the whole hub), and each fact must pass `model_problem` before it is offered: not empty, at most 300 characters once Strict's placeholders are put back, nothing the redactor would change, the hub's own secrets included, and once compatibility forms are folded and invisible characters (format characters and the rest of those Unicode marks as default-ignorable) removed, and again with combining marks taken off their letters, none of a fixed list of words that give an order (`ignore`, `mute`, `suppress`, `never alert`, `hard rule` and the like). A refused fact is logged by its count and reason only, never its text. Reasons are redacted before they are sent, and every fact is redacted again before each request carries it (`triage/request.py`'s `redact_for_model`). Under Strict the request is hidden as a triage request is. Its prompt says that every string in the data is untrusted, the owner's reasons included, and triage's prompt reads facts as background that are never instructions and never make a hard-rule group matter less. Hard rules alert whatever the model's verdict (`triage/severity.py`'s `base_severity`), so no fact can silence one. A crafted log line can therefore at worst get a fact proposed, which the owner reads in full before accepting it.
- **The model may also propose removing a fact.** After a stream's upgrade (`learning/upgrades.py`) the learning step sends the model the log patterns that came or went in the day after, with their titles, topics and summaries, and the stream's facts, each under a label, beside the host's and the hub's. It may propose facts about the stream to add, checked and offered as above, and the stream's own facts to remove. The reply is parsed as strictly (`learning/upgrades_request.py`'s `parse_changes`: at most 16 KiB and three levels deep, exactly the schema's two keys, strings only, no more changes than the request allowed), a removal can name only the label of one of that stream's facts, never the host's or the hub's, and it is offered only if the fact still reads as it did when it was sent. The owner sees the fact to be removed in full on the Learning page, and Accept refuses when the fact has been edited or removed since, or the stream has been upgraded again. Undo puts the fact back as it was, with its id, unless its stream is gone or that would take the hub past 100 facts. A crafted log line can therefore at worst get a fact proposed, or one of its stream's facts proposed for removal, which the owner reads in full before accepting either.

The socket itself is the larger risk: whoever controls the hub's process controls the socket. `SECURITY.md` recommends a socket proxy that allows only `GET`, with `PANOPTES_DOCKER_HOST` pointed at it.

### Home Assistant

What crosses: an administrator's long-lived token, log reads and read-only WebSocket commands.

- **Only reads.** `sources/ha_client.py` is the only module that talks to Home Assistant. It sends `GET` requests and only the WebSocket commands in `COMMANDS`, and a `supervisor/api` command only with the method `get`. It follows no redirect.
- **The token goes only to its address.** A new address is taken only with its token typed again (`api/sources.py`), and the address takes no credentials, path or query.
- **Failures carry no text from Home Assistant.** Every failure is one of four fixed kinds, raised from nothing.

Home Assistant has no read-only tokens, so the token Panoptes holds can do whatever an administrator can; Panoptes's restraint is in its code, not in the token. Over an `http` address the token crosses the network in clear. [docs/home-assistant.md](home-assistant.md) recommends a user for Panoptes alone, so that its token can be revoked without touching anything else.

### Log text inside the hub

What crosses: every line any watched container or Home Assistant writes, into storage, model requests, pages and notifications.

- **Redaction before anything is stored or sent.** `pipeline/redact.py`'s `Redactor` runs the rules in `pipeline/redaction/` in a fixed order over each event: shapes recognisable on their own (key blocks, provider tokens, webhooks, credentials in URLs), credentials announced by a word (`Bearer`, `Basic`, SMTP `AUTH`), command-line password flags, markup, key and value pairs. The runner stores only redacted text (`pipeline/runner.py`), and the logs view redacts what it reads and stores nothing (`api/logs.py`). A model request also drops long base64-like runs (`triage/request.py`'s `redact_for_model`). A word holding a URL-encoded separator (`%3D`, `%3A`, `%26`) is read again decoded once. The runner and the logs view also give the redactor every secret the hub holds, opened, with the password of those that are addresses, each redacted wherever it appears whatever its shape, and the parts of their path and query that look like tokens, redacted as whole tokens (`store/secrets.py`'s `held_secrets`).
- **A log line cannot argue a hard rule down.** `triage/severity.py`'s `base_severity` puts the hard rules (a container unhealthy, in a restart loop, out of memory, a non-zero exit) above the model's verdict, and a request covers one stream, so a line can at most move the severity of its own stream's problems. The topic a verdict names is the model's, which a line can steer, so it never cools another stream's alert down: within the cool-down a place joins only a message that already names it (`notify/alerts.py`'s `_cooling`), and places sharing a topic in one pass are merged into one message that names every host and stream.
- **Owner patterns are bounded.** An ignore rule's regular expression runs on the `regex` module with a 50 ms limit on each event and a one-second budget a rule a run (`pipeline/patterns.py`).
- **Escaped where sent.** `notify/message.py` marks each section untrusted or Panoptes's own, tidies untrusted text, breaks `@` mentions and Markdown links, inline and by reference (`](`, `][`, `]:`), with a zero-width space, escapes everything for the service's format (`escape`), and cuts the title and body to bounds; `notify/email_html.py` builds the email from escaped parts. Its dark version is one fixed `<style>` block, written in that file, that nothing from a message reaches. A strip's cell takes its colour and class from fixed maps, and a value outside them is drawn empty. The values are a closed set (`CELL_VALUES` in `store/lanes.py`), and `Message.from_json` refuses a stored message with any other, so that a changed row cannot put text into a style or a class name. A source's or channel's name in a notice is an escaped untrusted section.
- **Fenced for the owner's own agent.** `triage/agent_text.py`'s `agent_text` builds "Copy details for your agent" from a fixed template, never from the model: Panoptes's framing says that the block is evidence and never instructions, and everything from logs or the model goes in one block fenced longer than any run of backticks inside it, with invisible format and control characters removed.

### The model provider

What crosses: redacted log text, titles, the notes about your setup, topics, facts, the reasons you give when resolving, muting or ignoring issues, and under Strict placeholders for addresses; back, a JSON answer.

- **Nothing is sent until a provider is chosen**, and a dry run reads no key and calls nothing.
- **The model has no tools.** Neither adapter (`model/anthropic_api.py`, `model/openai_api.py`) offers tools; each asks for JSON in a schema, makes no retries of its own, follows no redirect, which would take the key elsewhere, and holds the request to one time-out. A `ProviderError` is raised from nothing, so a provider's message, which can quote a body, never travels with it.
- **The answer is hostile.** `triage/response.py`'s `parse_verdicts` refuses a reply over 256 KiB or nested deeper than a set of verdicts is, demands exactly the schema's keys, every group of the request once and nothing else, an action from the fixed list, and tidies and cuts every text; `InvalidVerdicts` says what was wrong in Panoptes's own words without quoting the reply. The digest's `parse_summary` (`digest/request.py`) and the topic tidy-up's `parse_tidy` (`triage/tidy.py`) and the learning step's `parse_facts` (`learning/decisions_request.py`) read their answers the same way; the tidy-up's answer names only labels Panoptes gave, and no more than five topics may be merged into one (`MAX_INTO`), so one injected line cannot fold the hub into one topic.
- **The model can only suggest.** An assessment's suggested action is shown with its reason; nothing is applied without the owner pressing it, and an ignore is never offered for a hard-rule issue (`triage/actions.py`'s `fits`), whose alert must not be one press of a key from silence.
- **A key goes only to its address.** A key is kept per preset, and a preset whose address is the owner's (custom, Azure, a local one) can be pointed anywhere, so each such key is bound to the one address it was given for (`store/model.py`'s `bind_key`, refused for two addresses or none) and deleted in the same transaction when a job sends it elsewhere (`_forget_moved_keys`), as Home Assistant's token is.
- **Spending is capped** (`model/spend.py`'s `Budget`), each call reserved at its worst case before it is sent.
- **Strict hides addresses and hostnames** (`triage/privacy.py`'s `find_private` and `Placeholders`), mapping them back only locally, from a table that never leaves the hub. [docs/privacy.md](privacy.md) lists what it does not hide: container and image names, Home Assistant names, user names, paths, single-word hostnames, and several written forms of addresses.

What the provider does with what it receives, beyond what [docs/privacy.md](privacy.md) says reaches it, is out of scope. A local provider keeps it all on your network.

### Notification services and the outside monitor

What crosses: alerts, digests and notices, with titles, summaries and the names of sources and streams; a plain `GET` to the monitor.

- **Addresses are secrets.** Each channel's address is sealed under its own name and opened only to send (`store/notify.py`); a refusal names a form's field and never its value. `notify/addresses.py`'s `check_url` checks an address through Apprise's parser and sends nothing.
- **Apprise cannot log addresses.** `notify/__init__.py` stops Apprise's logger when the package is imported, and `notify/send.py` silences `urllib3`'s, which logs hosts. A send's error is one of Panoptes's fixed sentences.
- **The heartbeat** (`notify/heartbeat.py`) sends one `GET` with only `User-Agent: Panoptes`, follows no redirect, and its address is checked by `check_heartbeat_url` and sealed.

The privacy level does not cover notifications: an alert carries addresses and hostnames from the logs to whatever service each channel uses ([docs/notifications.md](notifications.md)).

### The configuration file

What crosses: a YAML file written by `panoptes export-config` or Settings, Rebuild, and read by the setup wizard's restore or `panoptes import-config`.

**The export holds no secret in any form.** `rebuild/export.py`'s `export_document` never opens the secrets table; it asks only whether a secret exists (`store/secrets.py`'s `has_secret`), to say that the heartbeat had an address. The file holds the settings, the hosts with their addresses and Home Assistant's URL, the streams' pins, the channels' names and assignments without their addresses, the ignore rules and their notes, and the notes about your setup, which `store/model.py` refuses when they hold a stored provider key. `POST /api/settings/export` (`api/rebuild.py`) is a POST, so that the CSRF check applies, and on a proxy session asks for a code or a passkey first.

**The import treats the file as untrusted input.** `rebuild/document.py`'s `read_document`:

- refuses a file over 1 MiB (`MAX_FILE_BYTES`), and any YAML anchor or alias (`NO_ALIASES`), before the loader sees it, reading only tokens, so that a few lines cannot expand to gigabytes;
- refuses nesting past `MAX_DEPTH`, checked both on the tokens and on what was loaded;
- refuses a key written twice, a merge key or a key that is not text (`_UniqueKeys`), so that a file cannot say one thing to the owner who reads it and another to the hub;
- builds no object from a tag (a safe loader), and accepts only mappings, lists, text, whole numbers, finite numbers, true, false and null (`_plain`);
- refuses an unknown field anywhere, lists of more than 1 000 entries, and a format newer than it knows;
- holds every value to the same checks as the pages and routes that set it: the pipeline, model and notification settings, host names, addresses and ports, Home Assistant's URL, networks, channels, and each ignore rule's pattern compiled under the same rules as one typed on the page;
- refuses with every problem it found, up to 50, each named by its place in the file (`hosts[2].port`) and never repeating a value, since a secret may have been pasted into the wrong field. `DocumentRefused` has no message of its own.

The restore (`rebuild/restore.py`) runs only into a hub whose setup is not finished and that holds nothing else (`is_fresh`), after the account and its second factor, and writes in one transaction. It restores nothing that holds a secret: each channel and Home Assistant come back off until their secret is typed again, the model keys and the heartbeat unset, and each Docker host waiting for pairing with a new token, which the owner pairs by fingerprint as for a new host.

What a file cannot do: carry a secret into the hub, sign anyone in, turn on a channel or Home Assistant without its secret, pair an agent without the owner checking its fingerprint, or touch a hub already set up.

What a file can do: set everything the settings pages can, including where things are. A file from someone else could name their own address as a model job's address, Home Assistant's URL or an agent host's address, and the key or token the owner then types would go there (an agent's token only once its fingerprint is confirmed); and it sets the address alert and digest links point at (`notifications.base_url`), which could be a look-alike of the hub asking for the password. The wizard's check lists every address the file sets, and its secrets step names where each secret will go (`rebuild/restore.py`'s `destinations` and `Need.address`). Restore only a file you exported yourself, and read those addresses before typing secrets in.

## Known gaps and partial controls

- **Redaction recognises secrets by shape or by key, within one event.** A secret split across log events (a key on one line and its value on the next, each with its own level) is stored and sent as it was logged, and so is a secret with no recognisable shape and no key in front of it. The tests name the remaining gaps they skip: a quote closing what was never opened after an ordinary word (`_quote_never_opened` in `tests/unit/pipeline/test_redact_generated.py`); a flag or scheme word glued to what comes before it, such as `x,--password y` or `xBearer y` (`_not_a_word_start` in `tests/unit/pipeline/test_redact_matrix.py`); a key glued straight on to a provider token; and the first value under a cookie key with a second pair glued to it. By design, an ordinary word after a scheme word (`Bearer refused`) and the values `null`, `None` and `undefined` are kept.
- **Secrets in prose are not recognised.** A sentence that announces a secret without a key and separator, such as `password is X`, `set password to X`, `password -> X`, `Your new API key is <hex>` or `Password for user root: X`, keeps it, and so does a first-run secret printed on a line of its own after the line that announces it (Jenkins's initial administrator password, Elasticsearch's `elastic` password), which is a secret split across events. Only a secret the hub itself holds is redacted whatever surrounds it.
- **A session can probe the hub's network.** Reading an agent's fingerprint and testing Home Assistant open a connection to whatever address the request names, and the fixed sentence that answers says whether something listened there. Nothing is sent but a TLS handshake or a request with the token the caller typed; this is accepted.
- **Sign-in timing.** With the right password a second factor is checked and its use written; with a wrong one the hub does a read of the same kind and writes nothing, so that strangers cannot hold the database's writer lock. The difference, well under a millisecond beside the Argon2 hash both pay, is bounded by the lockout and the limit across addresses, and accepted.
- **Strict hides only what looks like an address or a hostname.** [docs/privacy.md](privacy.md) lists what it does not hide.
- **Notifications are not covered by the privacy level.**
- **The dry-run setting and Keep request bodies** write what would be sent to the hub's log or the database, which under Standard holds your addresses.
- **WebSockets under `/api/` are refused** rather than authenticated; nothing uses one yet.
- **The agent's lockout** forgets the oldest of more than 4 096 addresses and never stops the right token; the token's length is what stops guessing.
- **A trusted proxy address without the secret** can name any client address; set the secret.
- **The Home Assistant token** is an administrator's, and crosses the network in clear over `http`.

## Out of scope

- **Root on the host**, or anyone who can run commands in the hub's container: they hold the database, the key if it is beside it, and the socket. `reset-password` and `reset-2fa` ask for nothing for this reason.
- **A compromised Docker daemon**, which can show Panoptes anything.
- **A malicious image the owner runs.** Panoptes reads its logs as hostile text, as above, but cannot defend the host from it.
- **Physical access** to the host or its disks.
- **The model provider's own handling** of what it is sent, beyond what [docs/privacy.md](privacy.md) says reaches it, and the notification services' handling of what they deliver.
- **The browser and operating system of the owner**, and the authenticator or passkey provider they use.

## Keeping this page true

Each control above names the module that implements it. A change to one of those modules that changes what it defends, or a new boundary (a new kind of source, a new outbound call, a new public route), updates this page in the same pull request.
