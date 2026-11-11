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

# Unique per run, so two runs on one Docker host cannot remove each other's containers.
run_id="panoptes-smoke-$$-$(date +%s)-${RANDOM}"
hub="${run_id}-hub"
readonly_data="${run_id}-ro"
empty_setting="${run_id}-empty"
as_root="${run_id}-root"
volume="${run_id}-data"
root_volume="${run_id}-root-data"
failures=0

cleanup() {
    docker rm -f -v "$hub" "$readonly_data" "$empty_setting" "$as_root" >/dev/null 2>&1 || true
    docker volume rm -f "$volume" "$root_volume" >/dev/null 2>&1 || true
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

# 6. Runs as the unprivileged user.
uid=$(docker exec "$hub" id -u 2>&1 || true)
if [ "$uid" = 10001 ]; then
    pass "runs as uid 10001"
else
    fail "uid should be 10001, got: $uid"
fi

# 7. The installed package reports its version.
version=$(docker exec "$hub" panoptes version 2>&1 || true)
if echo "$version" | grep -Eq '^[0-9]+\.[0-9]+'; then
    pass "panoptes version prints $version"
else
    fail "panoptes version printed: $version"
fi

# 8. An unwritable data directory is a plain error and exit code 1, not a traceback. It runs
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

# 9. An empty setting is a plain error and exit code 1, not a hub serving the wrong directory.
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

# 10. Started as the Compose example starts it (root, with only the SETGID and SETUID capabilities,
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

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed" >&2
    exit 1
fi
