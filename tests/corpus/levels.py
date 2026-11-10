"""Synthetic log lines and the level each should be detected at.

Every line is invented, in the style of the software named in its section. Hosts, names and
numbers are made up; add lines the same way and never paste one from a real system.
"""

from panoptes.pipeline.types import Level

DBG, INF, WRN, ERR, CRT = Level.DEBUG, Level.INFO, Level.WARNING, Level.ERROR, Level.CRITICAL

# 114 characters ending in a space, so a word after it starts at character 114.
_PADDING = "lorem " * 19

CASES: list[tuple[str, Level | None]] = [
    # --- JSON objects ---------------------------------------------------------------------
    ('{"level":"warn","msg":"disk at 91%"}', WRN),
    ('{"level":50,"msg":"boom"}', ERR),  # pino numeric
    ('{"level":"INFO","time":1767323045123,"msg":"listening","port":8080}', INF),
    ('{"lvl":"debug","t":"cache miss","key":"user:42"}', DBG),
    ('{"severity":"CRITICAL","message":"ledger write failed"}', CRT),
    ('{"levelname":"ERROR","name":"sqlalchemy.pool","message":"QueuePool limit reached"}', ERR),
    ('{"@timestamp":"2026-01-02T03:04:05Z","log.level":"warn","message":"retrying in 5s"}', WRN),
    ('{"@timestamp":"2026-01-02T03:04:05Z","log":{"level":"error"},"message":"no route"}', ERR),
    ('{"level":10,"msg":"tick"}', DBG),
    ('{"level":20,"msg":"cache miss"}', DBG),
    ('{"level":30,"msg":"listening"}', INF),
    ('{"level":40,"msg":"slow response"}', WRN),
    ('{"level":60,"msg":"out of memory"}', CRT),
    ('{"level":"trace","msg":"entering handler"}', DBG),
    ('{"level":"notice","msg":"certificate renewed"}', INF),
    ('{"level":"fatal","msg":"cannot bind port"}', CRT),
    ('{"level":"  Warning ","msg":"padded and mixed case"}', WRN),
    # Several level keys: the order of the brief decides, `level` first.
    ('{"severity":"ERROR","level":"info","msg":"two keys"}', INF),
    ('{"severity":"ERROR","msg":"only severity"}', ERR),
    # A level key whose value means nothing falls through to the next key.
    ('{"level":"verbose","severity":"WARNING","msg":"x"}', WRN),
    # Numeric levels outside 10 to 60 in tens are not levels.
    ('{"level":35,"msg":"between two levels"}', None),
    ('{"level":70,"msg":"too high"}', None),
    ('{"level":0,"msg":"zero"}', None),
    ('{"level":-10,"msg":"negative"}', None),
    ('{"level":50.0,"msg":"a float is not a pino level"}', None),
    ('{"level":"50","msg":"a string of digits is not a pino level"}', None),
    ('{"level":true,"msg":"a boolean is not a level"}', None),
    ('{"level":null,"msg":"null"}', None),
    ('{"level":"","msg":"empty"}', None),
    ('{"level":"verbose","msg":"an unknown name"}', None),
    ('{"level":{"name":"error"},"msg":"an object is not a name"}', None),
    # The JSON level beats any text in the message.
    ('{"level":"info","msg":"ERROR: upstream said no"}', INF),
    ('{"level":"error","msg":"INFO: all fine"}', ERR),
    # Not an object, or not JSON at all: the JSON rule does not apply.
    ('["ERROR","not an object"]', None),
    ('{"level":"error","msg":"cut off by the line limit and never clo', None),
    ('{"msg":"no level here","retries":3}', None),
    ('{"level":"error"} trailing text', None),
    # --- logfmt ---------------------------------------------------------------------------
    ('ts=2026-01-02T03:04:05Z level=error msg="x"', ERR),
    ('time=2026-01-02T03:04:05.000Z level=WARN msg="slow query" duration=2.4s', WRN),
    ("ts=2026-01-02T03:04:05Z lvl=info caller=main.go:42 msg=started", INF),
    ('level=debug msg="cache miss"', DBG),
    ('level="error" msg="quoted value"', ERR),
    ("ts=2026-01-02T03:04:05Z level=critical msg=boom", CRT),
    ("level=fatal msg=boom", CRT),
    ("level=notice msg=rotated", INF),
    # `level=` inside a quoted value belongs to the message, not to the line.
    ('ts=2026-01-02T03:04:05Z msg="retry level=error ignored" level=info', INF),
    ('msg="saw level=error in a payload" component=api', None),
    ('msg="escaped \\" quote level=error" level=warn', WRN),
    # The key must be exactly `level` or `lvl`.
    ("GET /errors/list?level=info 200 12ms", None),
    ("sublevel=error msg=x", None),
    ("loglevel=error msg=x", None),
    ("level=verbose msg=x", None),
    ("level= msg=empty", None),
    # logfmt is checked before the text markers.
    ('level=info msg="ERROR: x"', INF),
    ("ERROR component=api level=info", INF),  # logfmt is read before an upper-case word
    # --- syslog and journal priorities ---------------------------------------------------
    ("<3>kernel: Out of memory: Killed process 4242", ERR),
    ("<4>kernel: nf_conntrack: table full, dropping packet", WRN),
    ("<6>systemd[1]: Started Daily apt download activities.", INF),
    ("<7>kernel: usb 1-1: new high-speed USB device number 4", DBG),
    ("<5>sshd[812]: Server listening on 0.0.0.0 port 22.", INF),
    ("<2>kernel: Kernel panic - not syncing: Fatal exception", CRT),
    ("<1>kernel: Hardware error detected", CRT),
    ("<0>kernel: system is unusable", CRT),
    ("<27>dockerd[311]: failed to open stream", ERR),  # facility 3, severity 3
    ("<30>dockerd[311]: container started", INF),  # facility 3, severity 6
    ("<191>app: debug output", DBG),  # the highest valid priority
    ("<192>app: not a valid priority", None),
    ("<999>kernel: not a priority", None),
    ("<3 >kernel: space inside the brackets", None),
    ("<>kernel: nothing inside", None),
    ("<a>kernel: letters", None),
    ("see <3>kernel: not at the start", None),
    (" <3>kernel: indented, so not a prefix", None),
    # --- upper-case words in the first 120 characters -------------------------------------
    (
        "2026-01-02 03:04:05.123 ERROR (MainThread) [homeassistant.core] Error doing job",
        ERR,
    ),
    (
        "2026-01-02 03:04:05.123 WARNING (SyncWorker_3) [homeassistant.loader] We found a "
        "custom integration that has not been tested",
        WRN,
    ),
    ("2026-01-02 03:04:05.123 INFO (MainThread) [homeassistant.bootstrap] Home Assistant", INF),
    ("INFO: 3 retries, last error: none", INF),  # first match wins
    ('INFO:     172.18.0.4:51234 - "GET /api/health HTTP/1.1" 200 OK', INF),
    ("WARNING:root:cache is cold", WRN),
    ("2026-01-02 03:04:05.678 UTC [31] FATAL:  the database system is shutting down", CRT),
    ('ERROR:  duplicate key value violates unique constraint "readings_pkey"', ERR),
    ("2026-01-02 03:04:05,123 | ERROR | worker-3 | queue stalled", ERR),
    ("2026-01-02 03:04:05.123 [main] ERROR com.example.billing.Invoicer - failed", ERR),
    ("1:M 02 Jan 2026 03:04:05.123 # WARNING overcommit_memory is set to 0!", WRN),
    ("2026/01/02 03:04:05 DEBUG cache hit ratio 0.93", DBG),
    ("[03:04:05.123] TRACE (42): socket opened", DBG),
    ("NOTICE: connection from 10.0.0.9 accepted", INF),
    ("PANIC: could not write to file", CRT),
    ("ALERT: temperature sensor offline", CRT),
    ("EMERG: power supply failed", CRT),
    ("CRIT: fan stopped", CRT),
    ("ERR: unit entered failed state", ERR),
    ("WARN retry 2 of 5", WRN),
    ("[WARN] disk almost full", WRN),
    ("(ERROR) handler failed", ERR),
    ("<ERROR> handler failed", ERR),
    ("2026-01-02T03:04:05Z|INFO|scheduler|tick", INF),
    ("ERROR", ERR),
    ("ERROR.", None),
    # Part of a longer word, a path, a code or a quoted value is not a level.
    ("Processed 0 errors, 0 warnings", None),
    ('user "ERRORMAN" logged in', None),
    ("ERRORS: 3 found", None),
    ("WARNINGS: 2 found", None),
    ("INFORMATION requested by 10.0.0.9", None),
    ("DEBUGGING enabled for module net", None),
    ("ERROR_CODE=5 returned by the driver", None),
    ("ERR_CONNECTION_REFUSED while loading the page", None),
    ("NO_ERROR received from the peer", None),
    ("status=ERROR reason=timeout", None),
    ('status "ERROR" reported', None),
    ("opened /var/log/ERROR.log for writing", None),
    (
        '10.0.0.5 - - [02/Jan/2026:03:04:05 +0000] "GET /ERROR HTTP/1.1" 404 153 "-" "curl/8.5.0"',
        None,
    ),
    ("Disk-ERROR counters reset", None),
    ("sensor.ERROR is unavailable", None),
    # The first 120 characters only, and the whole word within them.
    (_PADDING + "ERROR ends at 119", ERR),
    (_PADDING + " ERROR ends at exactly 120", ERR),
    (_PADDING + "  ERROR ends at 121", None),
    ("x" * 200 + " ERROR far away", None),
    # --- lower-case words ------------------------------------------------------------------
    ("error: connection refused", ERR),
    ("warn: low battery on sensor 12", WRN),
    ("info: server started on :3000", INF),
    ("panic: runtime error: index out of range [3] with length 3", CRT),
    ("fatal: unable to access the repository", CRT),
    ("[2026-01-02 03:04:05] [warning] upstream timed out", WRN),
    ("2026/01/02 03:04:05 [error] 29#29: *7 connect() failed (111: Connection refused)", ERR),
    ("2026/01/02 03:04:05 [crit] 29#29: *9 SSL_do_handshake() failed", CRT),
    ("2026/01/02 03:04:05 [emerg] 1#1: bind() to 0.0.0.0:80 failed", CRT),
    ("2026/01/02 03:04:05 [alert] 1#1: worker process exited", CRT),
    ("2026/01/02 03:04:05 [notice] 1#1: signal 17 (SIGCHLD) received", INF),
    ("2026/01/02 03:04:05 [info] 29#29: *7 client closed connection", INF),
    ("2026/01/02 03:04:05 [debug] 29#29: epoll add event", DBG),
    ("[2026-01-02 03:04:05] error: z2m: Failed to ping 'hall_lamp' (attempt 1/1)", ERR),
    ("[2026-01-02 03:04:05] warn: z2m: Device 'hall_lamp' left the network", WRN),
    # A bracketed word is a level in any case, as in MySQL and Windows style logs.
    (
        "2026-01-02T03:04:05.123456Z 0 [Warning] [MY-010068] [Server] CA certificate expires",
        WRN,
    ),
    ("2026-01-02T03:04:05.123456Z 0 [Error] [MY-010119] [Server] Aborting", ERR),
    ("2026-01-02T03:04:05.123456Z 0 [Note] [MY-010931] [Server] ready for connections", None),
    ("2026-01-02T03:04:05.123456Z 0 [System] [MY-010116] [Server] starting as process 1", None),
    # Capitalised words outside brackets are not levels.
    ("Error: connection refused", None),
    ("Warning: Undefined variable $name in /app/index.php on line 3", None),
    ("Info: nothing to report", None),
    ("1767323050: Error: Address already in use", None),
    ("Error doing job: Task exception was never retrieved", None),
    # A lower-case word is a level only at the start (or after one bracketed prefix).
    ("retry failed, error: connection refused", None),
    ("2026/01/02 03:04:05 http: TLS handshake error from 10.0.0.9:51000: EOF", None),
    ("errorcode: 5", None),
    ("suberror: unknown", None),
    ("errors: 3", None),
    (" error: indented", None),
    ("error", None),
    ("see [errors] below", None),
    ("values[error] was read", None),
    ("a lone bracket [error and no end", None),
    ("x" * 130 + " [error] too late", None),
    ("the [error] flag is set", ERR),  # a bracketed word anywhere in the first 120 characters
    # --- nothing to detect ------------------------------------------------------------------
    ("", None),
    ("   ", None),
    ("Traceback (most recent call last):", None),
    ('  File "/app/sync.py", line 3, in fetch', None),
    ("ValueError: bad value 17", None),
    ("Caused by: java.net.ConnectException: Connection refused", None),
    ("\tat com.example.Main.run(Main.java:42)", None),
    ('Exception in thread "main" java.lang.IllegalStateException: no config', None),
    ("Out of memory: Killed process 4242 (node) total-vm:2457856kB", None),
    ("[  123.456789] oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/", None),
    ("1767323045: New connection from 10.0.0.7:52311 on port 1883.", None),
    ("1767323045: Client lamp-01 closed its connection.", None),
    ('10.0.0.5 - - [02/Jan/2026:03:04:05 +0000] "POST /api/errors HTTP/1.1" 500 12 "-" "-"', None),
    ("2026-01-02 03:04:05.123 UTC [31] LOG:  checkpoint complete: wrote 12 buffers", None),
]
