"""Synthetic log lines with secrets in them, and lines that look close but hold none.

Every line and every secret is invented. The secrets have the shape of the real thing (prefix,
length, alphabet) so that the patterns are tested against what they will meet, but each one is
built here from a prefix and a repeated or obviously made-up body, and no line in this file
spells one out. That keeps the repository's secret scanners quiet, and it keeps anything that
could pass for a credential out of the history. Add lines the same way.
"""

from panoptes.pipeline.redact import REDACTED

_DASHES = "-" * 5


def _body(alphabet: str, length: int) -> str:
    return (alphabet * (length // len(alphabet) + 1))[:length]


# Shaped like the real formats, visibly fake.
AWS_KEY_ID = "AKIA" + "FAKE" + "0" * 12
AWS_SESSION_KEY_ID = "ASIA" + "FAKE" + "1" * 12
AWS_SECRET = _body("FakeSecret0/", 40)
GITHUB_PAT_CLASSIC = "ghp" + "_" + _body("Fake0", 36)
GITHUB_OAUTH = "gho" + "_" + _body("Fake1", 36)
GITHUB_USER = "ghu" + "_" + _body("Fake2", 36)
GITHUB_SERVER = "ghs" + "_" + _body("Fake3", 36)
GITHUB_REFRESH = "ghr" + "_" + _body("Fake4", 36)
GITHUB_PAT_FINE = "github" + "_pat_" + _body("Fake5_", 82)
SLACK_BOT = "xoxb" + "-" + "0" * 11 + "-" + "1" * 12 + "-" + _body("Fake", 24)
SLACK_USER = "xoxp" + "-" + "2" * 11 + "-" + "3" * 12 + "-" + _body("Fake", 32)
OPENAI_STYLE = "sk" + "-proj-" + _body("Fake0_", 48)
ANTHROPIC_STYLE = "sk" + "-ant-api03-" + _body("Fake1-", 80)
STRIPE_STYLE = "sk" + "_live_" + _body("Fake2", 24)
# A JSON Web Token: base64url of a JSON header, a payload, and a signature.
JWT = "eyJ" + _body("FakeHeader", 30) + ".eyJ" + _body("FakePayload", 60) + "." + _body("Sig_", 43)
# Home Assistant's long-lived access tokens are JSON Web Tokens too.
HA_TOKEN = "eyJ" + _body("HaHeader", 30) + ".eyJ" + _body("HaPayload", 90) + "." + _body("Ha-", 43)
OPAQUE = "fake" + _body("0Opaque", 28)
OPAQUE_2 = "fake" + _body("1Other", 28)
BASIC = "ZmFrZTpmYWtl" + "Fake" * 4  # 28 characters of base64 alphabet
HEX = _body("0f", 32)
BLOB = _body("FakeBlob0", 44)
PASSWORD = "hunter2" + "-not-real"
PHRASE_WORDS = ("correct", "horse", "battery", "staple")
KEY_BODY = (_body("FakeKeyLineA0", 64), _body("FakeKeyLineB1", 64), _body("FakeKeyLineC2", 40))


def _block(kind: str, *, end: bool = True, newline: str = "\n") -> str:
    lines = [f"{_DASHES}BEGIN {kind}{_DASHES}", *KEY_BODY]
    if end:
        lines.append(f"{_DASHES}END {kind}{_DASHES}")
    return newline.join(lines)


CASES: list[tuple[str, list[str]]] = [
    # --- Authorization headers, bearer and basic credentials --------------------------------
    (f"GET /api/states 401 Authorization: Bearer {OPAQUE}", [OPAQUE]),
    (f"Authorization:Bearer {OPAQUE}", [OPAQUE]),
    (f"request headers {{'Authorization': 'Bearer {OPAQUE}', 'Accept': '*/*'}}", [OPAQUE]),
    (f'{{"headers":{{"authorization":"Basic {BASIC}"}},"status":401}}', [BASIC]),
    (f"curl -s -H 'Authorization: Token {OPAQUE}' https://api.example.invalid/v1", [OPAQUE]),
    (f'Proxy-Authorization: Digest username="admin", response="{HEX}"', [HEX, "admin"]),
    (f"HTTP_AUTHORIZATION=Bearer {OPAQUE} REMOTE_ADDR=unknown", [OPAQUE]),
    (f"upstream rejected credentials Basic {BASIC} for /metrics", [BASIC]),
    (f"retrying with bearer {OPAQUE} after 401", [OPAQUE]),
    # --- credentials in URLs ----------------------------------------------------------------
    (f"mqtt connect failed for mqtt://panoptes:{PASSWORD}@broker.example.invalid:1883", [PASSWORD]),
    (f"database url postgres://app:{PASSWORD}@db:5432/app?sslmode=disable", [PASSWORD]),
    (f"connecting to redis://:{PASSWORD}@cache:6379/0", [PASSWORD]),
    (f'{{"remote":"https:\\/\\/deploy:{PASSWORD}@git.example.invalid\\/r.git"}}', [PASSWORD]),
    (f"cloning https://{OPAQUE}@git.example.invalid/org/repo.git", [OPAQUE]),
    (f"amqp://guest:{PASSWORD}@rabbit/ unreachable", [PASSWORD]),
    # --- values of sensitive keys -----------------------------------------------------------
    (f"PASSWORD = {PASSWORD}", [PASSWORD]),
    (
        f'password="{PHRASE_WORDS[0]} {PHRASE_WORDS[1]} \\"{PHRASE_WORDS[2]}\\" {PHRASE_WORDS[3]}"',
        list(PHRASE_WORDS),
    ),
    (f"settings {{'api-key': '{OPAQUE}', 'timeout': 10}}", [OPAQUE]),
    (f"X-Api-Key: {OPAQUE}", [OPAQUE]),
    (f"GET /callback?access_token={OPAQUE}&state=af0ifjsldkj HTTP/1.1", [OPAQUE]),
    (f"exec: mysqld --user=mysql --password {PASSWORD} --port=3306", [PASSWORD]),
    (f"exec: mysqld --password={PASSWORD} --port=3306", [PASSWORD]),
    (
        f'exec: backup --passphrase "{PHRASE_WORDS[0]} {PHRASE_WORDS[1]}" /data',
        list(PHRASE_WORDS[:2]),
    ),
    (f"env MYSQL_ROOT_PASSWORD={PASSWORD} MYSQL_DATABASE=app", [PASSWORD]),
    (f'{{"client_secret":"{OPAQUE}","client_id":"panoptes"}}', [OPAQUE]),
    (f"aws_secret_access_key = {AWS_SECRET}", [AWS_SECRET]),
    (f"db.passwd: {PASSWORD}", [PASSWORD]),
    (f"SMTP_PWD={PASSWORD}", [PASSWORD]),
    (f"  password: {PASSWORD}", [PASSWORD]),
    (f'{{\\"password\\":\\"{PASSWORD}\\",\\"user\\":\\"app\\"}}', [PASSWORD]),
    (
        f"Server=db;Database=app;User Id=sa;Password={PHRASE_WORDS[0]} {PHRASE_WORDS[1]};",
        list(PHRASE_WORDS[:2]),
    ),
    (f"Cookie: sessionid={OPAQUE}; csrftoken={OPAQUE_2}", [OPAQUE, OPAQUE_2]),
    (f"Set-Cookie: sid={OPAQUE}; Path=/; HttpOnly; Secure", [OPAQUE]),
    (f"session={OPAQUE} user=alice", [OPAQUE]),
    (f'"auth": "{OPAQUE}"', [OPAQUE]),
    (f"credentials={OPAQUE},retry=3", [OPAQUE]),
    (f"login failed (token: {OPAQUE})", [OPAQUE]),
    (f"oauth refresh_token={OPAQUE};", [OPAQUE]),
    (f'"tokens": ["{OPAQUE}", "{OPAQUE_2}"]', [OPAQUE, OPAQUE_2]),
    (f"private_key={BLOB}", [BLOB]),
    (f"invalid token: {OPAQUE[:12]}", [OPAQUE[:12]]),
    (f"signing with key={BLOB}", [BLOB]),
    (f"user[password]={PASSWORD}&user[name]=alice", [PASSWORD]),
    (f":password => '{PASSWORD}'", [PASSWORD]),
    # --- JSON Web Tokens --------------------------------------------------------------------
    (f"websocket auth with {HA_TOKEN} rejected", [HA_TOKEN]),
    (f'{{"access_token": "{JWT}", "token_type": "Bearer"}}', [JWT]),
    (f"ws://ha.example.invalid:8123/api/websocket?jwt={JWT}", [JWT]),
    (f"id_token {JWT}", [JWT]),
    # --- private key blocks -----------------------------------------------------------------
    (_block("RSA PRIVATE KEY"), list(KEY_BODY)),
    (f"loaded {_block('OPENSSH PRIVATE KEY', end=False)}", list(KEY_BODY)),
    (f'{{"pem":"{_block("PRIVATE KEY", newline="\\n")}"}}', list(KEY_BODY)),
    (_block("PGP PRIVATE KEY BLOCK"), list(KEY_BODY)),
    # --- provider tokens with no key name ---------------------------------------------------
    (f"using access key {AWS_KEY_ID} for bucket backups", [AWS_KEY_ID]),
    (f"sts session {AWS_SESSION_KEY_ID} expires in 3600s", [AWS_SESSION_KEY_ID]),
    (f"git push failed with {GITHUB_PAT_CLASSIC}", [GITHUB_PAT_CLASSIC]),
    (
        f"tried {GITHUB_OAUTH} {GITHUB_USER} {GITHUB_SERVER} {GITHUB_REFRESH}",
        [GITHUB_OAUTH, GITHUB_USER, GITHUB_SERVER, GITHUB_REFRESH],
    ),
    (f"clone with {GITHUB_PAT_FINE} denied", [GITHUB_PAT_FINE]),
    (f"slack post failed: invalid_auth for {SLACK_BOT}", [SLACK_BOT]),
    (f"slack user client {SLACK_USER}", [SLACK_USER]),
    (f"openai error 401 for {OPENAI_STYLE}", [OPENAI_STYLE]),
    (f"model provider rejected {ANTHROPIC_STYLE}", [ANTHROPIC_STYLE]),
    (f"stripe charge with {STRIPE_STYLE} failed", [STRIPE_STYLE]),
]

# Lines that must come back exactly as they went in: sensitive words used as words, keys that
# only look sensitive, and identifiers that are not secrets.
KEEP: list[str] = [
    "token bucket refilled",
    "auth succeeded for user alice",
    "session started",
    "password policy updated",
    f"author=alice commit={HEX}{HEX[:8]}",
    "authority=ca.example.invalid",
    "oauth_provider=github",
    "session_count=3 active_users=2",
    "max_tokens=4096 temperature=0.2",
    "failed to refresh token: connection refused",
    "2026-11-10T03:04:05Z auth: ok",
    "cache lookup key=user:42 hit=true",
    "routing_key=orders.created delivered",
    f"pulled image sha256:{HEX}{HEX}",
    'WWW-Authenticate: Bearer realm="example"',
    "using basic authentication for the admin endpoint",
    "Bearer token missing from request",
    "POSTGRES_PASSWORD_FILE=/run/secrets/db_password",
    "token expired at 2026-11-10T03:04:05Z, refreshing",
    "connected to mqtt://broker.example.invalid:1883",
    "task-12345678901234567890 finished",
    "exec: app --session-timeout 30 --token-file /run/secrets/token",
    "ERROR [auth] login failed for user bob",
    "secrets loaded: 4",
    "public_key=ssh-ed25519",
    "if (password == null) return",
    "std::string token; token::parse()",
    REDACTED,
    f"password={REDACTED}",
    f'{{"token":"{REDACTED}"}}',
    f"Authorization: Bearer {REDACTED}",
    f"postgres://{REDACTED}@db:5432/app",
]
