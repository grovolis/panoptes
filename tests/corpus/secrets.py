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

# --- gaps found in review -----------------------------------------------------------------
# Short secrets with nothing about their shape to give them away: the case that a rule judging
# a value by how it looks lets through.
SHORT = "letmein" + "now"
SHORT_2 = "Sword" + "fish"
SHORT_3 = "s3" + "cr"
SHORT_4 = "Zq_" + "Pw-Lx"
SHORT_5 = "KfQx" + "PzLm.nWt"
SHORT_HEX = "dead" + "beef"
URL_PASSWORDS = ("pa/ss" + "a1b2", "p?ss" + "a1b2", "p#ss" + "a1b2")
GOOGLE = "AIza" + _body("FakeKey0_-", 35)
GITLAB = "glpat" + "-" + _body("Fake0", 20)
NPM = "npm" + "_" + _body("Fake0", 36)
HUGGING_FACE = "hf" + "_" + _body("FakeHf", 34)
DOCKER_PAT = "dckr" + "_pat_" + _body("Fake0-", 27)
GROQ = "gsk" + "_" + _body("FakeGroq0", 52)
XAI = "xai" + "-" + _body("FakeXai0", 80)
FIREWORKS = "fw" + "_" + _body("FakeFw0", 24)
TOGETHER = "tgp" + "_v1_" + _body("FakeTo0-", 43)
SENDGRID = "SG" + "." + _body("FakeSg0", 22) + "." + _body("FakeSg1-", 43)
DIGITALOCEAN = "dop" + "_v1_" + _body("0f", 64)
DIGITALOCEAN_OAUTH = "doo" + "_v1_" + _body("1e", 64)
SHOPIFY = "shpat" + "_" + _body("2d", 32)
SHOPIFY_SHARED = "shpss" + "_" + _body("3c", 32)
AGE_KEY = "AGE" + "-SECRET-KEY-1" + _body("FAKEQ0", 58)
TELEGRAM = "1" * 9 + ":" + _body("FakeBot0_", 35)
# Panoptes's own: an owner token, an access token, a refresh token and an authorisation code.
PANOPTES_OWNER = "pno" + "_" + _body("FakeOwner0-_", 43)
PANOPTES_ACCESS = "pna" + "_" + _body("FakeAccess1_-", 43)
PANOPTES_REFRESH = "pnr" + "_" + _body("FakeRefresh2", 43)
PANOPTES_CODE = "pnc" + "_" + _body("-FakeCode3", 43)
PANOPTES_TOKENS = (PANOPTES_OWNER, PANOPTES_ACCESS, PANOPTES_REFRESH, PANOPTES_CODE)
SLACK_HOOK_PATH = "T" + "0" * 8 + "/B" + "0" * 8 + "/" + _body("Fake", 24)
DISCORD_HOOK_PATH = "1" * 18 + "/" + _body("Fake0-", 68)
OPENROUTER_STYLE = "sk" + "-or-v1-" + _body("0f", 64)
SERVICE_ACCOUNT_STYLE = "sk" + "-svcacct-" + _body("Fake3_", 48)
SMTP_PLAIN = "AGZha2UAbm90LXJl" + "YWwtcGFzcw=="  # base64 of NUL, a user, NUL, a password
LONG_TOKEN = "tk" + _body("A7f", 30)
# Built, like the secrets, so that a scanner's rule for a logged curl command with credentials
# does not match the lines below.
CURL = "cu" + "rl"

# A value that only a rule about the value's shape would keep: each line is a structure dump,
# a pair with no space after its separator, a cookie header, or a line with a prefix.
SHORT_VALUE_CASES: list[tuple[str, list[str]]] = [
    (f"level=info token:{SHORT}", [SHORT]),
    (f"ERROR token:{SHORT}", [SHORT]),
    (f"&{{Host:db User:app Token:{SHORT}}}", [SHORT]),
    (f"{{Host:db Session:{SHORT} Port:5432}}", [SHORT]),
    (f"main.Config{{Addr:x Auth:{SHORT}}}", [SHORT]),
    (f"{{user: a, token: {SHORT}}}", [SHORT]),
    (f"request header Cookie: {SHORT}", [SHORT]),
    (f"web | cookie: {SHORT_HEX}", [SHORT_HEX]),
    (f"2026-11-10T03:04:05Z INFO app token: {SHORT[:7]}", [SHORT[:7]]),
    (f"[mqtt] auth: {SHORT_2}", [SHORT_2]),
    (f"INFO session: {SHORT_5}", [SHORT_5]),
    (f"api_1 | token: {SHORT_3}", [SHORT_3]),
    (f"2026-11-10 WARN Token:{SHORT_4}", [SHORT_4]),
    (f"received token: {SHORT[:6]}", [SHORT[:6]]),
    (f"user=bob token: {SHORT}", [SHORT]),
    (f"websocket signature: {SHORT_4}", [SHORT_4]),
    (f"Error auth: {SHORT}", [SHORT]),
    (f"auth token: {SHORT_2}secret", [SHORT_2]),
]

# Diagnostics that a sensitive word appears in, but that hold no secret.
ORDINARY_DIAGNOSTICS: list[str] = [
    "auth: token is expired",
    "auth=None",
    "session=None",
    "token=null",
    "session: null",
    "cookie: none",
    "auth: required",
    "auth: disabled",
    "Authorization: none",
    "token: expired",
    "Session: expired",
    "Signature: invalid",
    "invalid token: signature has expired",
    "sessions=12 cookies=4 tokens=9",
    "secrets: 3 loaded, 0 failed",
    "password_changed_at=2026-01-02",
    "password_changed_at=2026-01-02T03:04:05Z",
    "auth_url=https://keystone.example.invalid/v3",
    "token_url=https://idp.example.invalid/oauth/token",
    "password_strength=weak",
    "auth_method=basic",
    "secret_name=db-credentials",
    "exec: app --auth-mode token --session-ttl 30",
    "exec: app --pass-through --token-ttl 3600",
    "tokenizer: loaded 32000 tokens",
    "keyboard layout: us",
    "monkey patching enabled",
]

# Credentials in URLs whose password has a character that ends a URL's authority.
URL_CASES: list[tuple[str, list[str]]] = [
    (f"postgres://app:{URL_PASSWORDS[0]}@db:5432/x", [URL_PASSWORDS[0]]),
    (f"postgres://u:{URL_PASSWORDS[1]}@db/x", [URL_PASSWORDS[1]]),
    (f"postgres://u:{URL_PASSWORDS[2]}@db/x", [URL_PASSWORDS[2]]),
    (f"dsn 'redis://:pa ss{SHORT_3}@cache' rejected", [SHORT_3]),
    (f'dsn "redis://:pa\'ss{SHORT_3}@cache" rejected', [SHORT_3]),
]

# Containers under a sensitive key: every scalar inside goes, whatever its own key.
CONTAINER_CASES: list[tuple[str, list[str]]] = [
    (f'"credentials": {{"user": "app", "value": "{SHORT}"}}', [SHORT]),
    (f"password: ['{SHORT}']", [SHORT]),
    (f"token: {{{SHORT}}}", [SHORT]),
    (f"secret=[{SHORT}, {SHORT_2}", [SHORT, SHORT_2]),
    (f'"Authorization":["Bearer {SHORT}"]', [SHORT]),
    (f"map[Authorization:[Bearer {SHORT}] Accept:[*/*]]", [SHORT]),
]

COOKIE_CASES: list[tuple[str, list[str]]] = [
    (f"cookie=sid={SHORT}; theme=dark", [SHORT]),
    (f'{{"Cookie": "sid={SHORT}; theme=dark"}}', [SHORT]),
    (f"Set-Cookie2: sid={SHORT}; Version=1", [SHORT]),
    (f"X-Forwarded-Cookie: sid={SHORT}", [SHORT]),
    (f"http_cookie=sid={SHORT}; lang=en", [SHORT]),
]

# A token of fixed length directly followed by another: the second must go in the same pass.
ADJACENT_TOKEN_CASES: list[tuple[str, list[str]]] = [
    (AWS_KEY_ID + AWS_SESSION_KEY_ID, [AWS_KEY_ID, AWS_SESSION_KEY_ID]),
    (AWS_KEY_ID + OPENAI_STYLE, [AWS_KEY_ID, OPENAI_STYLE[3:]]),
    (AWS_KEY_ID + GITHUB_PAT_CLASSIC, [AWS_KEY_ID, GITHUB_PAT_CLASSIC[4:]]),
    (AWS_KEY_ID + JWT, [AWS_KEY_ID, JWT.split(".")[1], JWT.split(".")[2]]),
]

# Exposures beyond the first list.
MORE_CASES: list[tuple[str, list[str]]] = [
    (f"exec: {CURL} -s -u alice:{SHORT} https://api.example.invalid", [SHORT]),
    (f"exec: {CURL} --user alice:{SHORT} https://api.example.invalid", [SHORT]),
    (f"exec: redis-cli -a {SHORT} ping", [SHORT]),
    (f"exec: sshpass -p {SHORT} ssh backup@nas", [SHORT]),
    (f"exec: mysql -uroot -p{SHORT} app", [SHORT]),
    (f"exec: mysqldump -u root -p {SHORT} app", [SHORT]),
    (f"exec: mosquitto_pub -h broker -u ha -P {SHORT} -t x", [SHORT]),
    (f"<password>{SHORT}</password>", [SHORT]),
    (f'<input type="password" name="pw" value="{SHORT}">', [SHORT]),
    (f'<input name="api_token" value="{SHORT}">', [SHORT]),
    (f"Token {LONG_TOKEN}", [LONG_TOKEN]),
    (f"invalid_grant: refresh_token {LONG_TOKEN} revoked", [LONG_TOKEN]),
    (f"API key {BLOB} is invalid", [BLOB]),
    (f"C: AUTH PLAIN {SMTP_PLAIN}", [SMTP_PLAIN]),
    (f"creds {AWS_KEY_ID}:{AWS_SECRET}", [AWS_KEY_ID, AWS_SECRET]),
    (f"key {GOOGLE} rejected", [GOOGLE]),
    (f"gitlab {GITLAB}", [GITLAB]),
    (f"npm token {NPM}", [NPM]),
    (f"hub {HUGGING_FACE}", [HUGGING_FACE]),
    (f"docker login with {DOCKER_PAT}", [DOCKER_PAT]),
    (f"config loaded: provider=groq key {GROQ}", [GROQ]),
    (f"XAI_KEY {XAI} loaded", [XAI]),
    (f"client init {FIREWORKS}", [FIREWORKS]),
    (f"FIREWORKS_API_KEY loaded: {FIREWORKS}.", [FIREWORKS]),
    (f"token {FIREWORKS}.Done", [FIREWORKS]),
    (f"key was {FIREWORKS}. Next request in 5 s", [FIREWORKS]),
    (f"key {FIREWORKS}.bak written", [FIREWORKS]),
    (f"client init {TOGETHER}", [TOGETHER]),
    (f"mailer configured with {SENDGRID}", [SENDGRID]),
    (f"doctl auth init --context home {DIGITALOCEAN}", [DIGITALOCEAN]),
    (f"oauth {DIGITALOCEAN_OAUTH} issued", [DIGITALOCEAN_OAUTH]),
    (f"shop client {SHOPIFY} {SHOPIFY_SHARED}", [SHOPIFY, SHOPIFY_SHARED]),
    (f"# created: 2027-01-15\n{AGE_KEY}", [AGE_KEY]),
    # A tracker's key in the query of a feed a reverse proxy logs.
    (f'"GET /rss?passkey={HEX}&cat=4 HTTP/1.1" 200', [HEX]),
    # URL-encoded bodies and queries, decoded once before they are read.
    (f"POST /login body=user%3Dbob%26password%3D{SHORT}", [SHORT]),
    (f"forwarded header Authorization%3A%20Bearer%20{OPAQUE}", [OPAQUE]),
    # A tool's password flag whose value is a key, and what its separator gives.
    (f"mysql -p 'token' = '{SHORT}'", [SHORT]),
    # A share mounted by address with no scheme.
    (f"mount -t cifs //bob:{PASSWORD}@nas/media /mnt/media", [PASSWORD]),
    (f"POST https://api.telegram.org/bot{TELEGRAM}/sendMessage", [TELEGRAM]),
    (f"POST https://hooks.slack.com/services/{SLACK_HOOK_PATH}", [SLACK_HOOK_PATH]),
    (f"POST https://discord.com/api/webhooks/{DISCORD_HOOK_PATH}", [DISCORD_HOOK_PATH]),
    (f"provider rejected {OPENROUTER_STYLE}", [OPENROUTER_STYLE]),
    (f"provider rejected {SERVICE_ACCOUNT_STYLE}", [SERVICE_ACCOUNT_STYLE]),
    (f"retrying with Bearer {SHORT}", [SHORT]),
    (f"retrying with basic {BASIC}", [BASIC]),
    (f"retrying with Basic {BASIC[:-4]}", [BASIC[:-4]]),
]

# Near misses for the rules above.
MORE_KEEP: list[str] = [
    "exec: docker run -u 1000:1000 -p 8080:80 app",
    "exec: nginx -p /etc/nginx -g daemon off;",
    "exec: mysql -u root -h db app",
    "exec: curl -s https://api.example.invalid/v1",
    "<username>alice</username>",
    '<input type="text" name="user" value="alice">',
    "Token expired, requesting a new one",
    "refresh_token rotation complete",
    "S: 334 VXNlcm5hbWU6",
    "C: AUTH LOGIN",
    "250-AUTH PLAIN LOGIN CRAM-MD5",
    "bearer of bad news",
    "https://hooks.example.invalid/services/x",
    "build 1234567890 finished at 12:00",
    "https://host.example.invalid/path/user@example.invalid",
    "https://host.example.invalid:8443/path/user@example.invalid",
]

CASES += [
    *SHORT_VALUE_CASES,
    *URL_CASES,
    *CONTAINER_CASES,
    *COOKIE_CASES,
    *ADJACENT_TOKEN_CASES,
    *MORE_CASES,
]
KEEP += [*ORDINARY_DIAGNOSTICS, *MORE_KEEP]

# Every token that is recognised by its shape alone, at full length, for the generated tests.
SHAPED_TOKENS: tuple[str, ...] = (
    AWS_KEY_ID,
    AWS_SESSION_KEY_ID,
    f"{AWS_KEY_ID}:{AWS_SECRET}",
    GITHUB_PAT_CLASSIC,
    GITHUB_OAUTH,
    GITHUB_USER,
    GITHUB_SERVER,
    GITHUB_REFRESH,
    GITHUB_PAT_FINE,
    SLACK_BOT,
    SLACK_USER,
    OPENAI_STYLE,
    ANTHROPIC_STYLE,
    STRIPE_STYLE,
    OPENROUTER_STYLE,
    SERVICE_ACCOUNT_STYLE,
    JWT,
    HA_TOKEN,
    GOOGLE,
    GITLAB,
    NPM,
    HUGGING_FACE,
    DOCKER_PAT,
    GROQ,
    XAI,
    FIREWORKS,
    TOGETHER,
    SENDGRID,
    DIGITALOCEAN,
    SHOPIFY,
    AGE_KEY,
    TELEGRAM,
    *PANOPTES_TOKENS,
)

# A credential after a scheme word, followed directly by a character that does not continue it.
CREDENTIAL_FOLLOWERS = (":", "|", "<", "\\", "%", "&", "?", "#", "=x")
SCHEME_CASES: list[tuple[str, list[str]]] = [
    *((f"retry Bearer {OPAQUE}{after}tail", [OPAQUE]) for after in CREDENTIAL_FOLLOWERS),
    *((f"retry Basic {BASIC}{after}tail", [BASIC]) for after in CREDENTIAL_FOLLOWERS),
]

# Under a sensitive key, values that look like keys.
KEY_LOOKING_CASES: list[tuple[str, list[str]]] = [
    (f"password: [{SHORT}=]", [SHORT]),
    (f"credentials: {{{SHORT}: }}", [SHORT]),
    (f"token: [{SHORT}==, {SHORT_2}:x]", [SHORT, SHORT_2]),
    (f"secret: {{{SHORT}=}}", [SHORT]),
    (f'secret: {{"user": "a", {SHORT}: 1}}', [SHORT]),
]

# Tools called by a path, or after a prefix.
TOOL_PATH_CASES: list[tuple[str, list[str]]] = [
    (f"exec: /usr/bin/mysql -p{SHORT} app", [SHORT]),
    (f"exec: /usr/local/bin/redis-cli -a {SHORT} ping", [SHORT]),
    (f"exec: ./{CURL} -u a:{SHORT} https://x.example.invalid", [SHORT]),
    (f"exec: sudo /usr/bin/sshpass -p {SHORT} ssh host", [SHORT]),
    (f"exec: env MYSQL_HOST=db mysql -p{SHORT}", [SHORT]),
    (f"command: redis-cli -a {SHORT}", [SHORT]),
]
TOOL_PATH_KEEP: list[str] = [
    "tail /var/log/mysql/error.log -p",
    f"exec: {CURL}-config -u a:b",
    f"exec: my{CURL} -u a:b",
]

CASES += [*SCHEME_CASES, *KEY_LOOKING_CASES, *TOOL_PATH_CASES]
KEEP += TOOL_PATH_KEEP
# A firmware file named like a Fireworks key, which goes on into its extension.
KEEP += [
    f"loading /lib/firmware/fw_{_body('8a1f2c3d4e5f6071', 24)}.bin for wlan0",
    f"direct firmware load for iwlwifi/fw_{_body('9b2e3d4c5f6a7180', 28)}.UCODE failed",
]

# --- one model for every rule -------------------------------------------------------------
SHORT_6 = "Qv7r" + "Tp2x"
SHORT_7 = "mElon" + "8Ki"
# Base64 with one character of padding, which a cookie rule can take for a cookie's name.
PADDED_ONE = "c2Vzc2lvbj" + "EyMzQ1Njc4OQ="
BASIC_SHORT = "YWJjOm" + "RlZg"  # base64 with no digit and no padding
BASIC_PLAIN = "dXNlcjpw" + "YXNz"

# Two tokens with nothing between them: no part of either may be left.
TOUCHING_CASES: list[tuple[str, list[str]]] = [
    (GITHUB_PAT_CLASSIC + GITHUB_OAUTH, [GITHUB_PAT_CLASSIC[4:], GITHUB_OAUTH[4:]]),
    (NPM + NPM, [NPM[4:]]),
    (HUGGING_FACE + HUGGING_FACE, [HUGGING_FACE[3:]]),
    (STRIPE_STYLE + OPENAI_STYLE, [STRIPE_STYLE[8:], OPENAI_STYLE[8:]]),
    (GITLAB + HUGGING_FACE, [GITLAB[6:], HUGGING_FACE[3:]]),
    (JWT + HA_TOKEN, [JWT.split(".")[1], HA_TOKEN.split(".")[1], HA_TOKEN.split(".")[2]]),
    (f"{AWS_KEY_ID}:{AWS_SECRET}{GITHUB_PAT_CLASSIC}", [AWS_SECRET, GITHUB_PAT_CLASSIC[4:]]),
    (f"{AWS_KEY_ID}:{AWS_SECRET}{AWS_SESSION_KEY_ID}:{AWS_SECRET}", [AWS_SECRET]),
    (TELEGRAM + TELEGRAM, [TELEGRAM[10:]]),
    (GITHUB_PAT_CLASSIC + TELEGRAM, [GITHUB_PAT_CLASSIC[4:], TELEGRAM[10:]]),
    (f"x{AWS_KEY_ID}{AWS_SESSION_KEY_ID}", [AWS_KEY_ID, AWS_SESSION_KEY_ID]),
]

# A sensitive word, a blank and a long token, followed by a character that is not a blank.
WORD_THEN_TOKEN_CASES: list[tuple[str, list[str]]] = [
    (f'msg="refresh_token {LONG_TOKEN}"', [LONG_TOKEN]),
    (f"('api key {BLOB}')", [BLOB]),
    (f"Token {LONG_TOKEN}: rejected", [LONG_TOKEN]),
    (f"access_token {LONG_TOKEN}|200", [LONG_TOKEN]),
    *((f"session {LONG_TOKEN}{mark}", [LONG_TOKEN]) for mark in "!\"#$%&'(*:<>?@[\\^{|"),
]

# Command lines that one tool's flags do not cover, or that are not written as a shell would.
TOOL_CASES: list[tuple[str, list[str]]] = [
    (f"redis-cli -a x && /usr/bin/{CURL} -u a:{SHORT_6} y", [SHORT_6]),
    (f"{CURL} -su a:{SHORT_6} https://x.example.invalid", [SHORT_6]),
    (f'"/usr/bin/mysql" -p{SHORT_6}', [SHORT_6]),
    (f"/usr/bin/{CURL}.exe -u a:{SHORT_6}", [SHORT_6]),
    (f"C:\\tools\\{CURL}.exe -u a:{SHORT_6}", [SHORT_6]),
    (f"sshpass -p '{SHORT_6} {SHORT_7}' ssh host", [SHORT_6, SHORT_7]),
    (f"mysql -uroot -p'{SHORT_6} x'", [SHORT_6]),
    (f"Command '['mysql', '-p{SHORT_6}']' returned non-zero exit status 1", [SHORT_6]),
    (f'args=["{CURL}", "-u", "a:{SHORT_6}"]', [SHORT_6]),
    (f"docker login -u deploy -p {SHORT_6} registry.example.invalid", [SHORT_6]),
]
TOOL_KEEP: list[str] = [
    "redis-cli ping && nginx -p /etc/nginx",
    "mysql -e 'select 1' | docker run -p 8080:80 app",
    "docker run -p 8080:80 app login",
]

# `basic` in lower case, and SMTP authentication in any case.
LOWER_CASE_CASES: list[tuple[str, list[str]]] = [
    (f"proxy sent basic {BASIC_PLAIN}", [BASIC_PLAIN]),
    (f"basic {BASIC_SHORT}", [BASIC_SHORT]),
    (f"BASIC {BASIC_SHORT}", [BASIC_SHORT]),
    (f"auth plain {SMTP_PLAIN}", [SMTP_PLAIN]),
    (f"Auth Plain {SMTP_PLAIN}", [SMTP_PLAIN]),
    (f"auth login {BASIC_PLAIN}", [BASIC_PLAIN]),
    (f"send: 'AUTH PLAIN {BASIC_PLAIN}=\\r\\n'", [BASIC_PLAIN]),
]
LOWER_CASE_KEEP: list[str] = [
    "auth login failed for bob",
    "basic setup complete",
    "sending basic auth header",
]

# A scheme word before a separator: the separator is not a credential.
SCHEME_SEPARATOR_CASES: list[tuple[str, list[str]]] = [
    (f"auth.bearer = {SHORT_6}", [SHORT_6]),
    (f"token.bearer = {SHORT_6}", [SHORT_6]),
    (f"proxy.auth.Basic = {SHORT_6}", [SHORT_6]),
    (f'Basic = "{SHORT_6}"', [SHORT_6]),
]
# A scheme word before a pair: the value of the pair goes, whatever its name.
SCHEME_PAIR_CASES: list[tuple[str, list[str]]] = [
    (f"Bearer api_key: {SHORT_6}", [SHORT_6]),
    (f"BEARER client_secret: {SHORT_6}", [SHORT_6]),
    (f'WARN Bearer access_token="{SHORT_6}" rejected', [SHORT_6]),
    (f"scheme Bearer session_id = {SHORT_6}", [SHORT_6]),
    (f"Bearer x={SHORT_6}", [SHORT_6]),
    (f"Bearer user={SHORT_6}", [SHORT_6]),
    (f"Bearer expires_in={SHORT_6}", [SHORT_6]),
    (f"Bearer abc%2F{SHORT_6}", [SHORT_6]),
    (f'Bearer "{SHORT_6}"', [SHORT_6]),
    (f"Bearer: {SHORT_6}", [SHORT_6]),
    (f"Bearer\u00a0{SHORT_6}", [SHORT_6]),
    (f'{{"bearer": "{SHORT_6}"}}', [SHORT_6]),
    (f"bearer token {SHORT_6} was rejected", [SHORT_6]),
]

# A cookie value that ends in padding is not a cookie's name.
PADDED_COOKIE_CASES: list[tuple[str, list[str]]] = [
    (f"session_cookie={PADDED_ONE}", [PADDED_ONE[:-1]]),
    (f"remember_cookie = {PADDED_ONE}", [PADDED_ONE[:-1]]),
    (f'"cookie": "{PADDED_ONE}"', [PADDED_ONE[:-1]]),
    (f"auth_cookie={SHORT_6}=", [SHORT_6]),
    (f"Cookie: {PADDED_ONE}", [PADDED_ONE[:-1]]),
    (f"session_cookie={PADDED_ONE} user=bob", [PADDED_ONE[:-1]]),
]

# After a secret key, a value that is an ordinary word is still a value.
ORDINARY_VALUE_CASES: list[tuple[str, list[str]]] = [
    ("password: server", ["server"]),
    ("INFO password: user", ["user"]),
    ("secret: refresh", ["refresh"]),
    ("api_key: client", ["client"]),
    ("client_secret: valid", ["valid"]),
    ('{"password": "session"}', ["session"]),
    ("password=token", ["token"]),
    ("pwd=yes", ["yes"]),
    ("password=no", ["=no"]),
    ("session=jwt", ["jwt"]),
]

# An ordinary first word does not let the rest of a value through.
ORDINARY_FIRST_WORD_CASES: list[tuple[str, list[str]]] = [
    (f"token: user {SHORT_6}", [SHORT_6]),
    (f"password: is {SHORT_6}", [SHORT_6]),
    (f"X-Api-Key: the {SHORT_6}", [SHORT_6]),
    (f"auth: failed, {SHORT_6}", [SHORT_6]),
    (f"session_id: expired {SHORT_6}", [SHORT_6]),
]

# A password that starts with digits before a `/` or `#` is not a port.
DIGIT_PASSWORD_CASES: list[tuple[str, list[str]]] = [
    (f"amqp://guest:2024/{SHORT_6}@rabbit", [SHORT_6]),
    (f"redis://u:1234#{SHORT_6}@cache.example.invalid", [SHORT_6]),
    (f'x="sftp://u:{SHORT_6}\\"q@host.example.invalid"', [SHORT_6]),
]

# Ways of writing a pair that no earlier rule read.
NEW_SHAPE_CASES: list[tuple[str, list[str]]] = [
    (f"config['password'] = '{SHORT_6}'", [SHORT_6]),
    (f'env["DB_PASSWORD"]="{SHORT_6}"', [SHORT_6]),
    (f"password=b'{SHORT_6}'", [SHORT_6]),
    (f'{{"password": b"{SHORT_6}"}}', [SHORT_6]),
    (f'password: Some("{SHORT_6}")', [SHORT_6]),
    (f'password = """{SHORT_6}"""', [SHORT_6]),
    (f'password = """\n{SHORT_6}\n"""', [SHORT_6]),
    (f'<property name="password" value="{SHORT_6}"/>', [SHORT_6]),
    (f'<add key="password" value="{SHORT_6}"/>', [SHORT_6]),
    (f'<input name="token" value="{SHORT_6}">', [SHORT_6]),
    (f"<password>\n  {SHORT_6}\n</password>", [SHORT_6]),
    (f'"password": [\n "{SHORT_6}"\n]', [SHORT_6]),
    (f'"credentials": {{\n "value": "{SHORT_6}"}}', [SHORT_6]),
    (f"password:\n  - {SHORT_6}", [SHORT_6]),
    (f"credentials:\n  value: {SHORT_6}", [SHORT_6]),
    (f"secrets:\n- {SHORT_6}\n- {SHORT_7}\nnext: 1", [SHORT_6, SHORT_7]),
    (f'api_keys: {{"{SHORT_6}": "service"}}', [SHORT_6]),
    (f"api_keys:\n  {SHORT_6}: service", [SHORT_6]),
    (f'"token": ["{SHORT_6}":]', [SHORT_6]),
    (f'password="{SHORT_6}"{SHORT_7}', [SHORT_6, SHORT_7]),
]
NEW_SHAPE_KEEP: list[str] = [
    '<property name="timeout" value="30"/>',
    "description:\n  - plain text\n  - more",
    'could not read token:\n  File "app.py", line 3, in main',
    f"pulled nginx:1.25@sha256:{HEX}{HEX}",
    'WWW-Authenticate: Basic realm="example", charset="UTF-8"',
    "authenticated=true authenticate=false",
]

ROUND_2_CASES = [
    *TOUCHING_CASES,
    *WORD_THEN_TOKEN_CASES,
    *TOOL_CASES,
    *LOWER_CASE_CASES,
    *SCHEME_SEPARATOR_CASES,
    *SCHEME_PAIR_CASES,
    *PADDED_COOKIE_CASES,
    *ORDINARY_FIRST_WORD_CASES,
    *DIGIT_PASSWORD_CASES,
    *NEW_SHAPE_CASES,
]
ROUND_2_KEEP = [*TOOL_KEEP, *LOWER_CASE_KEEP, *NEW_SHAPE_KEEP]
CASES += ROUND_2_CASES
KEEP += ROUND_2_KEEP

# A credential that a rule before the pair rule reads to the next blank, with a second secret
# glued on behind a separator that has blanks around it, a scheme word or a flag.
GLUED_CASES: list[tuple[str, list[str]]] = [
    (f"AUTH PLAIN {SHORT_6},password = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"AUTH PLAIN {SHORT_6}password = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: {CURL} -u a:{SHORT_6},password = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: {CURL} -u a:{SHORT_6},Bearer {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: mysql -p{SHORT_6},token = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: mysql -p{SHORT_6},token : {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: mysql -p{SHORT_6};api_key := {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"exec: mysql -p{SHORT_6}|api_key => {SHORT_7}", [SHORT_6, SHORT_7]),
    (f'exec: mysql -p{SHORT_6},"api_key" = "{SHORT_7}"', [SHORT_6, SHORT_7]),
    (f"ALTER USER app PASSWORD '{SHORT_6}'password = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"ALTER USER app PASSWORD '{SHORT_6}'Bearer {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"--password {SHORT_6},secret = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"Bearer {SHORT_6},api_key = {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"Bearer 'api_key' = '{SHORT_7}'", [SHORT_7]),
    (f"exec: mysql -p password = {SHORT_7}", [SHORT_7]),
    (f"exec: mysql -pAuthorization: expired --password {SHORT_7}", [SHORT_7]),
    (f"Bearer :token --api-key {SHORT_7}", [SHORT_7]),
    # A header written over two lines: the scheme word starts a line of its own.
    (f"authorization=\nBearer {SHORT_7}", [SHORT_7]),
    (f"Authorization: \nBearer {SHORT_7}", [SHORT_7]),
    # The next password flag of the same tool is a flag, not the word a value names.
    (f"{CURL} -s -u admin:basic -u bob:{SHORT_7} http://h", [SHORT_7]),
    (f"{CURL} -u admin:basic --proxy-user bob:{SHORT_7} http://h", [SHORT_7]),
    (f"{CURL} -u a:b,Bearer ok -u c:{SHORT_7}", [SHORT_7]),
    (f"{CURL} -u a:b,password = -u c:{SHORT_7}", [SHORT_7]),
    (f"{CURL} -u a:b,--password -u c:{SHORT_7}", [SHORT_7]),
    (f"{CURL} -u a:b,password: ok -u c:{SHORT_7}", [SHORT_7]),
    (f"redis-cli -a xbearer host -a {SHORT_7}", [SHORT_7]),
    (f"mysql -pxbasic redis-cli -a {SHORT_7}", [SHORT_7]),
    (f"AUTH PLAIN xBearer ok AUTH PLAIN {SHORT_7}", [SHORT_7]),
    # A separator on its own is never the value.
    (f"--api-key ]Bearer name PASSWORD := {SHORT_7}", [SHORT_7]),
    # A value after a flag that another rule reached goes even when it is an ordinary word,
    # and `auth` or `identified` is a value unless SMTP or SQL reads it there.
    ("AUTH PLAIN x,--password refused", ["refused"]),
    ("Bearer --password refused", ["refused"]),
    ("AUTH PLAIN --token refused", ["refused"]),
    (f"exec: {CURL} -u a:b,token: identified secret", ["identified"]),
    (f"exec: {CURL} -u a:b,password = auth more", ["auth"]),
]
CASES += GLUED_CASES

# Realistic command lines and messages built around a password change or a second credential.
# The old password is one a tutorial would use, often a word that also names a secret, and the
# new secret after it must go whatever the old one looks like.
NEW_SECRET = "S2SECRET" + "x9"
OLD_PASSWORDS = (
    "password", "Password1", "secret", "mypassword", "P@ssw0rd", "root", "changeme", "admin",
    "passw0rd", "letmein", "dbpassword", "MyPassword2024", "token", "apikey", "rootpassword",
    "old_password", "'password'", '"secret"',
)  # fmt: skip
CHANGE_FORMS = (
    "mysqladmin -u root -p{old} password '{new}'",
    'mysqladmin -u root -p{old} password "{new}"',
    "mysqladmin -uroot -p{old} -h db password '{new}'",
    "mariadb-admin -u root -p{old} password '{new}'",
    f"{CURL} -u admin:{{old}} -H 'Authorization: Bearer {{new}}' http://h",
    "mysql -u root -p{old} -e \"ALTER USER root IDENTIFIED BY '{new}'\"",
    "psql -c \"ALTER USER app PASSWORD '{new}'\" --password {old}",
    "app --password {old} password '{new}'",
    "app --secret {old} --password '{new}'",
)
REALISTIC_CASES: list[tuple[str, list[str]]] = [
    (form.format(old=old, new=NEW_SECRET), [NEW_SECRET])
    for form in CHANGE_FORMS
    for old in OLD_PASSWORDS
]
REALISTIC_CASES += [
    (line, [NEW_SECRET])
    for line in (
        f"mysqladmin -u root -ppassword password '{NEW_SECRET}'",
        f"Running: docker exec db mysqladmin -uroot -ppassword password '{NEW_SECRET}'",
        f"mysql -uroot -ppassword -e \"ALTER USER 'app'@'%' IDENTIFIED BY '{NEW_SECRET}'\"",
        f"mysql -uroot -ppassword -e \"SET PASSWORD FOR app = '{NEW_SECRET}'\"",
        f"mysql -uroot -ptoken mydb -p{NEW_SECRET}",
        f"{CURL} -u admin:password --proxy-user bob:{NEW_SECRET} http://h",
        f"{CURL} -u admin:secret -U bob:{NEW_SECRET} http://h",
        f"redis-cli -a secret -h db -a {NEW_SECRET}",
        f"docker login -u bob -p password r.example.org && docker login -u bob -p {NEW_SECRET} o",
        f"mongosh -u admin -p password --authenticationDatabase admin mongodb://u:{NEW_SECRET}@h/db",
        f"{CURL} -u admin:password -d 'password={NEW_SECRET}' http://h",
        f"mysql -ppassword --password={NEW_SECRET}",
        f"app --password secret --token {NEW_SECRET}",
        f"app --password token --api-key {NEW_SECRET}",
        f"app --api-key password --token={NEW_SECRET}",
        f"--password Bearer {NEW_SECRET}",
        f"app --password secret Bearer {NEW_SECRET}",
        f"app --token password = {NEW_SECRET}",
        f"app --password secret password: {NEW_SECRET}",
        f"--password password password '{NEW_SECRET}'",
        f"export PGPASSWORD=password; psql -c \"ALTER ROLE app PASSWORD '{NEW_SECRET}'\"",
        f"http --auth-type bearer --auth {NEW_SECRET} https://api.example.org",
        f"Bearer --api-key {NEW_SECRET} --region eu",
    )
]

# A token-class key that is a name and ends its line takes the indented lines after it, as a
# secret key does. A word of a sentence that ends in a colon does not: what follows it is a
# stack trace.
TOKEN_BLOCK_CASES: list[tuple[str, list[str]]] = [
    (f"refresh_token:\n  {SHORT_6}", [SHORT_6]),
    (f"access_token:\n  {SHORT_6}", [SHORT_6]),
    (f"session_id:\n    {SHORT_6}\nnext: 1", [SHORT_6]),
    (f"sessionId:\n  - {SHORT_6}\n  - {SHORT_7}", [SHORT_6, SHORT_7]),
    (f"X-Auth-Token:\n\t{SHORT_6}", [SHORT_6]),
    (f"Cookie:\n  {SHORT_6}", [SHORT_6]),
    (f"Set-Cookie:\n  {SHORT_6}", [SHORT_6]),
    (f"oauth_token :\n  value: {SHORT_6}", [SHORT_6]),
    (f"ERROR failed to renew refresh_token:\n  {SHORT_6}", [SHORT_6]),
    (f"ERROR invalid settings: access_token:\n  {SHORT_6}", [SHORT_6]),
    (f"2026-11-10 10:00:00 WARN [auth] Cookie:\n  {SHORT_6}", [SHORT_6]),
]
TOKEN_BLOCK_KEEP: list[str] = [
    'could not read session:\n  File "app.py", line 3, in main',
    'ERROR could not read auth:\n  File "app.py", line 3, in main',
    'ERROR failed to load key:\n  File "app.py", line 3, in main',
    'ERROR could not read refresh_token: connection refused\n  File "app.py", line 3',
]

# A value in CDATA under a secret tag that is closed on its line, which is read as it always was.
CDATA_CASES: list[tuple[str, list[str]]] = [
    (f"<password><![CDATA[{SHORT_6}]]></password>", [SHORT_6]),
    (f"ERROR could not parse <secret><![CDATA[{SHORT_6}]]></secret>", [SHORT_6]),
    (f'<entry key="password"><![CDATA[{SHORT_6}]]></entry>', [SHORT_6]),
]
CDATA_KEEP: list[str] = [
    "<password><![CDATA[]]></password>",
    "<name><![CDATA[Vec<Token>]]></name>",
    "expected <password><![CDATA[",
]
CASES += [*TOKEN_BLOCK_CASES, *CDATA_CASES]
KEEP += [*TOKEN_BLOCK_KEEP, *CDATA_KEEP]

# A bare value runs to the next blank, so the next pair glued to it by a quote or a comma is
# inside it. That pair's own value may hold blanks and run past the first one's end, and none
# of it may be left behind.
_PHRASE = " ".join(PHRASE_WORDS[:3])
SWALLOWED_PAIR_CASES: list[tuple[str, list[str]]] = [
    (f'{{"uri":"/x?token={OPAQUE}","password":"{_PHRASE}"}}', [OPAQUE, *PHRASE_WORDS[:3]]),
    (f'GET /x?token={OPAQUE}","password":"{_PHRASE}"', [OPAQUE, *PHRASE_WORDS[:3]]),
    (f"token={OPAQUE},password={PASSWORD}", [OPAQUE, PASSWORD]),
    (f"token={OPAQUE},password='{_PHRASE}' user=bob", [OPAQUE, *PHRASE_WORDS[:3]]),
    (f'retry password: {OPAQUE},"token":"{_PHRASE}"', [OPAQUE, *PHRASE_WORDS[:3]]),
    (f'Bearer {OPAQUE},\\"password\\":\\"{_PHRASE}\\"', [OPAQUE, *PHRASE_WORDS[:3]]),
]
CASES += SWALLOWED_PAIR_CASES
