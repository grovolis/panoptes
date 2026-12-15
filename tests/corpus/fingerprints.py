"""Synthetic log events grouped by the problem they report.

Every line in a group is the same problem with different identifiers (times, ports, ids, counts,
names the template masks), so they must share one template. No two groups are the same problem,
and several are near misses that differ in one meaningful word. Everything is invented, in the
style of the software named in its section: hosts are `example.com`, addresses come from the
documentation ranges. Add groups the same way and never paste a line from a real system.

An event of several lines is one string joined with newlines. The tests feed its lines through
`to_events`, so each must come out as the one event the pipeline would make of it; a trace that
the pipeline would split belongs in the groups as the lines it splits into.
"""

# A log line is one line, however long, and splitting it would change what is tested.
# ruff: noqa: E501

GROUPS: list[list[str]] = [
    # --- reverse proxy ---------------------------------------------------------------------
    [
        '2026/01/02 03:04:05 [error] 31#31: *4412 upstream timed out (110: Operation timed out) while reading response header from upstream, client: 192.0.2.14, server: example.com, request: "GET /api/items/17 HTTP/1.1", upstream: "http://203.0.113.5:8080/api/items/17", host: "example.com"',
        '2026/01/02 03:09:51 [error] 31#31: *4980 upstream timed out (110: Operation timed out) while reading response header from upstream, client: 192.0.2.201, server: example.com, request: "GET /api/items/9031?page=2 HTTP/1.1", upstream: "http://203.0.113.6:8080/api/items/9031?page=2", host: "example.com"',
        '2026/02/11 18:22:07 [error] 32#32: *71 upstream timed out (110: Operation timed out) while reading response header from upstream, client: 198.51.100.8, server: example.com, request: "POST /api/orders HTTP/2.0", upstream: "http://203.0.113.5:8081/api/orders", host: "example.com"',
    ],
    [
        '2026/01/02 03:04:05 [error] 31#31: *4412 connect() failed (111: Connection refused) while connecting to upstream, client: 192.0.2.14, server: example.com, request: "GET /api/items/17 HTTP/1.1", upstream: "http://203.0.113.5:8080/api/items/17", host: "example.com"',
        '2026/01/02 04:10:55 [error] 31#31: *5120 connect() failed (111: Connection refused) while connecting to upstream, client: 192.0.2.77, server: example.com, request: "GET /healthz HTTP/1.1", upstream: "http://203.0.113.9:3000/healthz", host: "example.com"',
        '2026/03/20 23:59:01 [error] 33#33: *9 connect() failed (111: Connection refused) while connecting to upstream, client: 203.0.113.5, server: example.com, request: "GET / HTTP/1.1", upstream: "http://203.0.113.5:8080/", host: "example.com"',
    ],
    [
        '2026/01/02 03:04:05 [error] 31#31: *4412 recv() failed (104: Connection reset by peer) while reading response header from upstream, client: 192.0.2.14, server: example.com, request: "GET /api/items/17 HTTP/1.1", upstream: "http://203.0.113.5:8080/api/items/17", host: "example.com"',
        '2026/01/02 06:44:12 [error] 31#31: *6003 recv() failed (104: Connection reset by peer) while reading response header from upstream, client: 192.0.2.90, server: example.com, request: "GET /api/items/88 HTTP/1.1", upstream: "http://203.0.113.6:8080/api/items/88", host: "example.com"',
        '2026/04/01 00:00:30 [error] 34#34: *2 recv() failed (104: Connection reset by peer) while reading response header from upstream, client: 198.51.100.40, server: example.com, request: "PUT /api/items/5 HTTP/1.1", upstream: "http://203.0.113.7:8080/api/items/5", host: "example.com"',
    ],
    [
        '192.0.2.14 - - [02/Jan/2026:03:04:05 +0000] "GET /api/items/17?page=2 HTTP/1.1" 502 157 "-" "curl/8.5.0"',
        '198.51.100.8 - - [02/Jan/2026:03:04:09 +0000] "GET /api/items/9031?page=7&sort=asc HTTP/1.1" 502 157 "-" "Mozilla/5.0 (X11; Linux x86_64)"',
        '203.0.113.77 - - [03/Feb/2026:11:00:00 +0100] "GET /api/items/4?token=[redacted] HTTP/1.1" 502 1043 "-" "curl/8.5.0"',
    ],
    # --- databases ---------------------------------------------------------------------------
    [
        'connection to server at "db.example.com" (192.0.2.30), port 5432 failed: Connection refused',
        'connection to server at "db.example.com" (192.0.2.31), port 5433 failed: Connection refused',
        'connection to server at "db-replica.example.com" (198.51.100.12), port 5432 failed: Connection refused',
    ],
    [
        "2026-01-02 03:04:05.123 UTC [212] FATAL:  sorry, too many clients already",
        "2026-01-02 03:04:09.998 UTC [4410] FATAL:  sorry, too many clients already",
        "2026-02-11 18:22:07.001 UTC [9] FATAL:  sorry, too many clients already",
    ],
    [
        '2026-01-02 03:04:05.123 UTC [212] FATAL:  password authentication failed for user "app_rw"',
        '2026-01-02 03:14:25.003 UTC [377] FATAL:  password authentication failed for user "app_ro"',
        '2026-01-03 00:00:00.000 UTC [8] FATAL:  password authentication failed for user "migrations"',
    ],
    [
        "2026-01-02T03:04:05.123456Z 12 [Warning] [MY-010055] [Server] IP address '192.0.2.77' could not be resolved: Name or service not known",
        "2026-01-02T05:30:00.000001Z 3041 [Warning] [MY-010055] [Server] IP address '198.51.100.9' could not be resolved: Name or service not known",
        "2026-03-05T12:00:00.5Z 8 [Warning] [MY-010056] [Server] IP address '203.0.113.200' could not be resolved: Name or service not known",
    ],
    [
        "1:M 02 Jan 2026 03:04:05.123 # Error condition on socket for SYNC: Connection refused",
        "1:M 03 Jan 2026 14:00:59.002 # Error condition on socket for SYNC: Connection refused",
        "27:M 15 Mar 2026 00:01:02.999 # Error condition on socket for SYNC: Connection refused",
    ],
    [
        "2026-01-01 00:00:00,000 ERROR sqlite3.OperationalError: database is locked",
        "2026-01-02 03:04:05,123 ERROR sqlite3.OperationalError: database is locked",
        "2026-06-30 23:59:59,999 ERROR sqlite3.OperationalError: database is locked",
    ],
    # --- MQTT --------------------------------------------------------------------------------
    [
        "1767323045: Client homeassistant-8841 has exceeded timeout, disconnecting.",
        "1767323999: Client homeassistant-9012 has exceeded timeout, disconnecting.",
        "1767400000: Client homeassistant-17 has exceeded timeout, disconnecting.",
    ],
    [
        "1767323045: Socket error on client auto-9F3B2C1D-1122-33AA-44BB-556677889900, disconnecting.",
        "1767323100: Socket error on client auto-0A1B2C3D-4455-66EE-77FF-8899AABBCCDD, disconnecting.",
        "1767329999: Socket error on client auto-12345678-9ABC-DEF0-1234-56789ABCDEF0, disconnecting.",
    ],
    [
        "2026-01-02 03:04:05,123 WARNING [paho.mqtt] Connection to 192.0.2.40:1883 lost: [Errno 104] Connection reset by peer",
        "2026-01-02 09:41:00,001 WARNING [paho.mqtt] Connection to 192.0.2.41:1884 lost: [Errno 104] Connection reset by peer",
        "2026-02-18 21:00:30,500 WARNING [paho.mqtt] Connection to 198.51.100.4:1883 lost: [Errno 54] Connection reset by peer",
    ],
    # --- Zigbee ------------------------------------------------------------------------------
    [
        "[2026-01-02 03:04:05] error: \tz2m: Failed to ping 'living_room_lamp' (attempt 2/3, Timeout - 0x00158d0001a2b3c4 timeout)",
        "[2026-01-02 03:09:15] error: \tz2m: Failed to ping 'garage_door' (attempt 3/3, Timeout - 0x00158d0002c4d5e6 timeout)",
        "[2026-02-20 10:00:00] error: \tz2m: Failed to ping 'hallway_motion' (attempt 1/3, Timeout - 0x00158d00f0e1d2c3 timeout)",
    ],
    [
        "[2026-01-02 03:04:05] warning: \tz2m: Device 'garage_sensor' has not sent any message for 3600 seconds",
        "[2026-01-02 07:30:00] warning: \tz2m: Device 'attic_sensor' has not sent any message for 7200 seconds",
        "[2026-03-01 00:00:00] warning: \tz2m: Device 'porch_sensor' has not sent any message for 86400 seconds",
    ],
    [
        "[2026-01-02 03:04:05] error: \tz2m: Adapter disconnected, stopping Zigbee2MQTT",
        "[2026-01-05 22:15:44] error: \tz2m: Adapter disconnected, stopping Zigbee2MQTT",
        "[2026-02-28 01:02:03] error: \tz2m: Adapter disconnected, stopping Zigbee2MQTT",
    ],
    [
        'Device "kitchen_motion" (0x00158d0001a2b3c4) not responding',
        'Device "bedroom_lamp" (0x00158d0009aabbcc) not responding',
        'Device "front_door" (0x00158d00deadbe01) not responding',
    ],
    # --- Home Assistant ----------------------------------------------------------------------
    [
        "2026-01-02 03:04:05.123 ERROR (MainThread) [homeassistant.config_entries] Error setting up entry Hue Bridge 192.0.2.50 for hue",
        "2026-01-02 03:04:41.777 ERROR (MainThread) [homeassistant.config_entries] Error setting up entry Hue Bridge 192.0.2.51 for hue",
        "2026-03-09 12:00:00.001 ERROR (MainThread) [homeassistant.config_entries] Error setting up entry Hue Bridge 198.51.100.20 for hue",
    ],
    [
        "2026-01-02 03:04:05.123 WARNING (MainThread) [homeassistant.components.mqtt] No ACK from MQTT server in 10 seconds (retry 3)",
        "2026-01-02 08:30:15.456 WARNING (MainThread) [homeassistant.components.mqtt] No ACK from MQTT server in 10 seconds (retry 1)",
        "2026-02-02 19:19:19.191 WARNING (MainThread) [homeassistant.components.mqtt] No ACK from MQTT server in 30 seconds (retry 12)",
    ],
    [
        "2026-01-02 03:04:05.123 WARNING (MainThread) [homeassistant.components.sensor] Platform template not ready yet: Timeout fetching data; Retrying in 15 seconds",
        "2026-01-02 11:00:05.000 WARNING (MainThread) [homeassistant.components.sensor] Platform template not ready yet: Timeout fetching data; Retrying in 60 seconds",
        "2026-04-04 04:04:04.404 WARNING (MainThread) [homeassistant.components.sensor] Platform template not ready yet: Timeout fetching data; Retrying in 240 seconds",
    ],
    # --- certificates ------------------------------------------------------------------------
    [
        "Failed to renew certificate example.com with error: too many failed authorizations (attempt 2) at 2026-01-02T03:04:05Z",
        "Failed to renew certificate example.com with error: too many failed authorizations (attempt 5) at 2026-01-03T03:04:05Z",
        "Failed to renew certificate example.com with error: too many failed authorizations (attempt 1) at 2026-05-09T21:00:00+02:00",
    ],
    [
        "x509: certificate has expired or is not yet valid: current time 2026-01-02T03:04:05Z is after 2025-12-31T23:59:59Z",
        "x509: certificate has expired or is not yet valid: current time 2026-02-14T10:00:00Z is after 2026-02-01T00:00:00Z",
        "x509: certificate has expired or is not yet valid: current time 2027-01-01T00:00:00Z is after 2026-12-31T12:30:00Z",
    ],
    [
        'x509: certificate signed by unknown authority (possibly because of "x509: invalid signature" while verifying 192.0.2.60:8443)',
        'x509: certificate signed by unknown authority (possibly because of "x509: invalid signature" while verifying 192.0.2.61:8444)',
        'x509: certificate signed by unknown authority (possibly because of "x509: invalid signature" while verifying 198.51.100.7:443)',
    ],
    [
        "http: TLS handshake error from 192.0.2.88:51522: remote error: tls: bad certificate",
        "http: TLS handshake error from 198.51.100.3:40001: remote error: tls: bad certificate",
        "http: TLS handshake error from [2001:db8::17]:51999: remote error: tls: bad certificate",
    ],
    [
        "http: TLS handshake error from 192.0.2.88:51522: EOF",
        "http: TLS handshake error from 198.51.100.3:40001: EOF",
        "http: TLS handshake error from [2001:db8::17]:51999: EOF",
    ],
    # --- disk and memory ---------------------------------------------------------------------
    [
        "2026-01-01T00:00:00Z write /var/lib/app/data.db: no space left on device",
        "2026-01-02T03:04:05Z write /var/lib/app/data.db: no space left on device",
        "2026-07-07T07:07:07.007Z write /var/lib/app/data.db: no space left on device",
    ],
    [
        "Disk usage on /data is 97% (3.5GB free of 120GB)",
        "Disk usage on /data is 98% (2.1GB free of 120GB)",
        "Disk usage on /data is 100% (0.0GB free of 128GB)",
    ],
    [
        "OSError: [Errno 30] Read-only file system: '/data/app.db'",
        "OSError: [Errno 30] Read-only file system: '/data/app.db-journal'",
        "OSError: [Errno 30] Read-only file system: '/var/tmp/upload-7733.part'",
    ],
    [
        "Out of memory: Killed process 4821 (java) total-vm:4096000kB, anon-rss:2048000kB, file-rss:0kB, shmem-rss:0kB, UID:1000 pgtables:5120kB oom_score_adj:0",
        "Out of memory: Killed process 77 (java) total-vm:8192000kB, anon-rss:6144000kB, file-rss:1024kB, shmem-rss:0kB, UID:1000 pgtables:9000kB oom_score_adj:0",
        "Out of memory: Killed process 123456 (java) total-vm:512kB, anon-rss:256kB, file-rss:12kB, shmem-rss:0kB, UID:33 pgtables:48kB oom_score_adj:200",
    ],
    [
        "app[4821]: segfault at 7f3a2c1d4e50 ip 00007f3a2c1d4e50 sp 00007ffd1a2b3c4d error 4 in libfoo.so.1[7f3a2c000000+21000]",
        "app[77]: segfault at 0f00ba7c1230 ip 000055d4c0ffee12 sp 00007ffe00112233 error 6 in libfoo.so.1[55d4c0000000+9000]",
        "app[31337]: segfault at 7fff1234abcd ip 00007f01aabbccdd sp 00007ffc99887766 error 7 in libfoo.so.1[7f01aa000000+55000]",
    ],
    [
        "http: Accept error: accept tcp [::]:8080: accept4: too many open files; retrying in 5ms",
        "http: Accept error: accept tcp [::]:8081: accept4: too many open files; retrying in 10ms",
        "http: Accept error: accept tcp 0.0.0.0:9000: accept4: too many open files; retrying in 1s",
    ],
    # --- network -----------------------------------------------------------------------------
    [
        "dial tcp: lookup api.example.com on 192.0.2.53:53: no such host",
        "dial tcp: lookup api.example.com on 198.51.100.53:53: no such host",
        "dial tcp: lookup api.example.com on [2001:db8::53]:53: no such host",
    ],
    [
        "read tcp 192.0.2.10:44312->192.0.2.60:5432: i/o timeout",
        "read tcp 192.0.2.10:44999->192.0.2.61:5432: i/o timeout",
        "read tcp 198.51.100.2:1024->198.51.100.9:5433: i/o timeout",
    ],
    [
        "write tcp 192.0.2.10:44312->192.0.2.60:5432: i/o timeout",
        "write tcp 192.0.2.10:44999->192.0.2.61:5432: i/o timeout",
        "write tcp 198.51.100.2:1024->198.51.100.9:5433: i/o timeout",
    ],
    [
        "Timeout reading from upstream 192.0.2.60:8080 after 30s",
        "Timeout reading from upstream 192.0.2.61:8081 after 60s",
        "Timeout reading from upstream 198.51.100.7:8080 after 5000ms",
    ],
    [
        "Timeout writing to upstream 192.0.2.60:8080 after 30s",
        "Timeout writing to upstream 192.0.2.61:8081 after 60s",
        "Timeout writing to upstream 198.51.100.7:8080 after 5000ms",
    ],
    [
        "Jan 02 03:04:05 host1 postfix/smtp[1234]: connect to mail.example.com[192.0.2.25]:25: Connection timed out",
        "Jan 02 03:09:11 host1 postfix/smtp[1301]: connect to mail.example.com[192.0.2.26]:25: Connection timed out",
        "Feb 11 18:22:07 host1 postfix/smtp[88]: connect to mail.example.com[198.51.100.25]:587: Connection timed out",
    ],
    [
        "Jan 02 03:04:05 host1 postfix/smtp[1234]: connect to mail.example.com[192.0.2.25]:25: Connection refused",
        "Jan 02 03:09:11 host1 postfix/smtp[1301]: connect to mail.example.com[192.0.2.26]:25: Connection refused",
        "Feb 11 18:22:07 host1 postfix/smtp[88]: connect to mail.example.com[198.51.100.25]:587: Connection refused",
    ],
    [
        "Jan  2 03:04:05 host1 sshd[2210]: Failed password for invalid user admin from 192.0.2.99 port 40022 ssh2",
        "Jan  2 03:04:09 host1 sshd[2214]: Failed password for invalid user admin from 198.51.100.99 port 51872 ssh2",
        "Mar 15 22:00:00 host1 sshd[9]: Failed password for invalid user admin from 2001:db8::99 port 22 ssh2",
    ],
    # --- HTTP errors with paths --------------------------------------------------------------
    [
        "ERROR 500 Internal Server Error: GET /api/v1/orders/8812/items?limit=50 (took 1432ms)",
        "ERROR 500 Internal Server Error: GET /api/v1/orders/17/items?limit=10&cursor=9f8e7d6c5b4a (took 12ms)",
        "ERROR 500 Internal Server Error: GET /api/v1/orders/3/items?limit=5 (took 3001ms)",
    ],
    [
        "ERROR 503 Service Unavailable: POST /api/v1/orders (took 30000ms)",
        "ERROR 503 Service Unavailable: POST /api/v1/orders (took 29876ms)",
        "ERROR 503 Service Unavailable: POST /api/v1/orders (took 101ms)",
    ],
    # --- structured logs ---------------------------------------------------------------------
    [
        '{"level":50,"time":1767323045123,"pid":17,"hostname":"api-1","msg":"disk full"}',
        '{"level":50,"time":1767323999001,"pid":4410,"hostname":"api-2","msg":"disk full"}',
        '{"level":60,"time":1767400000000,"pid":9,"hostname":"worker-12","msg":"disk full"}',
    ],
    [
        '{"level":50,"time":1767323045123,"pid":17,"hostname":"api-1","msg":"connection refused"}',
        '{"level":50,"time":1767323999001,"pid":4410,"hostname":"api-2","msg":"connection refused"}',
        '{"level":60,"time":1767400000000,"pid":9,"hostname":"worker-12","msg":"connection refused"}',
    ],
    [
        '{"level":"error","ts":1767323045.123,"logger":"http.log.error","msg":"dial tcp 192.0.2.5:8080: connect: connection refused","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/api/items/17"},"duration":0.001,"status":502}',
        '{"level":"error","ts":1767323999.5,"logger":"http.log.error","msg":"dial tcp 192.0.2.6:8081: connect: connection refused","request":{"remote_ip":"198.51.100.8","method":"POST","uri":"/api/orders"},"duration":0.0204,"status":502}',
        '{"level":"error","ts":1767400000.001,"logger":"http.log.error","msg":"dial tcp 198.51.100.50:9000: connect: connection refused","request":{"remote_ip":"203.0.113.9","method":"GET","uri":"/"},"duration":1.5,"status":502}',
    ],
    [
        '{"level":"error","ts":1767323045.123,"logger":"http.log.error","msg":"dial tcp 192.0.2.5:8080: i/o timeout","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/api/items/17"},"duration":30.001,"status":504}',
        '{"level":"error","ts":1767323999.5,"logger":"http.log.error","msg":"dial tcp 192.0.2.6:8081: i/o timeout","request":{"remote_ip":"198.51.100.8","method":"POST","uri":"/api/orders"},"duration":30.0204,"status":504}',
        '{"level":"error","ts":1767400000.001,"logger":"http.log.error","msg":"dial tcp 198.51.100.50:9000: i/o timeout","request":{"remote_ip":"203.0.113.9","method":"GET","uri":"/"},"duration":30.5,"status":504}',
    ],
    [
        '{"level":"warn","time":"2026-01-02T03:04:05.123Z","msg":"upstream failed","error":"context deadline exceeded after 30s","service":"billing"}',
        '{"level":"warn","time":"2026-01-02T09:30:00.000Z","msg":"upstream failed","error":"context deadline exceeded after 5s","service":"orders"}',
        '{"level":"warn","time":"2026-03-03T00:00:00.999Z","msg":"upstream failed","error":"context deadline exceeded after 120s","service":"mail"}',
    ],
    [
        '{"level":"warn","time":"2026-01-02T03:04:05.123Z","msg":"upstream failed","error":"connection reset by peer after 30s","service":"billing"}',
        '{"level":"warn","time":"2026-01-02T09:30:00.000Z","msg":"upstream failed","error":"connection reset by peer after 5s","service":"orders"}',
        '{"level":"warn","time":"2026-03-03T00:00:00.999Z","msg":"upstream failed","error":"connection reset by peer after 120s","service":"mail"}',
    ],
    [
        '{"level":"error","time":"2026-01-02T03:04:05Z","message":"cannot open \\"/data/app.db\\": permission denied","pid":17}',
        '{"level":"error","time":"2026-02-02T13:14:15Z","message":"cannot open \\"/data/app.db-wal\\": permission denied","pid":402}',
        '{"level":"error","time":"2026-03-09T23:00:00Z","message":"cannot open \\"/var/lib/x/y.db\\": permission denied","pid":9}',
    ],
    # A proxy's nested request objects differ from line to line (a header present in one, absent
    # in the next); the problem is told by level, logger and message alone.
    [
        '{"level":"error","ts":1767323045.1,"logger":"proxy.upstream","msg":"dial tcp 192.0.2.5:8080: connect: connection refused","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/api/items/17","headers":{"User-Agent":["curl/8.5.0"],"Accept":["*/*"]}},"duration":0.001,"status":502}',
        '{"level":"error","ts":1767323999.5,"logger":"proxy.upstream","msg":"dial tcp 192.0.2.6:8081: connect: connection refused","request":{"remote_ip":"198.51.100.8","method":"POST","uri":"/api/orders","proto":"HTTP/2.0","tls":{"resumed":false,"server_name":"example.com"}},"status":502}',
        '{"level":"error","ts":1767400000.001,"logger":"proxy.upstream","msg":"dial tcp 198.51.100.50:9000: connect: connection refused","request":{"remote_ip":"203.0.113.9","uri":"/","token":"[redacted]"},"duration":1.5}',
    ],
    [
        '{"level":"error","ts":1767323045.1,"logger":"proxy.upstream","msg":"dial tcp 192.0.2.5:8080: i/o timeout","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/api/items/17","headers":{"Accept":["*/*"]}},"duration":30.001,"status":504}',
        '{"level":"error","ts":1767323999.5,"logger":"proxy.upstream","msg":"dial tcp 192.0.2.6:8081: i/o timeout","request":{"remote_ip":"198.51.100.8","proto":"HTTP/2.0"},"status":504}',
        '{"level":"error","ts":1767400000.001,"logger":"proxy.upstream","msg":"dial tcp 198.51.100.50:9000: i/o timeout","request":{"remote_ip":"203.0.113.9","uri":"/","token":"[redacted]"},"duration":30.5}',
    ],
    [
        '{"level":"info","ts":1767323045.1,"logger":"http.log.access.log0","msg":"handled request","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/api/items/17","headers":{"User-Agent":["curl/8.5.0"]}},"duration":0.004,"status":200}',
        '{"level":"info","ts":1767323999.5,"logger":"http.log.access.log0","msg":"handled request","request":{"remote_ip":"198.51.100.8","method":"POST","uri":"/api/orders","headers":{"Content-Type":["application/json"],"Accept":["*/*"],"X-Request-Id":["a1"]}},"duration":0.2,"status":201}',
        '{"level":"info","ts":1767400000.001,"logger":"http.log.access.log0","msg":"handled request","request":{"remote_ip":"203.0.113.9","uri":"/"},"duration":1.5,"status":304}',
    ],
    [
        '{"level":"info","ts":1767323045.1,"logger":"http.log.access.log0","msg":"request rejected","request":{"remote_ip":"192.0.2.14","method":"GET","uri":"/admin","headers":{"User-Agent":["curl/8.5.0"]}},"duration":0.001,"status":403}',
        '{"level":"info","ts":1767323999.5,"logger":"http.log.access.log0","msg":"request rejected","request":{"remote_ip":"198.51.100.8","uri":"/admin/users"},"status":401}',
        '{"level":"info","ts":1767400000.001,"logger":"http.log.access.log0","msg":"request rejected","request":{"remote_ip":"203.0.113.9","method":"POST","headers":{}},"duration":0.3,"status":403}',
    ],
    [
        'ts=2026-01-02T03:04:05.123Z level=error caller=scrape.go:1234 component="scrape manager" msg="Scrape failed" err="Get http://192.0.2.70:9100/metrics: context deadline exceeded"',
        'ts=2026-01-02T05:30:00.001Z level=error caller=scrape.go:1240 component="scrape manager" msg="Scrape failed" err="Get http://192.0.2.71:9100/metrics: context deadline exceeded"',
        'ts=2026-04-04T00:00:00.000Z level=error caller=scrape.go:77 component="scrape manager" msg="Scrape failed" err="Get http://198.51.100.9:9101/metrics: context deadline exceeded"',
    ],
    [
        'ts=2026-01-02T03:04:05.123Z level=error caller=scrape.go:1234 component="scrape manager" msg="Scrape failed" err="Get http://192.0.2.70:9100/metrics: connection refused"',
        'ts=2026-01-02T05:30:00.001Z level=error caller=scrape.go:1240 component="scrape manager" msg="Scrape failed" err="Get http://192.0.2.71:9100/metrics: connection refused"',
        'ts=2026-04-04T00:00:00.000Z level=error caller=scrape.go:77 component="scrape manager" msg="Scrape failed" err="Get http://198.51.100.9:9101/metrics: connection refused"',
    ],
    [
        'time=2026-01-02T03:04:05Z level=warn msg="disk full" path=/data used=97%',
        'time=2026-01-02T08:00:00Z level=warn msg="disk full" path=/data used=99%',
        'time=2026-05-05T05:05:05Z level=warn msg="disk full" path=/data used=100%',
    ],
    [
        'time=2026-01-02T03:04:05Z level=warn msg="disk almost full" path=/data used=97%',
        'time=2026-01-02T08:00:00Z level=warn msg="disk almost full" path=/data used=99%',
        'time=2026-05-05T05:05:05Z level=warn msg="disk almost full" path=/data used=100%',
    ],
    [
        'time=2026-01-02T03:04:05Z level=info msg="request done" method=GET path="/api/items/17" status=200 took=12ms',
        'time=2026-01-02T03:04:06Z level=info msg="request done" method=GET path="/api/items/9031" status=200 took=1432ms',
        'time=2026-07-07T07:07:07Z level=info msg="request done" method=GET path="/api/items/4" status=200 took=3ms',
    ],
    [
        "2026-01-02 03:04:05,123 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x7f3a2c1d4e50>: Failed to establish a new connection: [Errno 111] Connection refused')",
        "2026-01-02 09:00:00,001 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x7ffd1a2b3c4d>: Failed to establish a new connection: [Errno 111] Connection refused')",
        "2026-06-06 06:06:06,606 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x55d4c0ffee12>: Failed to establish a new connection: [Errno 111] Connection refused')",
    ],
    [
        "2026-01-02 03:04:05,123 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x7f3a2c1d4e50>: Failed to establish a new connection: [Errno 104] Connection reset by peer')",
        "2026-01-02 09:00:00,001 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x7ffd1a2b3c4d>: Failed to establish a new connection: [Errno 104] Connection reset by peer')",
        "2026-06-06 06:06:06,606 WARNING retrying after NewConnectionError('<urllib3.connection.HTTPConnection object at 0x55d4c0ffee12>: Failed to establish a new connection: [Errno 104] Connection reset by peer')",
    ],
    [
        "2026-01-02 03:04:05,123 ERROR worker SyncWorker_3 crashed: ConnectionRefusedError(111, 'Connection refused')",
        "2026-01-02 03:04:06,000 ERROR worker SyncWorker_4 crashed: ConnectionRefusedError(111, 'Connection refused')",
        "2026-08-08 08:08:08,808 ERROR worker SyncWorker_12 crashed: ConnectionRefusedError(111, 'Connection refused')",
    ],
    # --- exceptions --------------------------------------------------------------------------
    [
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 42, in handle\n    count = int(raw)\nValueError: invalid literal for int() with base 10: 'abc'",
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 77, in handle\n    count = int(raw)\nValueError: invalid literal for int() with base 10: '12x'",
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 5, in handle\n    count = int(raw)\nValueError: invalid literal for int() with base 10: ''",
    ],
    [
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 42, in handle\n    device = devices[key]\nKeyError: 'kitchen_motion'",
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 77, in handle\n    device = devices[key]\nKeyError: 'bedroom_lamp'",
        "Traceback (most recent call last):\n  File \"/app/main.py\", line 5, in handle\n    device = devices[key]\nKeyError: 'front_door'",
    ],
    [
        'Traceback (most recent call last):\n  File "/app/db.py", line 12, in connect\n    engine.connect()\nsqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "db.example.com" (192.0.2.30), port 5432 failed: Connection refused',
        'Traceback (most recent call last):\n  File "/app/db.py", line 99, in connect\n    engine.connect()\nsqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "db.example.com" (192.0.2.31), port 5433 failed: Connection refused',
        'Traceback (most recent call last):\n  File "/app/db.py", line 3, in connect\n    engine.connect()\nsqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "db-replica.example.com" (198.51.100.12), port 5432 failed: Connection refused',
    ],
    # Java: the event is the exception line, its frames and its causes; the logger line before it
    # is an event of its own. Java ends a cause with `... N more` and Logback with `... N common
    # frames omitted`; both are the same problem.
    [
        "2026-01-02 03:04:05,123 ERROR [http-nio-8080-exec-7] c.e.OrderService - Failed to process order 8812",
        "2026-01-02 09:00:12,001 ERROR [http-nio-8080-exec-12] c.e.OrderService - Failed to process order 9",
        "2026-03-03 14:15:16,789 ERROR [http-nio-8080-exec-1] c.e.OrderService - Failed to process order 70123",
    ],
    [
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'dataSource'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 23 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'entityManager'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1790)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:322)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 41 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'jdbcTemplate'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 7 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'dataSource'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 23 common frames omitted",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'entityManager'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1790)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 41 common frames omitted",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'jdbcTemplate'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.net.ConnectException: Connection refused (Connection refused)\n\tat java.base/java.net.PlainSocketImpl.socketConnect(Native Method)\n\t... 7 common frames omitted",
    ],
    [
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'dataSource'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'192.0.2.9'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:129)\n\t... 23 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'entityManager'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1790)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:322)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'198.51.100.4'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:130)\n\t... 41 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'jdbcTemplate'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'203.0.113.30'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:129)\n\t... 7 more",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'dataSource'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'192.0.2.9'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:129)\n\t... 23 common frames omitted",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'entityManager'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1790)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'198.51.100.4'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:129)\n\t... 41 common frames omitted",
        "org.springframework.beans.factory.BeanCreationException: Error creating bean with name 'jdbcTemplate'\n\tat org.springframework.beans.factory.support.AbstractAutowireCapableBeanFactory.createBean(AbstractAutowireCapableBeanFactory.java:1786)\n\tat org.springframework.boot.SpringApplication.run(SpringApplication.java:315)\nCaused by: java.sql.SQLException: Access denied for user 'app'@'203.0.113.30'\n\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:129)\n\t... 7 common frames omitted",
    ],
    [
        'Exception in thread "main" java.lang.IllegalStateException: Connection pool exhausted (active=20, max=20)\n\tat com.example.Pool.acquire(Pool.java:112)\n\tat com.example.OrderService.process(OrderService.java:48)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
        'Exception in thread "pool-3-thread-1" java.lang.IllegalStateException: Connection pool exhausted (active=20, max=20)\n\tat com.example.Pool.acquire(Pool.java:130)\n\tat com.example.OrderService.process(OrderService.java:51)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
        'Exception in thread "main" java.lang.IllegalStateException: Connection pool exhausted (active=40, max=40)\n\tat com.example.Pool.acquire(Pool.java:112)\n\tat com.example.OrderService.process(OrderService.java:48)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
    ],
    [
        'Exception in thread "main" java.lang.IllegalStateException: Pool is closed\n\tat com.example.Pool.acquire(Pool.java:112)\n\tat com.example.OrderService.process(OrderService.java:48)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
        'Exception in thread "pool-3-thread-1" java.lang.IllegalStateException: Pool is closed\n\tat com.example.Pool.acquire(Pool.java:130)\n\tat com.example.OrderService.process(OrderService.java:51)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
        'Exception in thread "main" java.lang.IllegalStateException: Pool is closed\n\tat com.example.Pool.acquire(Pool.java:112)\n\tat com.example.OrderService.process(OrderService.java:48)\n\tat java.base/java.lang.Thread.run(Thread.java:1583)',
    ],
    # Go: a panic, the goroutines it dumps and the status `go run` exits with are one event. A
    # panic logged by the `log` package, with its timestamp, is a line of its own.
    [
        "2026/01/02 03:04:05 panic: runtime error: invalid memory address or nil pointer dereference",
        "2026/01/02 09:15:00 panic: runtime error: invalid memory address or nil pointer dereference",
        "2026/06/30 23:59:59 panic: runtime error: invalid memory address or nil pointer dereference",
    ],
    [
        "2026/01/02 03:04:05 panic: assignment to entry in nil map",
        "2026/01/02 09:15:00 panic: assignment to entry in nil map",
        "2026/06/30 23:59:59 panic: assignment to entry in nil map",
    ],
    [
        "panic: runtime error: invalid memory address or nil pointer dereference\n[signal SIGSEGV: segmentation violation code=0x1 addr=0x0 pc=0x4a2b3c]\n\ngoroutine 1 [running]:\nmain.(*Store).Get(0xc000012345, {0x4a2b3c?, 0x5c1a20?})\n\t/app/store.go:42 +0x1d\nmain.main()\n\t/app/main.go:72 +0x8f\nexit status 2",
        "panic: runtime error: invalid memory address or nil pointer dereference\n[signal SIGSEGV: segmentation violation code=0x1 addr=0x18 pc=0x4a2b99]\n\ngoroutine 17 [running]:\nmain.(*Store).Get(0xc0000a6000, {0x4a2b3c?, 0x5c1a20?})\n\t/app/store.go:45 +0x1d\nmain.main()\n\t/app/main.go:75 +0x8f",
        "panic: runtime error: invalid memory address or nil pointer dereference\n[signal SIGSEGV: segmentation violation code=0x2 addr=0x7f3a2c000 pc=0x4a2f00]\n\ngoroutine 1 [running]:\nmain.handler(0xc0001a2000)\n\t/app/handler.go:12 +0x5a\ncreated by main.serve in goroutine 1\n\t/app/main.go:30 +0x65\nexit status 2",
    ],
    [
        "panic: assignment to entry in nil map\n\ngoroutine 1 [running]:\nmain.(*Cache).Put(...)\n\t/app/cache.go:18\nmain.main()\n\t/app/main.go:40 +0x2a\nexit status 2",
        "panic: assignment to entry in nil map\n\ngoroutine 9 [running]:\nmain.(*Cache).Put(...)\n\t/app/cache.go:21\nmain.worker(0xc000012345)\n\t/app/main.go:58 +0x2a\ncreated by main.main in goroutine 1\n\t/app/main.go:33 +0x5c\n\ngoroutine 1 [chan receive]:\nmain.main()\n\t/app/main.go:36 +0xa5",
        "panic: assignment to entry in nil map\n\ngoroutine 1 [running]:\nmain.main()\n\t/app/main.go:12 +0x2a\nexit status 2",
    ],
    # Node: an exception nothing caught. The banner says where it was thrown, quotes the line,
    # and ends with the version of Node; the error between them is what tells problems apart.
    [
        "/app/server.js:12\n    throw new Error('config file missing');\n    ^\n\nError: config file missing\n    at Object.<anonymous> (/app/server.js:12:11)\n    at Module._compile (node:internal/modules/cjs/loader:1256:14)\n    at node:internal/main/run_main_module:28:49\n\nNode.js v20.11.0",
        "/app/server.js:40\n        throw new Error('config file missing');\n        ^\n\nError: config file missing\n    at loadConfig (/app/server.js:40:15)\n    at Object.<anonymous> (/app/server.js:88:1)\n\nNode.js v22.3.0",
        "/app/server.js:7\nthrow new Error('config file missing');\n^\n\nError: config file missing\n    at Object.<anonymous> (/app/server.js:7:7)\n\nNode.js v18.19.1",
    ],
    [
        "/app/server.js:12\n    throw new TypeError('port must be a number');\n    ^\n\nTypeError: port must be a number\n    at Object.<anonymous> (/app/server.js:12:11)\n\nNode.js v20.11.0",
        "/app/server.js:40\n    throw new TypeError('port must be a number');\n    ^\n\nTypeError: port must be a number\n    at start (/app/server.js:40:9)\n    at Object.<anonymous> (/app/server.js:52:1)\n\nNode.js v22.3.0",
        "/app/server.js:3\nthrow new TypeError('port must be a number');\n^\n\nTypeError: port must be a number\n    at Object.<anonymous> (/app/server.js:3:7)\n\nNode.js v18.19.1",
    ],
    [
        "node:events:497\n      throw er; // Unhandled 'error' event\n      ^\n\nError: connect ECONNREFUSED 192.0.2.10:5432\n    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1595:16)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:169:8)\n    at process.processTicksAndRejections (node:internal/process/task_queues:82:21) {\n  errno: -111,\n  code: 'ECONNREFUSED',\n  syscall: 'connect',\n  address: '192.0.2.10',\n  port: 5432\n}\n\nNode.js v20.11.0",
        "node:events:502\n      throw er; // Unhandled 'error' event\n      ^\n\nError: connect ECONNREFUSED 198.51.100.7:6379\n    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1607:16)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:170:8) {\n  errno: -111,\n  code: 'ECONNREFUSED',\n  port: 6379\n}\n\nNode.js v22.3.0",
        "node:events:497\n      throw er; // Unhandled 'error' event\n      ^\n\nError: connect ECONNREFUSED 203.0.113.4:5432\n    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1595:16)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:169:8)\n    at process.processTicksAndRejections (node:internal/process/task_queues:82:21) {\n  errno: -111,\n  code: 'ECONNREFUSED',\n  syscall: 'connect',\n  address: '203.0.113.4',\n  port: 5432\n}\n\nNode.js v20.11.0",
    ],
    [
        "node:events:497\n      throw er; // Unhandled 'error' event\n      ^\n\nError: getaddrinfo ENOTFOUND db.example.com\n    at GetAddrInfoReqWrap.onlookup [as oncomplete] (node:dns:107:26)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:169:8) {\n  errno: -3008,\n  code: 'ENOTFOUND',\n  syscall: 'getaddrinfo',\n  hostname: 'db.example.com'\n}\n\nNode.js v20.11.0",
        "node:events:502\n      throw er; // Unhandled 'error' event\n      ^\n\nError: getaddrinfo ENOTFOUND db.example.com\n    at GetAddrInfoReqWrap.onlookup [as oncomplete] (node:dns:120:26)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:170:8) {\n  errno: -3008,\n  code: 'ENOTFOUND',\n  syscall: 'getaddrinfo',\n  hostname: 'db.example.com'\n}\n\nNode.js v22.3.0",
        "node:events:497\n      throw er; // Unhandled 'error' event\n      ^\n\nError: getaddrinfo ENOTFOUND db.example.com\n    at GetAddrInfoReqWrap.onlookup [as oncomplete] (node:dns:107:26)\nEmitted 'error' event on Socket instance at:\n    at emitErrorNT (node:internal/streams/destroy:169:8) {\n  errno: -3008,\n  code: 'ENOTFOUND',\n  syscall: 'getaddrinfo',\n  hostname: 'db.example.com'\n}\n\nNode.js v18.19.1",
    ],
    # Logback: a log line, then the exception of the call on a line of its own, then its frames.
    [
        "2026-01-02 03:04:05,123 ERROR [http-nio-8080-exec-7] c.e.OrderService - Payment refused for order 8812\njava.lang.IllegalStateException: gateway rejected the card\n\tat com.example.PaymentClient.charge(PaymentClient.java:61)\n\tat com.example.OrderService.process(OrderService.java:48)",
        "2026-01-02 09:00:12,001 ERROR [http-nio-8080-exec-12] c.e.OrderService - Payment refused for order 9\njava.lang.IllegalStateException: gateway rejected the card\n\tat com.example.PaymentClient.charge(PaymentClient.java:64)\n\tat com.example.OrderService.process(OrderService.java:51)\n\t... 12 common frames omitted",
        "2026-03-03 14:15:16,789 ERROR [http-nio-8080-exec-1] c.e.OrderService - Payment refused for order 70123\njava.lang.IllegalStateException: gateway rejected the card\n\tat java.base@17.0.2/java.lang.Thread.run(Thread.java:833)",
    ],
    # --- timestamps that vary in shape ----------------------------------------------------------
    [
        "2026-01-02  3:04:05 0 [ERROR] Aborted connection 12 to db: 'app' user: 'app_rw' host: '192.0.2.5' (Got an error reading communication packets)",
        "2026-01-02 13:04:05 0 [ERROR] Aborted connection 3341 to db: 'app' user: 'app_rw' host: '192.0.2.8' (Got an error reading communication packets)",
        "2026-11-30  9:59:59 0 [ERROR] Aborted connection 7 to db: 'app' user: 'app_rw' host: '198.51.100.8' (Got an error reading communication packets)",
        "2026-12-31 23:00:00 0 [ERROR] Aborted connection 99 to db: 'app' user: 'app_rw' host: '198.51.100.9' (Got an error reading communication packets)",
    ],
    [
        "2 Jan 03:04:05 - [error] [mqtt-broker:Home] Connection failed: ECONNREFUSED 192.0.2.40:1883",
        "15 Mar 13:44:31 - [error] [mqtt-broker:Home] Connection failed: ECONNREFUSED 192.0.2.41:1883",
        "30 Nov 23:59:59 - [error] [mqtt-broker:Home] Connection failed: ECONNREFUSED 198.51.100.4:1884",
        "7 Aug 00:00:01 - [error] [mqtt-broker:Home] Connection failed: ECONNREFUSED 192.0.2.40:1883",
    ],
    [
        'E0102 03:04:05.123456       1 reflector.go:138] pkg/mod/k8s.example.com/client-go/tools/cache/reflector.go:167: Failed to watch *v1.Pod: Get "https://192.0.2.1:6443/api/v1/pods?limit=500": dial tcp 192.0.2.1:6443: connect: connection refused',
        'E0314 13:44:31.000001      17 reflector.go:140] pkg/mod/k8s.example.com/client-go/tools/cache/reflector.go:169: Failed to watch *v1.Pod: Get "https://192.0.2.2:6443/api/v1/pods?limit=500": dial tcp 192.0.2.2:6443: connect: connection refused',
        'E1130 23:59:59.999999       1 reflector.go:138] pkg/mod/k8s.example.com/client-go/tools/cache/reflector.go:167: Failed to watch *v1.Pod: Get "https://198.51.100.1:6443/api/v1/pods?limit=500": dial tcp 198.51.100.1:6443: connect: connection refused',
    ],
    [
        "1767323045: Client mqttjs_a1b2c3d4 has exceeded timeout, disconnecting.",
        "1767323999: Client mqttjs_9f8e7d6c has exceeded timeout, disconnecting.",
        "1767400000: Client mqttjs_f00dba11 has exceeded timeout, disconnecting.",
        "1767400123: Client mqttjs_0b1c2d3e has exceeded timeout, disconnecting.",
    ],
    [
        "Failed to update sensor.0x00158d0001a2b3c4_battery: unavailable",
        "Failed to update sensor.0x00158d0002c4d5e6_battery: unavailable",
        "Failed to update sensor.0x00158d00f0e1d2c3_battery: unavailable",
    ],
    [
        "Failed to update sensor.0x00158d0001a2b3c4_temperature: unavailable",
        "Failed to update sensor.0x00158d0002c4d5e6_temperature: unavailable",
        "Failed to update sensor.0x00158d00f0e1d2c3_temperature: unavailable",
    ],
    [
        "Failed to start app v1.2.3 on 192.0.2.1: port in use",
        "Failed to start app v10.14.0 on 192.0.2.2: port in use",
        "Failed to start app v2.0.7 on 198.51.100.1: port in use",
    ],
    # --- containers and services -------------------------------------------------------------
    [
        "Health check for container web-1 failed: exit status 1 after 3 consecutive probes",
        "Health check for container web-2 failed: exit status 1 after 5 consecutive probes",
        "Health check for container web-12 failed: exit status 1 after 10 consecutive probes",
    ],
    [
        "Health check for container web-1 failed: context deadline exceeded after 3 consecutive probes",
        "Health check for container web-2 failed: context deadline exceeded after 5 consecutive probes",
        "Health check for container web-12 failed: context deadline exceeded after 10 consecutive probes",
    ],
    [
        'Error response from daemon: Conflict. The container name "/web" is already in use by container "7f9c2d1e4b5a2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d"',
        'Error response from daemon: Conflict. The container name "/web" is already in use by container "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"',
        'Error response from daemon: Conflict. The container name "/web" is already in use by container "aaaa1111bbbb2222cccc3333dddd4444eeee5555ffff6666aaaa7777bbbb8888"',
    ],
    [
        "Jan 02 03:04:05 host1 systemd[1]: app.service: Main process exited, code=exited, status=1/FAILURE",
        "Jan 02 05:15:30 host1 systemd[1]: app.service: Main process exited, code=exited, status=2/FAILURE",
        "Feb 28 23:59:59 host1 systemd[1]: app.service: Main process exited, code=exited, status=127/FAILURE",
    ],
    [
        "container web-1 restarted 5 times in 10 minutes",
        "container web-2 restarted 8 times in 15 minutes",
        "container web-30 restarted 3 times in 2 minutes",
    ],
    [
        "backup failed: rsync error: some files/attrs were not transferred (code 23) at main.c(1338) [sender=3.2.7]",
        "backup failed: rsync error: some files/attrs were not transferred (code 23) at main.c(1651) [sender=3.4.1]",
        "backup failed: rsync error: some files/attrs were not transferred (code 24) at main.c(1338) [sender=3.2.7]",
    ],
    # --- identifiers in routine lines -------------------------------------------------------
    # A controller that names each exchange by short hex runs, either side of non-ASCII marks.
    [
        "2026-01-02 03:04:05.123 INFO (MainThread) [matter.controller] <Exchange @27:1\u2022a1b2\u21f5c3d4 #e5f6> Invoke started",
        "2026-01-02 03:09:41.003 INFO (MainThread) [matter.controller] <Exchange @3:2\u2022fe01\u21f50d9a #b7c1> Invoke started",
        "2026-01-02 04:00:00.900 INFO (MainThread) [matter.controller] <Exchange @118:4\u20229c2e\u21f5ab07 #12fd> Invoke started",
        "2026-01-02 04:00:07.000 INFO (MainThread) [matter.controller] <Exchange @9:3\u2022bcca\u21f5fade #a0c1> Invoke started",
    ],
    [
        "2026-01-02 03:04:05.130 INFO (MainThread) [matter.controller] <Exchange @27:1\u2022a1b2\u21f5c3d4 #e5f6> Invoke finished",
        "2026-01-02 03:09:41.010 INFO (MainThread) [matter.controller] <Exchange @3:2\u2022fe01\u21f50d9a #b7c1> Invoke finished",
        "2026-01-02 04:00:00.912 INFO (MainThread) [matter.controller] <Exchange @118:4\u20229c2e\u21f5ab07 #12fd> Invoke finished",
    ],
    [
        "2026-01-02 03:04:05.140 INFO Transaction setStateOf<node-1-a1b2c3d4.@1:2.ep1>#eaca committed and unlocked 1 resource",
        "2026-01-02 03:04:06.002 INFO Transaction setStateOf<node-1-a1b2c3d4.@1:2.ep1>#b8e committed and unlocked 1 resource",
        "2026-01-02 03:04:09.310 INFO Transaction setStateOf<node-1-a1b2c3d4.@1:2.ep1>#f87 committed and unlocked 2 resource",
    ],
    [
        "session x7Kq9zP2 opened for client 4c1e on port 51234",
        "session Qm3nB8vR opened for client a0f9 on port 40001",
        "session p2L9wX4c opened for client 77be on port 3999",
    ],
    [
        "request 6f1c2a3b-0d4e-4f5a-8b6c-7d8e9f0a1b2c finished in 12ms",
        "request 00000000-1111-4222-8333-444444444444 finished in 1203ms",
        "request ABCDEF01-2345-4678-9ABC-DEF012345678 finished in 7ms",
    ],
    [
        "rx frame 0a1b 2c3d ff00 e1e2 crc ok",
        "rx frame 7f00 00a1 b33f c0de crc ok",
        "rx frame 1a34 ab12 9f9f 00e0 crc ok",
    ],
    [
        'Traceback (most recent call last):\n  File "/app/worker.py", line 42, in run\n    handle(job)\n  File "/app/jobs.py", line 118, in handle\n    raise TimeoutError(f"job {job.id} timed out")\nTimeoutError: job a1b2c3 timed out',
        'Traceback (most recent call last):\n  File "/app/worker.py", line 44, in run\n    handle(job)\n  File "/app/jobs.py", line 121, in handle\n    raise TimeoutError(f"job {job.id} timed out")\nTimeoutError: job 9e8d7c timed out',
        'Traceback (most recent call last):\n  File "/app/worker.py", line 42, in run\n    handle(job)\nTimeoutError: job f00d12 timed out',
    ],
]
