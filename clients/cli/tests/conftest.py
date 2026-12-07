"""pan run as a command, in the test's own process, against the hub's app served in it too, so
that every command reaches the real MCP server through the real gate."""

import io
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import KEY, SECRET_KEY, Clock
from pan.main import Io, run
from pan.profiles import FileVault, Vault
from pan.stdio import Stdio
from panoptes.api.app import create_app
from panoptes.auth.grants import Scope
from panoptes.config import Settings, load_settings
from panoptes.crypto import SecretBox
from panoptes.db.engine import create_engine
from panoptes.db.migrate import upgrade_to_head
from panoptes.store.grants import create_token_grant
from seed import Seed

URL = "http://test"
DAY_MS = 86_400_000


@dataclass
class Hub:
    app: FastAPI
    engine: AsyncEngine
    clock: Clock

    @property
    def seed(self) -> Seed:
        return Seed(self.engine, self.clock.now_ms)

    async def token(self, *scopes: Scope, privacy: str = "standard", name: str = "pan") -> str:
        async with self.engine.begin() as conn:
            _, token = await create_token_grant(
                conn,
                name=name,
                scopes=frozenset(scopes),
                privacy="strict" if privacy == "strict" else "standard",
                audience="lan",
                expires_ms=self.clock.now_ms + 30 * DAY_MS,
                now_ms=self.clock.now_ms,
            )
        return token


@dataclass
class Ran:
    code: int
    out: str
    err: str


@dataclass
class Pan:
    """`pan`, as a user runs it, with its configuration in a directory of the test's own."""

    config_dir: Path
    transport: httpx2.AsyncBaseTransport
    vault: Vault
    env: dict[str, str] = field(default_factory=dict)
    # Off, pan picks the vault as it does when run, through `default_vault`.
    chooses_vault: bool = True
    # What `pan mcp` serves on in place of the process's standard input and output.
    stdio: Stdio | None = None
    # What `pan login` opens the owner's browser with, in place of the system's browser.
    browse: Callable[[str], Awaitable[None]] | None = None

    async def __call__(self, *argv: str, stdin: str = "", tty: bool = False) -> Ran:
        out, err = io.StringIO(), io.StringIO()
        given = _Input(stdin, tty)
        code = await run(
            list(argv),
            Io(
                stdin=given,
                stdout=out,
                stderr=err,
                env=self.env,
                config_dir=self.config_dir,
                vault=self.vault if self.chooses_vault else None,
                transport=self.transport,
                stdio=self.stdio,
                browse=self.browse,
            ),
        )
        return Ran(code, out.getvalue(), err.getvalue())

    async def signed_in(self, token: str, *extra: str) -> None:
        ran = await self("login", URL, "--token", *extra, stdin=token + "\n")
        assert ran.code == 0, ran.err


class _Input(io.StringIO):
    def __init__(self, text: str, tty: bool) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            "PANOPTES_DATA_DIR": str(tmp_path / "hub"),
            "PANOPTES_DOCKER_HOST": "none",
            "PANOPTES_SECRET_KEY": SECRET_KEY,
        }
    )


@pytest.fixture(scope="session")
def migrated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fresh database at the newest revision, made once and copied for each test's hub."""
    path = tmp_path_factory.mktemp("migrated") / "panoptes.db"
    upgrade_to_head(path, KEY)
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]
    return path


@pytest.fixture
async def hub(settings: Settings, migrated: Path) -> AsyncIterator[Hub]:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(migrated, settings.database_path)
    engine = create_engine(settings.database_path)
    clock = Clock(1_800_000_000_000)
    app = create_app(settings, engine, box=SecretBox(KEY), clock=clock)
    async with app.state.mcp.lifespan():
        yield Hub(app, engine, clock)
    await engine.dispose()


@pytest.fixture
def pan(tmp_path: Path, hub: Hub) -> Pan:
    config = tmp_path / "pan"
    return Pan(config, httpx2.ASGITransport(app=hub.app), FileVault(config / "credentials"))
