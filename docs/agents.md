# Agents

Panoptes watches the Docker host the hub runs on by itself. To watch the Docker of another machine, you run a small agent on it, from the same image, and pair it with the hub. This page is for the owner of that machine: what the agent reads and never does, the Compose service it runs as and each of its lines, how pairing checks that the hub talks to your agent and no other, how to limit who can reach it, and what to do when it is revoked, its certificate changes or its version does not match the hub's.

## What the agent does

The agent is a read-only relay. The hub connects to it over HTTPS, sends the host's token with every request, and the agent passes exactly four kinds of read on to Docker:

| Request | What the hub reads |
|---|---|
| `GET /info` | the Docker host's name, Docker version and kernel version |
| `GET /containers/json` | the containers, with only `all` |
| `GET /containers/{id}/json` | one container's state, without its environment variables |
| `GET /containers/{id}/logs` | one container's logs, with only `stdout`, `stderr`, `timestamps`, `since`, `until` and `tail`, and never `follow` |

Everything else is answered by the agent itself and never reaches Docker: another path is 404, another method on one of these paths is 405, an unknown parameter, a parameter given twice or a container id that is not an id or a name is 400. The request sent on to Docker is rebuilt from what was checked, with none of the caller's headers. When Docker does not answer, the agent says so in one fixed sentence and never passes on Docker's own text.

The agent never starts, stops, creates, changes or removes anything, takes the environment variables out of a container's state before answering, since they often hold that container's own secrets and the hub never reads them, never opens a stream that stays open, and keeps no logs or Docker data. It writes nothing but its own key and certificate, and the hashes of tokens the hub has revoked (see [The files in /data](#the-files-in-data)). Its own log holds its start, with the fingerprint; one line for each refused request, with its kind and the address it came from; the line that locks an address out after ten wrong tokens; the hub's revocation of its token, or the failure to record one in `/data`; one line when Docker does not answer it and one when Docker stops answering part-way through a reply, each naming only the kind of failure; and the warnings of Uvicorn, the server it runs in, such as the line for a reply it had to cut short. It never holds a token or anything Docker said.

On the build machine the agent uses about 35 MiB of memory at idle; the smoke test fails the image above 80 MiB.

The hub reads `GET /info` from each Docker host every pass, for the Docker and kernel versions it uses to tell an upgrade or a reboot from other trouble; it is the read in the table above, so the agent allows nothing it did not.

## Adding a host

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/hosts-add-dark.png">
  <img src="images/hosts-add-light.png" alt="The Hosts page with the form to add a Docker host open.">
</picture>

1. In Panoptes, open the Hosts page, choose **Add a host** and, if Home Assistant is offered beside it, keep **A Docker host**. Give the host a name, which is how it is listed (as `docker · name`), the port the agent should listen on, 7267 unless something else on the host uses it, and, if you like, the network it is listed under, then choose **Add host**.
2. The hub makes a token for the host and shows the Compose service for its agent, with the token in it. Copy it into a `compose.yaml` on the host, or add the service to one you have, and start it with `docker compose up -d`. The snippet is shown again on the Hosts page until the host is paired, and never after, since it holds the token.
3. Back in Panoptes, choose the host on the Hosts page, then **Continue pairing**, and give the address the hub reaches the host at: a host name, an IPv4 address such as `192.0.2.20`, or an IPv6 address in brackets such as `[2001:db8::20]`, with no scheme, port or path.
4. The hub reads the agent's certificate and shows its fingerprint, without sending the token. Compare it with the one in the agent's log (see [The fingerprint](#the-fingerprint)) and choose **It matches, add** only if the two are the same.

The hub then sends the token for the first time, over a connection that trusts that certificate alone, and asks the agent which protocol it speaks. Once it answers, the host is turned on, and the next pass gives it its first read: what that read finds is told in the host's first look rather than alerted on, as for any new source.

## The snippet, line by line

The hub writes it for each host; this is its shape, with the name, image, token and port filled in.

```yaml
# The Panoptes agent for the host "media-box".
services:
  panoptes-agent:
    image: ghcr.io/grovolis/panoptes:0.10.0
    command: agent
    restart: unless-stopped
    environment:
      PANOPTES_AGENT_TOKEN: "…"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - panoptes-agent-data:/data
    ports:
      - "7267:7267"
    # Starts as root only to join the group that owns the socket, then switches to uid 10001.
    user: root
    read_only: true
    cap_drop:
      - ALL
    cap_add:
      - SETGID
      - SETUID
    security_opt:
      - no-new-privileges:true
    labels:
      panoptes.ignore: "true"
    healthcheck:
      test: ["CMD", "panoptes", "healthcheck", "agent"]

volumes:
  panoptes-agent-data:
```

- `image` is the hub's own image and version, so that the agent speaks the hub's protocol. Update the agent when you update the hub.
- `command: agent` starts the agent instead of the hub.
- `restart: unless-stopped` brings it back after a reboot or a crash, and not after you stop it.
- `PANOPTES_AGENT_TOKEN` is the host's token, 43 letters, digits, `-` and `_`. The agent refuses to start without one of that shape, with a sentence that names the variable and never its value. Anyone who has the token and can reach the port can read what the agent relays, so keep the file it is in readable by its owner alone (`chmod 600 compose.yaml`).
- `/var/run/docker.sock` is how the agent reads Docker. Mounting it `:ro` would not make Docker's API read-only, so the snippet does not pretend to; the agent's own filter is what keeps the hub to reads. To narrow it further, see [Behind a socket proxy](#behind-a-socket-proxy).
- `panoptes-agent-data:/data` keeps the agent's key and certificate across restarts and updates. Without it the agent would make a new certificate each time it is created, and the hub would refuse it each time.
- `ports` publishes the agent's port 7267 on the host's port. As written it listens on every address of the host; see [Who can reach the agent](#who-can-reach-the-agent) to narrow that.
- `user: root` with `cap_add: SETGID, SETUID` lets the agent join the group that owns the socket, whatever its number on this host, and then switch to uid 10001 before it opens anything else. Those two capabilities are of no use after the switch.
- `read_only: true`, `cap_drop: ALL` and `no-new-privileges:true` leave the container a read-only root filesystem, no other capability and no way to gain one. The agent needs no `/tmp`.
- `panoptes.ignore: "true"` keeps a hub that watches this Docker from reading the agent's own logs.
- `healthcheck` checks that the agent completes a TLS handshake on its port, sending nothing over it.

## The fingerprint

The agent makes its certificate on first start: an ECDSA P-256 key, self-signed, with the name `panoptes-agent` and valid for 100 years. Its fingerprint, the SHA-256 of the certificate, is in the agent's log every time it starts:

```sh
docker compose logs panoptes-agent
```

Look for `Panoptes agent ready on port 7267. Fingerprint: SHA256:…`, 32 pairs of hexadecimal digits. The hub shows the fingerprint of the certificate it read at the address you gave. When the two are the same, the hub is talking to your agent; when they differ, something else answered at that address, and you should not go on.

The hub pins the certificate itself, not a name or an authority. It never sends the token before the agent's certificate has been checked against the pin, and a different certificate is refused before anything is sent.

## Who can reach the agent

The agent is built to face a network it does not trust: every request needs the token, compared in constant time, and the agent answers nothing else. It is meant for your own network or a private overlay such as a tailnet, and is not documented for the internet. Two things keep it there: the address the port is published on, and a firewall rule.

**The address.** As the snippet writes it, the port is published on every address of the host. To publish it on one only, name that address:

```yaml
    ports:
      - "192.0.2.20:7267:7267"
```

This chooses where the agent listens, not who may connect: anyone who can reach that address can still reach the agent. It narrows the callers only when the address is one that only machines you trust can reach, such as the host's address on a tailnet or on an interface that faces your LAN alone.

**A firewall rule.** To admit the hub and nobody else, allow the agent's port from the hub's address only. Where that rule goes depends on how Docker carries the connection:

- Usually Docker forwards a published port with firewall rules of its own, which on Linux come before those of `ufw` and `firewalld`, so a rule there does not apply to the agent's port. Put it in Docker's `DOCKER-USER` chain, or in a firewall in front of the host.
- Where Docker's userland proxy carries the connection instead (rootless Docker, Docker Desktop, or Docker's firewall rules turned off), the proxy accepts it on the host itself, and an ordinary host firewall rule, in `ufw`, `firewalld` or the `INPUT` chain, does apply.

**Lockout.** Ten requests with a wrong or missing token from one address within ten minutes lock that address out for ten minutes, with 429. The address is the one the connection comes from, never a header. The right token always passes, even from a locked address, and an address that presented it within the last hour is never locked out: the token is too long to guess, so the lockout guards nothing it could, and where Docker's userland proxy carries the connection every caller reaches the container from one address, the proxy's, so anyone who can reach the port could otherwise lock the hub out with ten wrong tokens. You can tell the agent cannot tell callers apart by the refusal lines in its log: they all name the same private address, such as the Docker network's gateway. Make sure only the hub can reach the port all the same: a host firewall rule that admits only the hub's address works, as above, and so does publishing the port only on an address that only trusted machines can reach, such as a tailnet address. Publishing it on the host's ordinary address does not, by itself, keep anyone out.

## Behind a socket proxy

Instead of mounting the Docker socket, you can run a socket proxy beside the agent and point the agent at it:

```yaml
    environment:
      PANOPTES_AGENT_TOKEN: "…"
      PANOPTES_DOCKER_HOST: tcp://socket-proxy:2375
```

and remove the `/var/run/docker.sock` line. The proxy must allow `GET` requests to `/info` and `/containers`, and nothing else is needed. A proxy that refuses `/info` leaves the host without its version facts, so an upgrade or a reboot is not told as one, though its containers' restarts are still seen. `PANOPTES_DOCKER_HOST` takes `unix://` and a socket's path, or `tcp://` and a host and port; the agent refuses to start with anything else, with a sentence that does not repeat the value, since an address can hold a password. The proxy then limits what a flaw in the agent could do, and the agent still filters what the hub may ask.

## When something goes wrong

The hub reads each host on every pass. When a read fails it marks the host unreachable with one of these sentences, on the Hosts page and on Today, and the next pass tries again.

- **The agent on this host does not answer; check that its container is running and that its port is reachable from the hub.** Nothing completed a TLS handshake at the address and port: the agent is stopped, the port is not published, a firewall drops it, or the address has changed.
- **The agent's certificate has changed. Check the fingerprint again on the Hosts page.** The agent answered with another certificate than the one pinned, so the hub sent it nothing. This happens when the agent's volume was removed or replaced, and it made a new key. Choose **Check the fingerprint again** on the host, compare the new fingerprint with the agent's log as when you added it, and pin it: the host keeps its streams, issues and learning. If you did not expect a change, find out what answered before you pin it.

  **Check the fingerprint again** also moves a host whose address changed. Pinning sends the host's token to the agent at the address you type, so when that is not the address the host is paired at, Panoptes asks for your password and a code from your authenticator, or a passkey, first (signed in through a proxy, only the code or passkey). Someone who has taken over a signed-in browser cannot point a paired host at a machine of theirs and receive its token. A first pairing, and checking again at the same address, ask for nothing more.
- **The agent refused this hub's token. If the host was paired with another hub, add it again.** The agent is running with another token than the one the hub keeps for it, for example after a snippet from another hub, or another host's, was pasted.
- **The agent has revoked this hub's token. Add the host again to watch it.** The token was revoked, by this hub or another one with the same token.
- **The agent and the hub speak different protocol versions; run the same Panoptes version on both.** The agent's image is of another version than the hub's. Change its `image` to the hub's version, which a new host's snippet names, and `docker compose up -d` again. The hub asks before every pass, so an agent updated without the hub, or the hub without the agent, shows this at the next pass.
- **The agent at *address* could not reach Docker on its host; check that Docker is running there and that the agent's PANOPTES_DOCKER_HOST points at it.** The agent answered, but Docker behind it did not: check the socket, or the proxy, on the host.

## Revoking a host

On the Hosts page, choose the host, then **Revoke** in the pane that opens. The hub first tells the agent to refuse the token from then on, then removes the host with its streams, its issues and its token, whatever the agent answered. To watch the host again, add it again, which makes a new token and a new snippet.

When the agent did not answer, because it was stopped or could not be reached, the page says so. The hub has forgotten the token, but the agent does not know it was revoked and would still accept it from anyone who has it, and the token is still in the host's `compose.yaml`. Stop and remove the agent's container on the host (`docker compose down`), and delete the service from the file.

## The files in /data

| File | What it is |
|---|---|
| `agent.key` | the certificate's private key, mode 0600, readable by the agent alone |
| `agent.crt` | the certificate, which the hub pins |
| `revoked` | made at the first revocation: the SHA-256 of each revoked token, one a line, so that a revoked token stays refused across restarts |

The agent keeps nothing else: no database, no logs, no Docker data. It refuses to start when only one of `agent.key` and `agent.crt` is there, or when the two do not belong together, rather than make a new identity the hub has not pinned. To make a new one on purpose, remove both, or the volume, and pin the new fingerprint as after a changed certificate. Removing `revoked` with them forgets which tokens were revoked, which matters only if the agent is then started again with a revoked token.
