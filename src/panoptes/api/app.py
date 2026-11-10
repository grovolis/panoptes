from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import panoptes
from panoptes.api import health
from panoptes.api.static import mount_web
from panoptes.config import Settings


def create_app(settings: Settings, engine: AsyncEngine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()

    # The interface is private to the web app, so there are no public docs to serve.
    app = FastAPI(
        title="Panoptes",
        version=panoptes.__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.include_router(health.router)
    if settings.web_dir is not None:
        mount_web(app, settings.web_dir)
    return app
