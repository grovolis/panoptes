# Panoptes for iOS

The iPhone and iPad app: a client of the hub's MCP server at `/mcp`, as `pan` is, signing in through
the hub's own pages with OAuth.

- `PanoptesKit/` is everything but the screens, a Swift package with its own tests: the hub's
  address, discovery and sign-in (`SignIn.swift`, after `pan`'s `oauth.py`), the credentials and
  their renewal, the MCP client (`Hub.swift`) and the result models (`Models.swift`).
- `Panoptes/` is the app's screens, and `Panoptes.xcodeproj` the project, whose folder is
  synchronised, so adding a file there needs no change to the project.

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

The app signs in only at an `https://` address, or at plain `http://` on the device's own loopback
interface, which a simulator shares with its Mac. Run a hub that offers OAuth there:

```sh
make build
PANOPTES_DATA_DIR=data PANOPTES_HOST=127.0.0.1 PANOPTES_DOCKER_HOST=none \
  PANOPTES_WEB_DIR=web/dist PANOPTES_LAN_URL=http://127.0.0.1:7266 uv run panoptes hub
```

and give the app `http://127.0.0.1:7266`.
