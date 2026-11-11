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

## The Docker socket

The example `compose.yaml` mounts the Docker socket. Access to the socket is access to the whole Docker API, whatever the mount's `:ro` flag says: it reveals every container's configuration, environment variables included, and allows starting, stopping and creating containers, which amounts to root on the host. Panoptes sends only `GET` requests, so a way to make it send anything else is a vulnerability. To limit what a compromised Panoptes could do, put a socket proxy that allows only `GET` requests in front of Docker and point `PANOPTES_DOCKER_HOST` at it instead of mounting the socket.

The container starts as root with only the `SETUID` and `SETGID` capabilities, joins the socket's group, switches to uid 10001 and refuses to run if it could become root again. A way for it to keep or regain root after that is a vulnerability too.
