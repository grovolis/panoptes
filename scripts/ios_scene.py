"""The made-up hub over HTTPS on this Mac, for the iOS app in a simulator to sign in to.

The app takes plain http on loopback, but the hub's consent cookie is `Secure` with the `__Host-`
prefix, which WebKit's sign-in sheet keeps only over https, as Chrome does on localhost and Safari
does not. So this serves `scene_hub.py`'s hub at `https://localhost:<port>` with a certificate for
`localhost` that the caller made and the simulator trusts (`clients/ios/README.md`), on the same
fixed evening, so that the sign-in code below never changes. It runs until interrupted.
"""

import argparse
import asyncio
import tempfile
from pathlib import Path

import uvicorn

import scene_hub
from scene_hub import USERNAME


async def main(port: int, cert: Path, key: Path) -> None:
    with tempfile.TemporaryDirectory() as data:
        app, _ = await scene_hub.hub(Path(data), scene=True, lan_url=f"https://localhost:{port}")
        # The scene's own sign-in is in tests/scene.py, made up for the screenshots; the code is
        # the authenticator's at the scene's fixed evening, so it never changes.
        print(f"https://localhost:{port}, as {USERNAME}, with the password in tests/scene.py")
        async with app.state.mcp.lifespan():
            # No lifespan otherwise, as for the screenshots: nothing runs, so the scene stays put.
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                lifespan="off",
                log_level="info",
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
            )
            await uvicorn.Server(config).serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cert", type=Path, required=True, help="a certificate for localhost")
    parser.add_argument("--key", type=Path, required=True, help="its private key")
    parser.add_argument("--port", type=int, default=7266)
    args = parser.parse_args()
    asyncio.run(main(args.port, args.cert, args.key))
