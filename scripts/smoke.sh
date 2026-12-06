#!/usr/bin/env bash
# Runs a built Panoptes image the way users are told to run it (read-only root, no
# capabilities, one data volume, or root with only the two capabilities that switch user) and
# checks it. Works on macOS's bash 3.2 and on Linux.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "usage: $0 <image> [platform]" >&2
    exit 2
fi

image=$1
platform=${2:-}

# How many times slower than a native run to expect. An emulated platform needs several times
# longer to start and to answer, so this scales the script's waits and time-outs. The image's own
# health check keeps the timeout it ships with. Native runs keep every default.
slowdown=${SMOKE_SLOWDOWN:-1}
health_wait=$((60 * slowdown))
exit_wait=$((30 * slowdown))
request_timeout=$((5 * slowdown))
# Under emulation Docker also counts QEMU's translated code against the container, about 50 MiB
# beyond what the agent uses natively, so an emulated run is held to twice the native ceiling.
memory_limit=80
if [ "$slowdown" -gt 1 ]; then
    memory_limit=160
fi

# Unique per run, so two runs on one Docker host cannot remove each other's containers.
run_id="panoptes-smoke-$$-$(date +%s)-${RANDOM}"
hub="${run_id}-hub"
public_hub="${run_id}-public"
public_volume="${run_id}-public-data"
readonly_data="${run_id}-ro"
empty_setting="${run_id}-empty"
as_root="${run_id}-root"
volume="${run_id}-data"
root_volume="${run_id}-root-data"
# A Compose project of its own, so that its container, volume and network go with it.
agent_project="${run_id}-agent"
agent_dir=
failures=0

cleanup() {
    docker rm -f -v "$hub" "$public_hub" "$readonly_data" "$empty_setting" "$as_root" >/dev/null 2>&1 || true
    docker volume rm -f "$volume" "$root_volume" "$public_volume" >/dev/null 2>&1 || true
    if [ -n "$agent_dir" ]; then
        docker compose -p "$agent_project" -f "$agent_dir/compose.yaml" -f "$agent_dir/local.yaml" \
            down -v --timeout 5 >/dev/null 2>&1 || true
        rm -rf "$agent_dir"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

pass() { echo "ok: $1"; }
# The results of the image's own health check, which say why Docker thinks it failed.
health_log() {
    echo "health of $1:" >&2
    docker inspect -f '{{json .State.Health}}' "$1" >&2 || true
}
fail() {
    echo "FAIL: $1"
    failures=$((failures + 1))
}

hardening=(--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges)

if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "FAIL: no such image: $image" >&2
    exit 1
fi

# 1. Starts under the documented restrictions and becomes healthy.
docker volume create "$volume" >/dev/null
docker run -d --name "$hub" ${platform:+--platform="$platform"} "${hardening[@]}" \
    -v "$volume:/data" -p 127.0.0.1::7266 "$image" >/dev/null

status=starting
for _ in $(seq 1 "$health_wait"); do
    status=$(docker inspect -f '{{.State.Health.Status}}' "$hub" 2>/dev/null || echo gone)
    if [ "$status" = healthy ] || [ "$(docker inspect -f '{{.State.Running}}' "$hub")" != true ]; then
        break
    fi
    sleep 1
done
if [ "$status" = healthy ]; then
    pass "container became healthy"
elif [ "$(docker inspect -f '{{.State.Running}}' "$hub" 2>/dev/null || echo false)" != true ]; then
    fail "container exited with code $(docker inspect -f '{{.State.ExitCode}}' "$hub" 2>/dev/null || echo unknown) before it became healthy"
    docker logs --tail 40 "$hub" >&2 || true
else
    fail "container is '$status', not healthy within $health_wait s"
    docker logs --tail 40 "$hub" >&2 || true
    health_log "$hub"
fi

port=$(docker port "$hub" 7266/tcp 2>/dev/null | sed -n '1s/.*://p' || true)
base="http://127.0.0.1:${port}"

# 2. Health endpoint.
body=$(curl -s --max-time "$request_timeout" "$base/api/health" || true)
if echo "$body" | grep -q '"status":"ok"'; then
    pass "/api/health reports status ok"
else
    fail "/api/health did not report \"status\":\"ok\", got: $body"
fi

# 3. The web app is served.
page=$(curl -s --max-time "$request_timeout" "$base/" || true)
if echo "$page" | grep -q '<title>Panoptes</title>'; then
    pass "/ serves the web app"
else
    fail "/ did not contain <title>Panoptes</title>"
fi

# 4. Without a session, an API path other than the public ones is a JSON 401, whether or not it
# exists, never the single-page app's HTML.
reply=$(curl -s --max-time "$request_timeout" -o /dev/null -w '%{http_code} %{content_type}' "$base/api/nope" || true)
if [ "${reply%% *}" = 401 ] && echo "$reply" | grep -qi 'json'; then
    pass "/api/nope is a JSON 401 without a session"
else
    fail "/api/nope should be a JSON 401 without a session, got: $reply"
fi

# 5. Reading the settings needs a session as much as any other route: a JSON 401 without one.
reply=$(curl -s --max-time "$request_timeout" -o /dev/null -w '%{http_code} %{content_type}' "$base/api/settings/pipeline" || true)
if [ "${reply%% *}" = 401 ] && echo "$reply" | grep -qi 'json'; then
    pass "/api/settings/pipeline is a JSON 401 without a session"
else
    fail "/api/settings/pipeline should be a JSON 401 without a session, got: $reply"
fi

# 6. A program's path asks for a bearer token, never the web app's page nor a session.
headers=$(curl -s --max-time "$request_timeout" -o /dev/null -D - -X POST \
    -H 'Content-Type: application/json' -d '{}' "$base/mcp" || true)
if echo "$headers" | head -n 1 | grep -q ' 401' \
    && echo "$headers" | grep -qi '^content-type:.*json' \
    && echo "$headers" | grep -qi '^www-authenticate: *Bearer'; then
    pass "/mcp is a JSON 401 asking for a bearer token without one"
else
    fail "/mcp should be a JSON 401 with WWW-Authenticate: Bearer without a token, got: $headers"
fi

# 6b. A second hub, with the public listener open beside its own port as for a reverse proxy that
# publishes it, becomes healthy; the public listener serves the resource's document, naming its
# configured address, and the 401 from its /mcp points at it; the web app and its interface are
# not found there.
public_url=https://panoptes.example.test
docker volume create "$public_volume" >/dev/null
docker run -d --name "$public_hub" ${platform:+--platform="$platform"} "${hardening[@]}" \
    -e PANOPTES_PUBLIC_PORT=7268 -e "PANOPTES_PUBLIC_URL=$public_url" \
    -v "$public_volume:/data" -p 127.0.0.1::7266 -p 127.0.0.1::7268 "$image" >/dev/null || true
status=starting
for _ in $(seq 1 "$health_wait"); do
    status=$(docker inspect -f '{{.State.Health.Status}}' "$public_hub" 2>/dev/null || echo gone)
    if [ "$status" = healthy ] || [ "$(docker inspect -f '{{.State.Running}}' "$public_hub" 2>/dev/null || echo false)" != true ]; then
        break
    fi
    sleep 1
done
if [ "$status" = healthy ]; then
    pass "with the public listener open, the hub became healthy"
else
    fail "with the public listener open, the hub is '$status', not healthy"
    docker logs --tail 40 "$public_hub" >&2 || true
fi
port_of_public_hub=$(docker port "$public_hub" 7266/tcp 2>/dev/null | sed -n '1s/.*://p' || true)
public_port=$(docker port "$public_hub" 7268/tcp 2>/dev/null | sed -n '1s/.*://p' || true)
public_base="http://127.0.0.1:${public_port}"
document=$(curl -s --max-time "$request_timeout" "$public_base/.well-known/oauth-protected-resource/mcp" || true)
if echo "$document" | grep -q "\"resource\":\"$public_url/mcp\""; then
    pass "the public listener serves the resource's document for $public_url/mcp"
else
    fail "the public listener's resource document should name $public_url/mcp, got: $document"
fi
headers=$(curl -s --max-time "$request_timeout" -o /dev/null -D - -X POST \
    -H 'Content-Type: application/json' -d '{}' "$public_base/mcp" || true)
if echo "$headers" | head -n 1 | grep -q ' 401' \
    && echo "$headers" | grep -qi "^www-authenticate: *Bearer resource_metadata=\"$public_url/.well-known/oauth-protected-resource/mcp\""; then
    pass "the public listener's /mcp is a 401 naming its resource document"
else
    fail "the public listener's /mcp should be a 401 naming its resource document, got: $headers"
fi
codes=""
for path in / /settings /api/health /api/dashboard; do
    codes="$codes $(curl -s --max-time "$request_timeout" -o /dev/null -w '%{http_code}' "$public_base$path" || true)"
done
if [ "$codes" = " 404 404 404 404" ]; then
    pass "the public listener does not serve the web app or its interface"
else
    fail "/, /settings, /api/health and /api/dashboard on the public listener should be 404, got:$codes"
fi
reply=$(curl -s --max-time "$request_timeout" -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port_of_public_hub}/.well-known/oauth-protected-resource/mcp" || true)
if [ "$reply" = 404 ]; then
    pass "the hub's own port offers no OAuth without PANOPTES_LAN_URL"
else
    fail "the hub's own port should answer 404 for the resource document without PANOPTES_LAN_URL, got: $reply"
fi

# 7. Runs as the unprivileged user.
uid=$(docker exec "$hub" id -u 2>&1 || true)
if [ "$uid" = 10001 ]; then
    pass "runs as uid 10001"
else
    fail "uid should be 10001, got: $uid"
fi

# 8. The installed package reports its version.
version=$(docker exec "$hub" panoptes version 2>&1 || true)
if echo "$version" | grep -Eq '^[0-9]+\.[0-9]+'; then
    pass "panoptes version prints $version"
else
    fail "panoptes version printed: $version"
fi

# 8b. Stopped as Docker stops it, with both listeners open, the hub closes them in turn and exits
# 0 without a traceback.
docker stop -t "$exit_wait" "$public_hub" >/dev/null 2>&1 || true
code=$(docker inspect -f '{{if .State.Running}}running{{else}}{{.State.ExitCode}}{{end}}' "$public_hub" 2>/dev/null || echo unknown)
logs=$(docker logs "$public_hub" 2>&1 || true)
if [ "$code" = 0 ] && ! echo "$logs" | grep -q Traceback; then
    pass "stopped with the public listener open, the hub exits 0"
else
    fail "stopped with the public listener open, the hub should exit 0 without a traceback, got exit code $code"
    docker logs --tail 40 "$public_hub" >&2 || true
fi

# 9. An unwritable data directory is a plain error and exit code 1, not a traceback. It runs
# detached and is polled for a bounded time, so that an image which ignores the problem and keeps
# serving fails the check instead of hanging the script.
# Every Docker command here may fail without stopping the script, so a FAIL line always says why.
docker run -d --name "$readonly_data" ${platform:+--platform="$platform"} "${hardening[@]}" \
    --tmpfs /data:ro "$image" >/dev/null || true
for _ in $(seq 1 "$exit_wait"); do
    if [ "$(docker inspect -f '{{.State.Running}}' "$readonly_data" 2>/dev/null || echo false)" != true ]; then
        break
    fi
    sleep 1
done
code=$(docker inspect -f '{{if .State.Running}}running{{else}}{{.State.ExitCode}}{{end}}' "$readonly_data" 2>/dev/null || echo "unknown (no container)")
errors=$(docker logs "$readonly_data" 2>&1 >/dev/null || true)
if [ "$code" = running ]; then
    fail "the hub started on an unwritable /data and was still running after $exit_wait s, when it should have exited with code 1"
    docker logs --tail 40 "$readonly_data" >&2 || true
elif [ "$code" = 1 ] && echo "$errors" | grep -q 'is not writable' && ! echo "$errors" | grep -q Traceback; then
    pass "unwritable /data exits 1 with a plain message"
else
    fail "unwritable /data should exit 1 saying 'is not writable', got exit code $code: $errors"
    docker logs --tail 40 "$readonly_data" >&2 || true
fi

# 10. An empty setting is a plain error and exit code 1, not a hub serving the wrong directory.
# It gets the writable data volume, so that nothing else stops it, and runs detached, so that an
# image which ignores the setting and keeps serving fails the check instead of hanging the script.
docker run -d --name "$empty_setting" ${platform:+--platform="$platform"} "${hardening[@]}" \
    -v "$volume:/data" -e PANOPTES_WEB_DIR= "$image" >/dev/null || true
for _ in $(seq 1 "$health_wait"); do
    if [ "$(docker inspect -f '{{.State.Running}}' "$empty_setting" 2>/dev/null || echo false)" != true ]; then
        break
    fi
    sleep 1
done
code=$(docker inspect -f '{{if .State.Running}}running{{else}}{{.State.ExitCode}}{{end}}' "$empty_setting" 2>/dev/null || echo "unknown (no container)")
errors=$(docker logs "$empty_setting" 2>&1 || true)
if [ "$code" = running ]; then
    fail "with an empty PANOPTES_WEB_DIR the hub was still running after $health_wait s, when it should have exited with code 1"
    docker logs --tail 40 "$empty_setting" >&2 || true
elif [ "$code" = 1 ] && echo "$errors" | grep -q 'PANOPTES_WEB_DIR' && ! echo "$errors" | grep -q Traceback; then
    pass "empty PANOPTES_WEB_DIR exits 1 with a plain message"
else
    fail "empty PANOPTES_WEB_DIR should exit 1 naming the variable, got exit $code: $errors"
fi

# 11. Started as the Compose example starts it (root, with only the SETGID and SETUID capabilities,
# here without the Docker socket), the hub switches to uid 10001 and serves. Read from the hub's own
# process, since a command run with docker exec starts as the container's user, root.
docker volume create "$root_volume" >/dev/null
docker run -d --name "$as_root" ${platform:+--platform="$platform"} "${hardening[@]}" \
    --user root --cap-add SETGID --cap-add SETUID -v "$root_volume:/data" "$image" >/dev/null
status=starting
for _ in $(seq 1 "$health_wait"); do
    status=$(docker inspect -f '{{.State.Health.Status}}' "$as_root" 2>/dev/null || echo gone)
    if [ "$status" = healthy ] || [ "$(docker inspect -f '{{.State.Running}}' "$as_root" 2>/dev/null || echo false)" != true ]; then
        break
    fi
    sleep 1
done
uids=$(docker exec "$as_root" sh -c 'grep "^Uid:" /proc/1/status' 2>&1 || true)
if [ "$status" = healthy ] && [ "$(echo "$uids" | awk '{print $2 $3 $4 $5}')" = 10001100011000110001 ]; then
    pass "started as root with SETGID and SETUID, the hub runs as uid 10001"
else
    fail "started as root, the hub should be healthy as uid 10001, got '$status' and: $uids"
    docker logs --tail 40 "$as_root" >&2 || true
    health_log "$as_root"
fi

# 12. The agent, started from the very snippet the hub gives the owner, with a token made as the hub
# makes one and this machine's Docker socket. Only the published port is changed, to an unused one
# on the loopback address, so that the run neither collides with nor exposes anything.
# The snippet names the image by the reference it was built with, so that reference must be the
# tag under test: otherwise the owner's agent host would look for an image that is not there.
if docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$image" 2>/dev/null \
    | grep -qxF "PANOPTES_IMAGE=$image"; then
    pass "the image names itself as $image in an agent's snippet"
else
    fail "the image's PANOPTES_IMAGE is not $image; build it with --build-arg IMAGE=$image (make image IMAGE=$image)"
fi
agent_dir=$(mktemp -d "${TMPDIR:-/tmp}/panoptes-smoke-agent.XXXXXX")
token=$(docker run --rm ${platform:+--platform="$platform"} --entrypoint python3 "$image" \
    -c 'import secrets; print(secrets.token_urlsafe(32))')
docker run --rm ${platform:+--platform="$platform"} --entrypoint python3 \
    -e TOKEN="$token" "$image" -c '
import os
from panoptes.agent.snippet import agent_snippet
from panoptes.config import Settings
print(agent_snippet("smoke", 7267, os.environ["TOKEN"], Settings().image), end="")' \
    >"$agent_dir/compose.yaml"
cat >"$agent_dir/local.yaml" <<'LOCAL'
services:
  panoptes-agent:
    ports: !override
      - "127.0.0.1::7267"
LOCAL
agent_compose() {
    DOCKER_DEFAULT_PLATFORM=$platform docker compose -p "$agent_project" \
        -f "$agent_dir/compose.yaml" -f "$agent_dir/local.yaml" "$@"
}
agent_compose up -d --quiet-pull >/dev/null 2>&1 || fail "docker compose up refused the agent's snippet"
agent=$(agent_compose ps -q panoptes-agent 2>/dev/null || true)

logged=
for _ in $(seq 1 "$health_wait"); do
    logged=$(docker logs "$agent" 2>&1 || true)
    if echo "$logged" | grep -q 'Fingerprint: ' \
        || [ "$(docker inspect -f '{{.State.Running}}' "$agent" 2>/dev/null || echo false)" != true ]; then
        break
    fi
    sleep 1
done
if echo "$logged" | grep -Eq 'Fingerprint: SHA256(:[0-9A-F]{2}){32}$'; then
    pass "the agent logs its certificate's fingerprint"
else
    fail "the agent should log 'Fingerprint: SHA256:' and 32 hex pairs, got: $logged"
fi

uids=$(docker exec "$agent" sh -c 'grep "^Uid:" /proc/1/status' 2>&1 || true)
if [ "$(echo "$uids" | awk '{print $2 $3 $4 $5}')" = 10001100011000110001 ]; then
    pass "started as root, as its snippet starts it, the agent runs as uid 10001"
else
    fail "the agent should run as uid 10001, got: $uids"
fi

if checked=$(docker exec "$agent" panoptes healthcheck agent 2>&1); then
    pass "panoptes healthcheck agent passes inside the agent"
else
    fail "panoptes healthcheck agent failed: $checked"
fi

agent_port=$(agent_compose port panoptes-agent 7267 2>/dev/null | sed -n '1s/.*://p' || true)
agent_base="https://127.0.0.1:${agent_port}"
# The certificate is the agent's own, which only a hub that pinned it trusts.
agent_curl() { curl -sk --max-time "$request_timeout" "$@"; }

code=$(agent_curl -o /dev/null -w '%{http_code}' "$agent_base/panoptes/hello" || true)
if [ "$code" = 401 ]; then
    pass "the agent answers 401 without a token"
else
    fail "the agent should answer 401 without a token, got: $code"
fi

body=$(agent_curl -H "Authorization: Bearer $token" "$agent_base/panoptes/hello" || true)
if echo "$body" | grep -Eq '"protocol": ?1[,}]'; then
    pass "hello with the token reports protocol 1"
else
    fail "hello with the token should report protocol 1, got: $body"
fi

body=$(agent_curl -H "Authorization: Bearer $token" "$agent_base/containers/json?all=1" || true)
if echo "$body" | grep -q "$agent_project"; then
    pass "the agent relays the container list from this machine's Docker"
else
    fail "the container list through the agent should name the agent's own container, got: $body"
fi

# A path that is no read the agent relays is unknown to it; an allowed path by another method is
# refused by method. Neither reaches Docker.
code=$(agent_curl -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $token" \
    "$agent_base/containers/x/start" || true)
method=$(agent_curl -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $token" \
    "$agent_base/containers/json" || true)
if [ "$code" = 404 ] && [ "$method" = 405 ]; then
    pass "POST /containers/x/start is 404 and POST /containers/json is 405"
else
    fail "POST /containers/x/start should be 404 and POST /containers/json 405, got: $code and $method"
fi

files=$(docker exec "$agent" sh -c 'cd /data && stat -c "%n %a" *' 2>&1 || true)
if [ "$files" = "$(printf 'agent.crt 644\nagent.key 600')" ]; then
    pass "/data holds only the agent's certificate and its key, readable by the agent alone"
else
    fail "/data should hold agent.crt (644) and agent.key (600) only, got: $files"
fi

# Memory once it has started and answered, as Docker counts it for the container.
sleep 2
usage=$(docker stats --no-stream --format '{{.MemUsage}}' "$agent" 2>/dev/null || true)
mib=$(echo "${usage%% /*}" | awk '
    /GiB$/ { printf "%.1f", $0 * 1024; next }
    /MiB$/ { printf "%.1f", $0 + 0; next }
    /KiB$/ { printf "%.1f", $0 / 1024; next }
    /B$/   { printf "%.1f", $0 / 1048576; next }')
if [ -n "$mib" ] && awk -v m="$mib" -v limit="$memory_limit" 'BEGIN { exit !(m <= limit) }'; then
    pass "the agent's idle memory is $mib MiB, within $memory_limit MiB"
else
    fail "the agent's idle memory should be at most $memory_limit MiB, got: ${usage:-nothing}"
fi

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed" >&2
    exit 1
fi
