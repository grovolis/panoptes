# Panoptes push relay

The relay passes a hub's notifications on to Apple's push service (APNs), so that a hub never holds
Apple's signing key. It runs as a Cloudflare Worker, `panoptes-push`, operated by the project.

The relay is blind. For each push it sees a device token and an opaque blob: the alert, sealed by
the hub to the device's own key (ECIES over P-256, AES-256-GCM), which only the app's notification
extension can open. It sends Apple a generic alert ("Panoptes", "Something needs you.") with the
blob beside it, and the extension replaces the words with the sealed ones. The relay keeps nothing:
no storage but two rate-limit counters, keyed by hashes, and no log line holds a token, a blob or a
caller's address.

## The contract

### Hub → relay

`POST /v1/push` with `Content-Type: application/json` and a body of at most 3 KiB holding exactly
these keys:

| Key           | Value                                                                                                                             |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `token`       | the APNs device token, lower-case hex, 64 to 200 characters                                                                       |
| `environment` | `"sandbox"` or `"production"`                                                                                                     |
| `blob`        | the sealed payload, base64url without padding, 94 bytes to 2 KiB once decoded, starting with the version byte `0x01`              |
| `collapse`    | `null`, or 1 to 64 characters of `A-Z a-z 0-9 : _ -`, sent to Apple as `apns-collapse-id` so that a newer alert replaces an older |

| Answer              | When                                                                                         | The hub            |
| ------------------- | -------------------------------------------------------------------------------------------- | ------------------ |
| `200 {"sent":true}` | Apple took the push                                                                          | is done            |
| `410 {"gone":true}` | Apple answered 410, or 400 with `BadDeviceToken`, `Unregistered` or `DeviceTokenNotForTopic` | removes the device |
| `400`               | the body is not one the relay will send                                                      | never retries      |
| `429`               | the token or the caller sent too often, or Apple said so                                     | retries later      |
| `502`               | Apple failed otherwise, could not be reached, or the relay's key would not sign              | retries later      |

Any other path answers 404, any other method 405. A refusal's body is a fixed sentence that never
repeats what was sent.

### Relay → APNs

`POST https://api.push.apple.com/3/device/{token}` (`api.sandbox.push.apple.com` for sandbox) with
`authorization: bearer <JWT>`, `apns-topic` (`APNS_TOPIC`), `apns-push-type: alert`,
`apns-priority: 10` and `apns-collapse-id` when given. The body is:

```json
{
  "aps": {
    "alert": { "title": "Panoptes", "body": "Something needs you." },
    "mutable-content": 1,
    "sound": "default"
  },
  "p": "<blob>"
}
```

The JWT is ES256 with the header `{alg, kid}` and the claims `{iss: team id, iat}`, signed with
WebCrypto. Each isolate reuses its token for 50 minutes, since Apple refuses one older than an hour
and throttles one renewed too often, and drops it at once when Apple calls it expired or invalid.

## Rate limits

Two [rate limiting bindings](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/)
in `wrangler.jsonc`:

- `CALLER_LIMIT`: 120 requests a minute for each calling address (`CF-Connecting-IP`), counted
  before the body is read, so that junk is limited too.
- `TOKEN_LIMIT`: 10 pushes a minute for each device token, counted once the body is valid.

Both keys are SHA-256 hashes, so that not even the counters hold a token or an address. Cloudflare
counts each location separately and only roughly: the limits stop a loop or a flood, they are not a
quota. A strict global limit would need a Durable Object, which the relay does without on purpose.

## Working on it

Node 26 and npm, from this directory:

```sh
npm ci
npm test              # vitest in the Workers runtime (workerd), offline
npm run typecheck
npm run lint
npm run format:check
```

The tests run inside workerd through `@cloudflare/vitest-plugin`, against a fake APNs (a stubbed
`fetch`) and a P-256 key that `vitest.config.ts` makes for each run, so no key is ever kept here.
After changing `wrangler.jsonc`, run `npm run types` to regenerate `worker-configuration.d.ts`.

## Deploying

The relay needs an APNs authentication key (a `.p8` file from the Apple Developer account, under
Certificates, Identifiers & Profiles, Keys), its key ID and the team ID. Set them as secrets, never
in `wrangler.jsonc`:

```sh
npx wrangler login
npx wrangler secret put APNS_KEY < AuthKey_XXXXXXXXXX.p8
npx wrangler secret put APNS_KEY_ID
npx wrangler secret put APNS_TEAM_ID
npm run deploy
```

`wrangler deploy` refuses while any of the three is missing (`secrets.required`). Each
`secret put` deploys a new version at once. `APNS_TOPIC`, the app's bundle ID, is a plain variable
in `wrangler.jsonc`. Workers Logs and traces are on; a log line records only the outcome, Apple's
status and its reason word.

The hub reaches the relay at `PANOPTES_PUSH_RELAY`, the Worker's address without the path.
