from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import panoptes
from panoptes.api import health
from panoptes.api.static import mount_web
from panoptes.config import Settings
from panoptes.pipeline.runner import reclaim_predecessor_lease
from panoptes.pipeline.scheduler import Scheduler
from panoptes.sources.local import LocalRuns, close_sources, open_local_sources
from panoptes.store.settings import get_pipeline_settings


def create_app(settings: Settings, engine: AsyncEngine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await reclaim_predecessor_lease(engine)
        sources = await open_local_sources(engine, settings.docker_host)
        try:
            async with engine.connect() as conn:
                interval = (await get_pipeline_settings(conn)).interval_seconds
            scheduler = Scheduler(engine, sources, interval_seconds=interval, run=LocalRuns())
            await scheduler.start()
            try:
                yield
            finally:
                await scheduler.stop()
        finally:
            await close_sources(sources)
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
