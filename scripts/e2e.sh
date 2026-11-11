#!/usr/bin/env bash
# Runs a built Panoptes image against this machine's Docker the way the Compose example does, with
# a container that crashes in a loop beside it, and checks what the hub makes of it. Works on
# macOS's bash 3.2 and on Linux. It starts only containers and volumes of its own, with names
# unique to the run, and removes them however it ends.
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
# The whole script stops after this many seconds, whatever it is waiting for.
TIME_LIMIT=${E2E_TIME_LIMIT:-600}

run_id="panoptes-e2e-$$-$(date +%s)-${RANDOM}"
crasher="${run_id}-crasher"
hub="${run_id}-hub"
blind="${run_id}-blind"
volume="${run_id}-data"
blind_volume="${run_id}-blind-data"
failures=0
watchdog=
pulled=

cleanup() {
    if [ -n "$watchdog" ]; then
        kill "$watchdog" >/dev/null 2>&1 || true
    fi
    docker rm -f -v "$crasher" "$hub" "$blind" >/dev/null 2>&1 || true
    docker volume rm -f "$volume" "$blind_volume" >/dev/null 2>&1 || true
    # Only an image this run pulled; one that was here before stays.
    if [ -n "$pulled" ]; then
        docker image rm "$CRASHER_IMAGE" >/dev/null 2>&1 || true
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
        if output=$(docker exec "$hub" panoptes run-once 2>&1); then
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

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed" >&2
    exit 1
fi
