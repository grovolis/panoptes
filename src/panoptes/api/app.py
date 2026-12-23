import asyncio
import logging
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route

import panoptes
from panoptes.api import (
    access,
    attention,
    auth,
    changes,
    consent,
    conversations,
    dashboard,
    diagnostics,
    digests,
    doctor,
    events,
    evidence,
    facts,
    handled,
    health,
    heartbeat,
    history,
    hosts,
    issues,
    logs,
    maintenance,
    model,
    notifications,
    oauth,
    passes,
    passkeys,
    quiet_hours,
    rebuild,
    routines,
    setup,
    stories,
    streams,
    suggestions,
    tuning,
    watches,
)
from panoptes.api import dependencies as dependency_routes
from panoptes.api import settings as settings_routes
from panoptes.api import sources as source_routes
from panoptes.api.answers import Answers, database_of
from panoptes.api.forwarded import Forwarded
from panoptes.api.grant_gate import GrantRates
from panoptes.api.guard import Guard
from panoptes.api.headers import HostCheck, SecurityHeaders, allowed_hosts
from panoptes.api.oauth_gate import OAuthRates
from panoptes.api.setup import PendingSetups, announce_setup
from panoptes.api.static import mount_web
from panoptes.api.timing import ServerTiming, watch_engine
from panoptes.auth.codes import new_setup_code
from panoptes.auth.passkeys import Challenges
from panoptes.auth.passwords import verify_password
from panoptes.auth.proxy import proxy_secret, proxy_settings
from panoptes.auth.throttle import GlobalLimit, KnownAddresses, SessionFailures
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.digest.make import DigestState, make_digest
from panoptes.doctor import DoctorSnapshot, run_checks
from panoptes.learning import registry
from panoptes.learning.alone import run_night
from panoptes.learning.task import Learning

# Imported for what it registers: the appliers of assistants' proposals, which the owner can
# accept whether or not the MCP server is ever called.
from panoptes.mcp import appliers  # noqa: F401
from panoptes.mcp.server import McpMount, build_mcp
from panoptes.nightly import Nightly
from panoptes.notify.courier import deliver_due
from panoptes.notify.heartbeat import Heartbeat
from panoptes.notify.notices import raise_notices, report_failures
from panoptes.notify.notifier import Notifier
from panoptes.oauth import metadata
from panoptes.oauth.consent import Consents
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import reclaim_predecessor_lease
from panoptes.pipeline.scheduler import Scheduler
from panoptes.sources.base import Source
from panoptes.sources.local import LiveSources, LocalRuns
from panoptes.store.grants import EPOCH_FILE, check_epoch
from panoptes.store.housekeeping import housekeep
from panoptes.store.settings import get_pipeline_settings
from panoptes.triage.assess import Assessing, Previews
from panoptes.triage.chat import Asking
from panoptes.triage.dryrun import DryRunLog

logger = logging.getLogger(__name__)


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


async def invalid_request(_request: Request, _error: Exception) -> JSONResponse:
    # FastAPI's own answer lists each field with the value given, which may be a password.
    return JSONResponse(status_code=422, content={"detail": auth.NOT_VALID})


def hub_notifier(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Callable[[], int],
    dry_run_log: DryRunLog,
    *,
    database_path: Path,
    digest_state: DigestState | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    learn: Callable[[int], object] | None = None,
) -> Notifier:
    """The hub's notification loop: the digest, then notices, so that what they make on a tick
    goes out on it, then the deliveries that are due, then the nightly copy of the database."""
    redactor = Redactor()
    # Kept across ticks, so that a digest whose storing failed is not asked of the model again.
    state = digest_state if digest_state is not None else DigestState()
    nightly = Nightly(
        engine,
        database_path,
        housekeep=housekeep,
        learn=learn,
        progress=lambda: notifier.mark_progress(),
    )
    # In memory rather than stored: a hub down across its first digest time skips that one,
    # which is cheaper than a marker every first digest would have to account for.
    started_ms = clock()

    async def digest(now_ms: int) -> None:
        await make_digest(
            engine,
            box,
            now_ms,
            redactor=redactor,
            dry_run_sink=dry_run_log,
            state=state,
            not_before_ms=started_ms,
        )

    async def notices(now_ms: int) -> None:
        await raise_notices(engine, now_ms)

    async def deliver(now_ms: int) -> None:
        await deliver_due(
            engine, box, now_ms, clock=clock, on_failed=report_failures(engine, clock)
        )

    notifier = Notifier(
        engine, box, clock=clock, sleep=sleep, steps=[digest, notices, deliver, nightly]
    )
    return notifier


def create_app(
    settings: Settings,
    engine: AsyncEngine,
    *,
    box: SecretBox,
    clock: Callable[[], int] | None = None,
    setup_code: str | None = None,
    sources: Mapping[int, Source] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(started: FastAPI) -> AsyncIterator[None]:
        # The first sign-in with an unknown user name would otherwise also make the reference
        # hash, and take noticeably longer than one with the right name.
        await verify_password(None, "")
        # Before anything serves, so that no grant a copied-back database brought with it is
        # honoured even once.
        ended = await check_epoch(engine, started.state.data_dir, started.state.clock())
        if ended:
            logger.warning(
                "The database does not match %s beside it, as after a copy of it is put back by "
                "hand, so its %d grant%s for programs %s ended.",
                EPOCH_FILE,
                ended,
                "" if ended == 1 else "s",
                "was" if ended == 1 else "were",
            )
        await announce_setup(engine, started.state.setup_code)
        if started.state.proxy_problem is not None:
            logger.warning("%s", started.state.proxy_problem)
        await reclaim_predecessor_lease(engine)
        live: LiveSources = started.state.live_sources
        await live.start()
        if sources is None:
            # The logs view reads through the same open sources as the schedule.
            started.state.sources = live.opened
        try:

            async def interval() -> int:
                async with engine.connect() as conn:
                    return (await get_pipeline_settings(conn)).interval_seconds

            # One log for the passes and the digest, so that each job's instructions are told
            # once.
            dry_run_log = DryRunLog()
            digest_state = DigestState()
            learner = Learning(engine, registry.producers(box), run=run_night)
            notifier = hub_notifier(
                engine,
                box,
                started.state.clock,
                dry_run_log,
                database_path=started.state.database_path,
                digest_state=digest_state,
                learn=learner.start,
            )
            started.state.notifier = notifier
            # A pass is no sign of life while the hub could not tell the owner anything.
            beat = Heartbeat(
                engine,
                box,
                clock=started.state.clock,
                healthy=lambda now: notifier.healthy(now) and not digest_state.failing,
            )
            scheduler = Scheduler(
                engine,
                live.opened,
                interval=interval,
                run=live.runs(LocalRuns(box, dry_run_log)),
                after_pass=beat.after_pass,
                clock=started.state.clock,
            )
            # What the dashboard counts the next run from.
            started.state.scheduler = scheduler
            # The notifier first, so that it has begun a step, and counts as healthy, by the time
            # the first pass ends and asks it.
            await notifier.start()
            try:
                await scheduler.start()
                # Last in and first out, so that no program is served while the rest is not.
                mcp: McpMount = started.state.mcp
                async with mcp.lifespan():
                    yield
            finally:
                await notifier.stop()
                # Before the engine is disposed of; a night's run cut off here is skipped.
                await learner.stop()
                await scheduler.stop()
        finally:
            if sources is None:
                started.state.sources = {}
            await live.close()
            started.state.answers.close()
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
    # Opens the secrets the database holds; the key was checked against them before the app
    # was made.
    app.state.box = box
    # None while sign-in through a proxy is off, whether it was never set or set up wrongly.
    app.state.proxy, app.state.proxy_problem = proxy_settings(settings)
    app.state.assessing = Assessing()
    # The conversations with a question in flight.
    app.state.asking = Asking()
    # Programs' previews of assessments in the last hour, across every grant.
    app.state.previews = Previews()
    app.state.redactor = Redactor()
    # Where the nightly copy is made from and kept beside.
    app.state.database_path = settings.database_path
    # Where the grants epoch is kept beside the database.
    app.state.data_dir = settings.data_dir
    # The address each listener is reached at, when set: what a request's Origin is held to there,
    # and the audience and issuer OAuth names (`oauth/metadata.py`).
    app.state.origins = {"lan": settings.lan_url, "public": settings.public_url}
    # Every decision about sessions and lockouts reads this clock, in milliseconds.
    app.state.clock = clock or _wall_clock_ms
    app.state.setup_code = setup_code or new_setup_code()
    app.state.pending_setups = PendingSetups()
    # The certificates read from agents for their fingerprints, which only a pin takes.
    app.state.pending_certificates = hosts.PendingCertificates()
    # Docker's API version as each host's agent last gave it, for the Hosts page only.
    app.state.docker_apis = {}
    # The setup wizard's Docker step shows the local source only while it is configured.
    app.state.docker_host = settings.docker_host
    # The image reference each new host's snippet names.
    app.state.image = settings.image
    # By source id; filled when the lifespan opens them, unless a test hands its own.
    app.state.sources = dict(sources) if sources is not None else {}
    # What the routes that change a source tell, so that the change applies without a restart.
    app.state.live_sources = LiveSources(engine, box, settings.docker_host)
    # The Logs page's reads, which programs never take.
    app.state.log_reads = asyncio.Semaphore(logs.MAX_READS)
    # A test of a model provider's key, which calls out for up to `CHECK_TIMEOUT_S`, one at a time.
    app.state.key_tests = asyncio.Lock()
    # Programs' reads of logs, held while each is processed too; see `mcp/tools/logs.py`.
    app.state.mcp_log_reads = asyncio.Semaphore(logs.MAX_READS)
    app.state.global_limit = GlobalLimit()
    app.state.known_addresses = KnownAddresses()
    app.state.grant_rates = GrantRates()
    # The authorisation server's own limits, and the requests waiting for the owner's consent.
    app.state.oauth_rates = OAuthRates()
    app.state.consents = Consents()
    app.state.confirm_failures = SessionFailures()
    # Its own, so that sign-in failures from anyone cannot use up the confirmations of a
    # signed-in owner, and only signed-in sessions can use up this one.
    app.state.confirm_limit = GlobalLimit()
    app.state.challenges = Challenges(app.state.clock)
    # Each check of an address's lockout and the failure it may record happen under its lock, so
    # that a burst of attempts cannot all pass the check before the first failure is stored. The
    # hub is one process, so locks in memory are enough. A lock lives only while a request holds
    # it.
    app.state.address_locks = weakref.WeakValueDictionary()
    # The answers of signed-in reads, kept until the next write; see `api/answers.py`.
    app.state.answers = Answers(database_of(engine))
    app.add_middleware(Guard)
    # Around the guard, so that the session's own read is counted, and on the hub's port alone.
    watch_engine(engine)
    app.add_middleware(ServerTiming)
    # Added after the guard, so that it is outermost and the guard sees the client it names.
    # The secret whenever it is valid, so that a half set up sign-in still keeps others on the
    # proxy's network from naming a client's address; without one, today's rule stands.
    app.add_middleware(Forwarded, trusted=settings.trusted_proxies, secret=proxy_secret(settings))
    # Outermost of all: a host name the owner did not list is refused before the forwarded
    # headers are read, and every answer, that refusal included, carries the framing headers.
    if settings.allowed_hosts.strip():
        app.add_middleware(HostCheck, allowed=allowed_hosts(settings.allowed_hosts))
    app.add_middleware(SecurityHeaders)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(passkeys.router)
    app.include_router(access.router)
    app.include_router(setup.router)
    app.include_router(settings_routes.router)
    app.include_router(model.router)
    app.include_router(notifications.router)
    app.include_router(heartbeat.router)
    app.include_router(rebuild.router)
    app.include_router(hosts.router)
    app.include_router(source_routes.router)
    app.include_router(dashboard.router)
    app.include_router(attention.router)
    app.include_router(changes.router)
    app.include_router(events.router)
    app.include_router(evidence.router)
    app.include_router(conversations.router)
    app.include_router(diagnostics.router)
    app.include_router(digests.router)
    app.include_router(doctor.router)
    app.include_router(dependency_routes.router)
    app.include_router(facts.router)
    app.include_router(handled.router)
    app.include_router(history.router)
    app.include_router(issues.router)
    app.include_router(logs.router)
    app.include_router(maintenance.router)
    app.include_router(passes.router)
    app.include_router(quiet_hours.router)
    app.include_router(routines.router)
    app.include_router(stories.router)
    app.include_router(streams.router)
    app.include_router(suggestions.router)
    app.include_router(tuning.router)
    app.include_router(watches.router)
    app.include_router(metadata.router)
    app.include_router(oauth.router)
    app.include_router(consent.router)
    # Made once for the hub, so that however many programs ask, the checks probe sources and
    # providers at most once in a while.
    app.state.doctor = DoctorSnapshot(lambda now_ms: run_checks(settings, now_ms=now_ms))
    app.state.mcp = build_mcp(app.state)
    # Its own route, which Starlette prefers to the web app's fallback since it matches the path
    # and the method; the guard answers any method other than POST before either is reached.
    app.router.routes.append(
        Route("/mcp", app.state.mcp.asgi, methods=["POST"], include_in_schema=False)
    )
    app.router.routes.append(
        Route("/mcp/revoke", access.revoke_own_grant, methods=["POST"], include_in_schema=False)
    )
    if settings.web_dir is not None:
        mount_web(app, settings.web_dir)
    return app
