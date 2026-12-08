# Panoptes for iOS

The iPhone and iPad app: a client of the hub's MCP server at `/mcp`, as `pan` is, signing in through
the hub's own pages with OAuth.

- `PanoptesKit/` is everything but the screens, a Swift package with its own tests: the hub's
  address, discovery and sign-in (`SignIn.swift`, after `pan`'s `oauth.py`), the credentials and
  their renewal, the MCP client (`Hub.swift`) and the result models (`Models.swift`).
- `Panoptes/` is the app's screens, and `Panoptes.xcodeproj` the project, whose folder is
  synchronised, so adding a file there needs no change to the project.
- `LICENSE.md` is the app's licence: the repository's AGPL-3.0-only, with a permission to convey
  it through an app store.

## Notifications

Turning notifications on in Settings asks the owner, then Apple, for them, and pairs the phone
with the hub through the `device` tool: Apple's token for the phone and the public half of a
P-256 key made on it, which never leaves the keychain. The hub seals each alert for that key and
hands it to the push relay (`relay/`), which passes it to Apple; tapping it opens the issue.
A build without the push entitlement, as one signed with a free Personal Team, cannot register,
and says so. The notification extension that shows the sealed words in place of the generic
ones, and the entitlements, come with the Apple Developer account.

## Building and testing

The package's tests run on a Mac with no simulator:

```sh
cd clients/ios/PanoptesKit && swift test
```

They decode answers the hub gave, kept in `Tests/PanoptesKitTests/Fixtures`.
`tests/integration/test_ios_fixtures.py` fails when the hub would answer otherwise; rewrite them
with `uv run python scripts/ios_fixtures.py`, then run the package's tests again.

Open `Panoptes.xcodeproj` in Xcode and run the `Panoptes` scheme on a simulator. A free Apple ID
is enough for a simulator, or your own iPhone for a week at a time; push notifications and
TestFlight need the Apple Developer Program.

## Signing in to a hub on this Mac

The app signs in at an `https://` address, or at plain `http://` on the device's own loopback
interface. In practice a simulator needs https even on this Mac: the hub's consent cookie is
`Secure` with the `__Host-` prefix, and WebKit, which runs the sign-in sheet, keeps such a cookie
only over https (Chrome does on localhost, which is why `pan` never needs this). Over plain http
the consent page says no request is waiting.

Make a certificate for `localhost` with [mkcert](https://github.com/FiloSottile/mkcert), and trust
its authority in the booted simulator only. Without `mkcert -install`, the Mac's own trust store is
left alone.

```sh
mkcert -cert-file localhost.pem -key-file localhost-key.pem localhost
xcrun simctl keychain booted add-root-cert "$(mkcert -CAROOT)/rootCA.pem"
```

Then serve the made-up hub of the screenshots over it, on a fixed evening. Sign in with the user,
password and authenticator secret made up for it in `tests/scene.py`; its clock is stopped, so the
one code it takes never changes, and `scripts/scene_hub.py`'s `NOW` gives it to an authenticator.

```sh
make build
uv run python scripts/ios_scene.py --cert localhost.pem --key localhost-key.pem
```

and give the app `https://localhost:7266`. The hub keeps nothing: stopping the script ends the
app's grant, and the app asks to sign in again.
