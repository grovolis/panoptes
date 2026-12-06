"""The public listener: the app a second port serves, for a reverse proxy to publish to the
internet so that cloud connectors can reach the hub.

It is built over the hub's own state, so that it reads the same database, rates and MCP server,
and has no lifespan: the hub's starts the watcher once, and this app is served only while it runs.
Its routes are only those the guard's rows name for the public listener, so that a route added to
the hub is never served here without a decision; the guard, stamping `public` into every request,
refuses the rest first all the same.
"""

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.datastructures import State
from starlette.routing import Route

import panoptes
from panoptes.api import access, auth, consent, oauth, passkeys
from panoptes.api.app import invalid_request
from panoptes.api.forwarded import Forwarded
from panoptes.api.guard import Guard, served_on
from panoptes.api.headers import HostCheck, SecurityHeaders, allowed_hosts, host_name
from panoptes.api.static import mount_public_web
from panoptes.auth.proxy import proxy_secret
from panoptes.config import Settings
from panoptes.oauth import metadata


def public_hosts(settings: Settings) -> frozenset[str]:
    """The host names the public listener answers to: the one it is published at, which the hub
    needs before it opens the port; an app built without it answers the hub's own list."""
    if settings.public_url is not None:
        return frozenset({host_name(settings.public_url.split("://", 1)[1])})
    return allowed_hosts(settings.allowed_hosts)


def create_public_app(state: State, settings: Settings) -> FastAPI:
    app = FastAPI(
        title="Panoptes",
        version=panoptes.__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state = state
    # In the hub's order, outermost last: the listener's host names, the forwarded headers and
    # then the guard, which stamps this listener into every request.
    app.add_middleware(Guard, listener="public")
    app.add_middleware(Forwarded, trusted=settings.trusted_proxies, secret=proxy_secret(settings))
    hosts = public_hosts(settings)
    if hosts:
        app.add_middleware(HostCheck, allowed=hosts)
    app.add_middleware(SecurityHeaders)
    app.add_exception_handler(RequestValidationError, invalid_request)
    for router in (auth.router, passkeys.router, consent.router, oauth.router):
        for route in router.routes:
            if isinstance(route, APIRoute) and served_on(route.path, "public"):
                app.router.routes.append(route)
    app.include_router(metadata.router)
    app.router.routes.append(
        Route("/mcp", state.mcp.asgi, methods=["POST"], include_in_schema=False)
    )
    app.router.routes.append(
        Route("/mcp/revoke", access.revoke_own_grant, methods=["POST"], include_in_schema=False)
    )
    if settings.web_dir is not None:
        mount_public_web(app, settings.web_dir)
    return app
