#!/usr/bin/env bash
# Runs a built Panoptes image against this machine's Docker the way the Compose example does, with
# a container that crashes in a loop beside it, and checks what the hub makes of it, read directly
# and through an agent; then a hub whose public listener is published through Caddy. Works on
# macOS's bash 3.2 and on Linux. It starts only containers, volumes and a network of its own, with
# names unique to the run, and removes them however it ends.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "usage: $0 <image> [platform]" >&2
    exit 2
fi

image=$1
platform=${2:-}

# Prints one line and exits 1, every time Docker restarts it.
CRASHER_IMAGE=docker.io/library/busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec
CRASHER_LINE='ERROR: cannot open device /dev/ttyUSB0: code 17'
# The template Panoptes keeps: a number after a letter is part of a name and stays.
CRASHER_TITLE='ERROR: cannot open device /dev/ttyUSB0: code <n>'
# The reverse proxy docs/mcp.md shows, in front of a hub's public listener, and the secret it sends
# the hub, made up for the run.
PROXY_SECRET=e2e-proxy-secret-not-real-0123456789abcdef
CADDY_IMAGE=docker.io/library/caddy:2.11.9@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b
# The whole script stops after this many seconds, whatever it is waiting for.
TIME_LIMIT=${E2E_TIME_LIMIT:-600}

run_id="panoptes-e2e-$$-$(date +%s)-${RANDOM}"
crasher="${run_id}-crasher"
hub="${run_id}-hub"
blind="${run_id}-blind"
volume="${run_id}-data"
blind_volume="${run_id}-blind-data"
# A hub that watches no Docker of its own and reads this machine's through an agent, which it
# reaches by its container name on a network of the run's own.
paired="${run_id}-paired"
paired_volume="${run_id}-paired-data"
agent="${run_id}-agent"
network="${run_id}-net"
# A hub with a public listener, reached only through a Caddy of the run's own on its network.
proxied="${run_id}-proxied"
proxied_volume="${run_id}-proxied-data"
proxy="${run_id}-caddy"
agent_dir=
failures=0
watchdog=
pulled=
caddy_pulled=

cleanup() {
    if [ -n "$watchdog" ]; then
        kill "$watchdog" >/dev/null 2>&1 || true
    fi
    if [ -n "$agent_dir" ]; then
        agent_compose down -v --timeout 5 >/dev/null 2>&1 || true
        rm -rf "$agent_dir"
    fi
    docker rm -f -v "$crasher" "$hub" "$blind" "$paired" "$agent" "$proxied" "$proxy" \
        >/dev/null 2>&1 || true
    docker volume rm -f "$volume" "$blind_volume" "$paired_volume" "$proxied_volume" \
        >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    # Only an image this run pulled; one that was here before stays.
    if [ -n "$pulled" ]; then
        docker image rm "$CRASHER_IMAGE" >/dev/null 2>&1 || true
    fi
    if [ -n "$caddy_pulled" ]; then
        docker image rm "$CADDY_IMAGE" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'echo "FAIL: the script ran for more than $TIME_LIMIT s" >&2; exit 124' TERM

(sleep "$TIME_LIMIT" && kill -TERM $$) >/dev/null 2>&1 &
watchdog=$!

pass() { echo "ok: $1"; }
fail() {
    echo "FAIL: $1"
    failures=$((failures + 1))
}

if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "FAIL: no such image: $image" >&2
    exit 1
fi

# As in compose.yaml: root with only the two capabilities that switch user, which the hub drops
# straight away.
compose_style=(--user root --read-only --tmpfs /tmp --cap-drop ALL --cap-add SETGID --cap-add SETUID
    --security-opt no-new-privileges --label panoptes.ignore=true)

wait_healthy() {
    local name=$1 status=starting
    for _ in $(seq 1 60); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo gone)
        if [ "$status" = healthy ] || [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || echo false)" != true ]; then
            break
        fi
        sleep 1
    done
    if [ "$status" != healthy ]; then
        echo "FAIL: $name is '$status', not healthy" >&2
        docker logs --tail 40 "$name" >&2 || true
        exit 1
    fi
}

# Answers a question about `panoptes status --json`, asked in Python inside the hub's container,
# so that the host needs nothing but Docker. The program reads the status from standard input and
# finds the crasher's name in the environment.
# One pass. run-once exits 1 when no pass happened, which here can only be the hub's own scheduled
# pass holding the lease, so it is tried again for a while.
run_once() {
    local output
    for _ in $(seq 1 10); do
        if output=$(docker exec "${1:-$hub}" panoptes run-once 2>&1); then
            return 0
        fi
        sleep 3
    done
    echo "run-once failed ten times; the last attempt said:" >&2
    echo "$output" >&2
    return 1
}

ask() {
    docker exec -e CRASHER="$crasher" -e HUB="$hub" "$1" \
        sh -c 'panoptes status --json | python3 -c "$0"' "$2"
}

docker volume create "$volume" >/dev/null
docker run -d --name "$hub" ${platform:+--platform="$platform"} "${compose_style[@]}" \
    -v "$volume:/data" -v /var/run/docker.sock:/var/run/docker.sock:ro "$image" >/dev/null
wait_healthy "$hub"

# The crasher runs natively whatever platform the image under test is for.
if ! docker image inspect "$CRASHER_IMAGE" >/dev/null 2>&1; then
    pulled=yes
    docker pull --quiet "$CRASHER_IMAGE" >/dev/null
fi
# Started after the hub, so that every restart it counts happens while it watches.
docker run -d --name "$crasher" --restart=always \
    "$CRASHER_IMAGE" sh -c "echo '$CRASHER_LINE'; exit 1" >/dev/null
sleep 2

# 1. The hub runs as uid 10001, although the container started as root.
uids=$(docker exec "$hub" sh -c 'grep "^Uid:" /proc/1/status' 2>&1 || true)
if [ "$(echo "$uids" | awk '{print $2 $3 $4 $5}')" = 10001100011000110001 ]; then
    pass "the hub runs as uid 10001 after starting as root"
else
    fail "the hub should run as uid 10001, got: $uids"
fi

# 2. Two passes, 15 s apart, both succeed.
if run_once && sleep 15 && run_once; then
    pass "run-once, a 15 s wait and run-once again exit 0"
else
    fail "run-once did not exit 0"
fi

# 3. The crasher is a stream and Panoptes is not.
answer=$(ask "$hub" '
import json, os, sys
keys = [s["key"] for s in json.load(sys.stdin)["streams"]]
print(os.environ["CRASHER"] in keys, os.environ["HUB"] in keys)' 2>&1 || true)
if [ "$answer" = "True False" ]; then
    pass "status lists the crashing container and not Panoptes itself"
else
    fail "status should list the crasher and not the hub (crasher, hub listed): $answer"
fi

# 4. One log issue for the crasher, counted at least twice, under its masked template.
log_issue='
import json, os, sys
found = [i for i in json.load(sys.stdin)["issues"]
         if i["stream"] == os.environ["CRASHER"] and i["kind"] == "log"]
print(len(found), found[0]["count"] if found else 0)
print(found[0]["title"] if found else "")'
answer=$(ask "$hub" "$log_issue" 2>&1 || true)
first_count=$(echo "$answer" | sed -n '1s/^1 //p')
if [ "$(echo "$answer" | sed -n '1s/ .*//p')" = 1 ] && [ "${first_count:-0}" -ge 2 ] \
    && [ "$(echo "$answer" | sed -n '2p')" = "$CRASHER_TITLE" ]; then
    pass "one log issue for the crasher, counted $first_count times, titled '$CRASHER_TITLE'"
else
    fail "expected one log issue counted at least twice and titled '$CRASHER_TITLE', got: $answer"
fi

# 5. The restart loop is an observation, raised by a hard rule. It needs three restarts between
# the first pass that saw the crasher and a later one, and Docker waits longer before each
# restart, so on a slow machine a few more passes may be needed.
restart_loop='
import json, os, sys
found = [i for i in json.load(sys.stdin)["issues"]
         if i["stream"] == os.environ["CRASHER"] and i["key"] == "obs:restart_loop"]
print(len(found), bool(found and found[0]["hard_rule"]))'
answer=$(ask "$hub" "$restart_loop" 2>&1 || true)
for _ in 1 2 3 4 5 6; do
    if [ "$answer" != "0 False" ]; then
        break
    fi
    sleep 5
    run_once || true
    answer=$(ask "$hub" "$restart_loop" 2>&1 || true)
done
first_count=$(ask "$hub" "$log_issue" 2>&1 | sed -n '1s/^1 //p' || true)
if [ "$answer" = "1 True" ]; then
    pass "the restart loop is an issue raised by a hard rule"
else
    fail "expected one obs:restart_loop issue with hard_rule set (count, hard rule): $answer"
fi

# 6. A further pass, after the next restart, counts more and creates nothing. The restarts grow
# further apart, so it waits for one for up to a minute and a half.
count_issues='
import json, sys
print(len(json.load(sys.stdin)["issues"]))'
before=$(ask "$hub" "$count_issues" 2>&1 || true)
second_count=$first_count
for _ in $(seq 1 9); do
    sleep 10
    run_once || true
    second_count=$(ask "$hub" "$log_issue" 2>&1 | sed -n '1s/^1 //p' || true)
    if [ "${second_count:-0}" -gt "${first_count:-0}" ]; then
        break
    fi
done
after=$(ask "$hub" "$count_issues" 2>&1 || true)
if [ -n "$before" ] && [ "$before" = "$after" ] && [ "${second_count:-0}" -gt "${first_count:-0}" ]; then
    pass "a later run counts more ($first_count, then $second_count) and adds no issue ($after)"
else
    fail "a later run should raise the count and not the number of issues (issues $before then $after, count ${first_count:-?} then ${second_count:-?})"
fi

# 6b. doctor, run in the hub's container as an owner would, finds nothing that fails. A hub this
# young has no nightly copy yet, which is a warning and not a failure.
if said=$(docker exec "$hub" panoptes doctor --json 2>/dev/null) \
    && [ "$(echo "$said" | jq -r '.ok' 2>/dev/null)" = true ]; then
    pass "doctor --json answers \"ok\": true"
else
    fail "doctor --json should answer \"ok\": true, got: $said"
fi

# 6c. A restore from a second container on the same volume refuses while the hub runs, since the
# hub holds the volume's lock however long it has been idle.
if said=$(docker run --rm ${platform:+--platform="$platform"} "${compose_style[@]}" \
    -v "$volume:/data" "$image" restore no-such-copy.db 2>&1); then
    fail "restore beside a running hub should refuse, got: $said"
elif echo "$said" | grep -q 'The hub is running'; then
    pass "restore from a second container refuses while the hub runs"
else
    fail "restore beside a running hub should say the hub is running, got: $said"
fi

# 7. Without the socket, the hub stays healthy and says why it cannot read Docker.
docker volume create "$blind_volume" >/dev/null
docker run -d --name "$blind" ${platform:+--platform="$platform"} "${compose_style[@]}" \
    -v "$blind_volume:/data" "$image" >/dev/null
wait_healthy "$blind"
said=
for _ in $(seq 1 30); do
    said=$(docker exec "$blind" panoptes status 2>&1 || true)
    if echo "$said" | grep -q 'There is no Docker socket at /var/run/docker.sock'; then
        break
    fi
    sleep 1
done
if echo "$said" | grep -q 'There is no Docker socket at /var/run/docker.sock' \
    && [ "$(docker inspect -f '{{.State.Health.Status}}' "$blind")" = healthy ]; then
    pass "without the socket the hub stays healthy and status says why"
else
    fail "without the socket, status should say there is no Docker socket, got: $said"
fi

# 8. A host paired through the hub's own API, as the owner pairs one on the Hosts page: the
# account set up with the setup code from the log and a code from the authenticator, the host
# added, its agent started from the snippet the hub gave, the fingerprint the hub read checked
# against the one the agent logged, and pinned. The program runs in the hub's container, against
# the hub on its loopback address, and keeps its session in the container's /tmp.
hub_api() {
    docker exec -e ARG="${2:-}" -e TOKEN="${3:-}" "$paired" python3 -c '
import json, os, sys

import httpx
import pyotp

SESSION = "/tmp/e2e-session.json"
action, arg = sys.argv[1], os.environ["ARG"]
client = httpx.Client(base_url="http://127.0.0.1:7266", timeout=60)
if os.path.exists(SESSION):
    with open(SESSION) as saved:
        kept = json.load(saved)
    client.cookies.update(kept["cookies"])
    client.headers["x-csrf-token"] = kept["csrf"]


def send(method, path, body=None, expect=200):
    reply = client.request(method, path, json=body)
    if reply.status_code != expect:
        sys.exit(f"{method} {path} answered {reply.status_code}: {reply.text}")
    return reply.json() if reply.content else None


def keep(csrf):
    with open(SESSION, "w") as saved:
        json.dump({"cookies": dict(client.cookies), "csrf": csrf}, saved)
    client.headers["x-csrf-token"] = csrf


if action == "setup":
    keep(send("GET", "/api/auth/state")["csrf"])
    password = "e2e-password-not-real"
    started = send("POST", "/api/setup/account",
                   {"setup_code": arg, "username": "owner", "password": password})
    code = pyotp.TOTP(started["secret"]).now()
    keep(send("POST", "/api/setup/second-factor", {"code": code})["csrf"])
    send("POST", "/api/setup/finish", expect=204)
elif action == "add":
    added = send("POST", "/api/sources/hosts", {"name": "e2e-host", "port": 7267}, expect=201)
    print(added["id"])
    print(added["snippet"], end="")
elif action == "pair":
    source_id, address = arg.split(" ")
    read = send("POST", f"/api/sources/hosts/{source_id}/fingerprint", {"address": address})
    pinned = send("POST", f"/api/sources/hosts/{source_id}/pin", read)
    print(read["fingerprint"], pinned["host"]["state"])
elif action == "revoke":
    print(send("POST", f"/api/sources/hosts/{arg}/revoke")["agent_told"])
elif action == "hello":
    # As curl -k: the old token is sent to an agent this hub no longer trusts, to see it refused.
    reply = httpx.get(f"https://{arg}:7267/panoptes/hello", verify=False,
                      headers={"Authorization": "Bearer " + os.environ["TOKEN"]})
    print(reply.status_code)
' "$1"
}
agent_compose() {
    DOCKER_DEFAULT_PLATFORM=$platform docker compose -p "$agent" \
        -f "$agent_dir/compose.yaml" -f "$agent_dir/local.yaml" "$@"
}

docker network create "$network" >/dev/null
docker volume create "$paired_volume" >/dev/null
docker run -d --name "$paired" ${platform:+--platform="$platform"} "${compose_style[@]}" \
    --network "$network" -e PANOPTES_DOCKER_HOST=none -v "$paired_volume:/data" "$image" >/dev/null
wait_healthy "$paired"
setup_code=$(docker logs "$paired" 2>&1 | sed -n 's/.*enter the setup code \(.*\)\.$/\1/p' | tail -1)

agent_dir=$(mktemp -d "${TMPDIR:-/tmp}/panoptes-e2e-agent.XXXXXX")
paired_ok=
if hub_api setup "$setup_code" && added=$(hub_api add); then
    source_id=$(echo "$added" | sed -n 1p)
    echo "$added" | sed 1d >"$agent_dir/compose.yaml"
    token=$(sed -n 's/^ *PANOPTES_AGENT_TOKEN: "\(.*\)"$/\1/p' "$agent_dir/compose.yaml")
    # The snippet must name the image under test by itself, as it will on the owner's host.
    named=$(sed -n 's/^ *image: //p' "$agent_dir/compose.yaml")
    if [ "$named" = "$image" ]; then
        pass "the hub's snippet runs the image under test, $image"
    else
        fail "the hub's snippet names the image '$named', not $image; build it with --build-arg IMAGE=$image"
    fi
    # The run's network and its own name, and no published port, since the hub reaches it over
    # the network; the image and every restriction stay as the snippet sets them.
    cat >"$agent_dir/local.yaml" <<LOCAL
services:
  panoptes-agent:
    container_name: $agent
    ports: !reset []
    networks:
      - e2e
networks:
  e2e:
    name: $network
    external: true
LOCAL
    agent_compose up -d --quiet-pull >/dev/null 2>&1 || fail "docker compose up refused the hub's snippet"
    logged=
    for _ in $(seq 1 60); do
        logged=$(docker logs "$agent" 2>&1 | sed -n 's/.*Fingerprint: //p' || true)
        if [ -n "$logged" ]; then
            break
        fi
        sleep 1
    done
    answer=$(hub_api pair "$source_id $agent" 2>&1 || true)
    if [ -n "$logged" ] && [ "$answer" = "$logged paired" ]; then
        pass "the host is paired by the fingerprint its agent logged, $logged"
        paired_ok=yes
    else
        fail "pairing should show the fingerprint the agent logged ($logged) and pin it, got: $answer"
    fi
else
    fail "the paired hub could not be set up and the host added"
fi

# 9. The crasher is one log issue of the host's source, read through the agent.
host_issue='
import json, os, sys
status = json.load(sys.stdin)
found = [i for i in status["issues"]
         if i["source"] == "e2e-host" and i["stream"] == os.environ["CRASHER"] and i["kind"] == "log"]
errors = [s["error"] for s in status["sources"] if s["error"]]
print(len(found), found[0]["title"] if found else "", errors)'
answer=
if [ -n "$paired_ok" ]; then
    for _ in 1 2 3; do
        run_once "$paired" || true
        answer=$(ask "$paired" "$host_issue" 2>&1 || true)
        if [ "$answer" = "1 $CRASHER_TITLE []" ]; then
            break
        fi
        sleep 5
    done
fi
if [ "$answer" = "1 $CRASHER_TITLE []" ]; then
    pass "the crasher is one issue of the host's source, read through its agent"
else
    fail "expected one log issue of the crasher under e2e-host and no source error, got: $answer"
fi

# 10. Revoking tells the agent, which then refuses the old token.
told=$(hub_api revoke "${source_id:-0}" 2>&1 || true)
refused=$(hub_api hello "$agent" "${token:-}" 2>&1 || true)
if [ "$told" = True ] && [ "$refused" = 403 ]; then
    pass "revoking removes the host and the agent answers the old token with 403"
else
    fail "revoking should tell the agent and leave it answering 403, got: told $told, answered $refused"
fi

# 11. A hub whose public listener is published by Caddy alone, as docs/mcp.md shows it, with the
# hub's own port reached directly. The program runs in the hub's container, reaching the hub's
# port on its loopback address and the public address through Caddy, by the name Caddy answers
# for on the run's network and with Caddy's own certificate authority, which nothing trusts.
# Each check prints "ok" or "fail" and what it holds.
proxied_checks() {
    docker exec -e SETUP_CODE="$1" -e PROXY_ADDRESS="$2" "$proxied" python3 -c '
import base64, hashlib, os, secrets, time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pyotp

PUBLIC = "https://panoptes.example.test"
PAN = "https://grovolis.github.io/panoptes/clients/pan.json"
CALLBACK = "http://127.0.0.1:43210/callback"
PASSWORD = "e2e-password-not-real"
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "e2e", "version": "0"}}}


def check(held, what):
    print(("ok " if held else "fail ") + what, flush=True)


def mcp(client, token, **headers):
    sent = {"accept": "application/json, text/event-stream"} | headers
    if token:
        sent["authorization"] = "Bearer " + token
    return client.post("/mcp", json=INITIALIZE, headers=sent)


def csrf(client):
    return {"x-csrf-token": client.get("/api/auth/state").json()["csrf"], "origin": PUBLIC}


hub = httpx.Client(base_url="http://127.0.0.1:7266", timeout=60)
# A program on the hub port carries no session cookie, which /mcp refuses.
direct = httpx.Client(base_url="http://127.0.0.1:7266", timeout=60)
outside = httpx.Client(base_url=PUBLIC, verify=False, timeout=60)

hub.headers["x-csrf-token"] = hub.get("/api/auth/state").json()["csrf"]
started = hub.post("/api/setup/account", json={
    "setup_code": os.environ["SETUP_CODE"], "username": "owner", "password": PASSWORD}).json()
totp = pyotp.TOTP(started["secret"])
used = totp.now()
hub.headers["x-csrf-token"] = hub.post("/api/setup/second-factor", json={"code": used}).json()["csrf"]
check(hub.post("/api/setup/finish").status_code == 204, "the proxied hub is set up")
made = hub.post("/api/access/tokens", json={"name": "e2e", "scopes": ["read"],
    "privacy": "standard", "expires_days": 30, "password": PASSWORD})
lan_token = made.json().get("token", "")

check(mcp(direct, lan_token).status_code == 200, "a LAN token reaches /mcp on the hub port")
check(mcp(outside, lan_token).status_code == 401,
      "a LAN token is refused at the public address, through Caddy")
# Sign-in through a proxy is set up, and Caddy passes a client'"'"'s own header on: the public
# port refuses it rather than let the proxy'"'"'s word sign anyone in.
refused = mcp(outside, None, **{"remote-user": "owner"})
check(refused.status_code == 400 and "proxy_identity" in refused.text,
      "a proxy identity header on /mcp through Caddy is refused with 400")
for path in ("/", "/index.html", "/settings", "/issues", "/setup", "/api/health",
             "/api/dashboard", "/api/access", "/api/settings/pipeline"):
    answered = outside.get(path).status_code
    check(answered == 404, f"{path} through Caddy is not found ({answered})")
# Registration is off unless the owner turns it on, so its endpoint is not found either.
registering = outside.post("/oauth/register", json={"redirect_uris": [CALLBACK]}).status_code
check(registering == 404, f"/oauth/register through Caddy is not found while off ({registering})")
served = outside.get("/.well-known/oauth-authorization-server").json()
check(served.get("issuer") == PUBLIC, "the public document names the public address as its issuer")
check("registration_endpoint" not in served, "the public document names no registration endpoint")

# One sign-in, end to end through Caddy: pan'"'"'s document, the owner'"'"'s password and a code.
verifier = secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
state = secrets.token_urlsafe(16)
browser = httpx.Client(base_url=PUBLIC, verify=False, timeout=60)
opened = browser.get("/oauth/authorize?" + urlencode({
    "response_type": "code", "client_id": PAN, "redirect_uri": CALLBACK, "scope": "read logs",
    "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    "resource": PUBLIC + "/mcp"}))
check(opened.status_code == 302 and opened.headers.get("location") == "/connect",
      "authorize sends the browser to the consent page")
# A code the setup did not spend: each is taken once.
while totp.now() == used:
    time.sleep(1)
signed = browser.post("/api/auth/sign-in", headers=csrf(browser),
                      json={"username": "owner", "password": PASSWORD, "code": totp.now()})
check(signed.status_code == 200, "the owner signs in on the public address")
shown = browser.get("/api/oauth/consent").json()
decided = browser.post("/api/oauth/consent", headers=csrf(browser), json={
    "id": shown.get("id", ""), "allow": True, "scopes": ["logs"], "privacy": "standard",
    "password": PASSWORD})
back = parse_qs(urlsplit(decided.json().get("redirect", "")).query)
check(back.get("state") == [state] and back.get("iss") == [PUBLIC],
      "the owner allows it, and the answer carries its state and the issuer")
program = httpx.Client(base_url=PUBLIC, verify=False, timeout=60)
issued = program.post("/oauth/token", data={
    "grant_type": "authorization_code", "code": back.get("code", [""])[0],
    "redirect_uri": CALLBACK, "client_id": PAN, "code_verifier": verifier,
    "resource": PUBLIC + "/mcp"}).json()
access = issued.get("access_token", "")
reached = mcp(outside, access)
check(reached.status_code == 200 and "panoptes" in reached.text,
      "the token it was given reaches /mcp through Caddy")
check(mcp(direct, access).status_code == 401, "that public token is refused on the hub port")
check(mcp(direct, access, host="panoptes.example.test").status_code == 401,
      "the public address sent straight to the hub port grants nothing public")
check(direct.get("/.well-known/oauth-authorization-server",
              headers={"host": "panoptes.example.test"}).status_code == 404,
      "nor offers the public sign-in there")
renewed = program.post("/oauth/token", data={"grant_type": "refresh_token",
    "refresh_token": issued.get("refresh_token", ""), "client_id": PAN}).json()
check(mcp(outside, renewed.get("access_token", "")).status_code == 200,
      "the renewed token reaches /mcp through Caddy")
program.post("/oauth/revoke", data={"token": renewed.get("refresh_token", ""), "client_id": PAN})
check(mcp(outside, renewed.get("access_token", "")).status_code == 401,
      "once revoked, it is refused")
ended = [g for g in hub.get("/api/access").json()["ended"] if g["client_id"] == PAN]
seen_from = ended[0]["last_address"] if ended else None
check(bool(seen_from) and seen_from != os.environ["PROXY_ADDRESS"],
      "with Caddy trusted and sending the secret, the grant was last used from the program")
print("done", flush=True)
'
}

docker volume create "$proxied_volume" >/dev/null
if ! docker image inspect "$CADDY_IMAGE" >/dev/null 2>&1; then
    caddy_pulled=yes
    docker pull --quiet "$CADDY_IMAGE" >/dev/null
fi
# Started first, so that its address can be named as the hub's trusted proxy; it looks the hub up
# by name only when a request comes.
docker run -d --name "$proxy" --network "$network" --network-alias panoptes.example.test \
    "$CADDY_IMAGE" caddy reverse-proxy --from panoptes.example.test --to "$proxied:7268" \
    --header-up "X-Panoptes-Proxy-Secret: $PROXY_SECRET" --internal-certs --disable-redirects \
    >/dev/null
proxy_address=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$network\").IPAddress}}" "$proxy")
docker run -d --name "$proxied" ${platform:+--platform="$platform"} "${compose_style[@]}" \
    --network "$network" -e PANOPTES_DOCKER_HOST=none -e PANOPTES_PUBLIC_PORT=7268 \
    -e PANOPTES_PUBLIC_URL=https://panoptes.example.test \
    -e PANOPTES_TRUSTED_PROXIES="$proxy_address" -e PANOPTES_PROXY_SECRET="$PROXY_SECRET" \
    -e PANOPTES_PROXY_USER_HEADER=Remote-User -v "$proxied_volume:/data" "$image" >/dev/null
wait_healthy "$proxied"
proxied_code=$(docker logs "$proxied" 2>&1 | sed -n 's/.*enter the setup code \(.*\)\.$/\1/p' | tail -1)
checked=$(proxied_checks "$proxied_code" "$proxy_address" 2>&1 || true)
# The program prints "done" last, so that one stopped part-way is a failure, not fewer checks.
if [ "$(echo "$checked" | tail -1)" != done ]; then
    fail "the checks through Caddy did not all run: $(echo "$checked" | tail -5)"
fi
while IFS= read -r line; do
    case "$line" in
        done) ;;
        "ok "*) pass "${line#ok }" ;;
        "fail "*) fail "${line#fail }" ;;
        *) if [ -n "$line" ]; then fail "through Caddy: $line"; fi ;;
    esac
done <<EOF_CHECKS
$checked
EOF_CHECKS

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed" >&2
    exit 1
fi
