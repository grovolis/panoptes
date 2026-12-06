"""`pan`: the command line, signing in and out, and running a command against the profile's hub."""

import argparse
import asyncio
import contextlib
import getpass
import logging
import os
import re
import sys
import webbrowser
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, TextIO

import httpx2
from mcp.server.stdio import stdio_server

from pan import oauth
from pan.commands import TABLE, Output
from pan.errors import AUTHENTICATION, OK, REFUSED, UNEXPECTED, USAGE, PanError
from pan.hub import FAILED, Token, checked_url, connect, pan_version, revoke
from pan.profiles import Credentials, Profiles, Vault, chosen_profile, default_vault
from pan.render import clean
from pan.stdio import Stdio, serve

# Panoptes's own token shapes, kept out of anything pan prints.
_TOKEN = re.compile(r"pn[oarc]_[A-Za-z0-9_-]+")
# Far above any token's length, so that a file sent by mistake is not read whole.
_MOST_TOKEN = 512
# A token is visible ASCII, as a header value must be, and nothing else.
_TOKEN_TEXT = re.compile(rf"[!-~]{{1,{_MOST_TOKEN}}}")
ON_WINDOWS = (
    "pan runs on Linux and macOS. On Windows, run it inside WSL, the Windows Subsystem for Linux."
)
FROM_STANDARD_INPUT = (
    "pan reads a token from standard input only, so that it is kept out of the shell's history "
    "and the process list: run pan login URL --token, then paste it."
)


@dataclass
class Io:
    """Everything pan touches outside itself, so that a test can give it its own."""

    stdin: TextIO
    stdout: TextIO
    stderr: TextIO
    env: Mapping[str, str]
    config_dir: Path
    vault: Vault | None = None
    transport: httpx2.AsyncBaseTransport | None = None
    # Where `pan mcp` serves; by default the process's own standard input and output, which the
    # SDK claims so that nothing else can write to the protocol's channel.
    stdio: Stdio | None = None
    # What `pan login` opens the owner's browser with; without one it only prints the address.
    browse: Callable[[str], Awaitable[None]] | None = None

    @classmethod
    def of_process(cls) -> Io:
        env = os.environ
        base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        return cls(sys.stdin, sys.stdout, sys.stderr, env, base / "pan", browse=_open_browser)


async def _open_browser(address: str) -> None:
    await asyncio.to_thread(webbrowser.open, address)


async def _print_only(_address: str) -> None:
    return None


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse repeats what it could not read, which may be a token given by mistake.
        raise PanError(f"{self.prog}: {_TOKEN.sub('[a token]', message)}", USAGE)


def _parser() -> _Parser:
    # On every command as well, so that they can go before or after its name.
    profile = _Parser(add_help=False)
    profile.add_argument("--profile", default=argparse.SUPPRESS, help="the hub's profile")
    common = _Parser(add_help=False, parents=[profile])
    common.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print the result as JSON"
    )
    main = _Parser(
        prog="pan",
        description="A command-line client of a Panoptes hub.",
        parents=[common],
        color=False,
    )
    main.add_argument("--version", action="version", version=f"pan {pan_version()}")
    commands = main.add_subparsers(dest="command", required=True, metavar="COMMAND")
    login = commands.add_parser(
        "login", parents=[common], help="sign in to a hub", description="Sign in to a hub."
    )
    login.add_argument("url", nargs="?", help="the hub's address, such as https://hub.example.test")
    login.add_argument(
        "--token",
        action="store_true",
        help="read an owner-made token from standard input instead of using a browser",
    )
    commands.add_parser(
        "logout", parents=[common], help="revoke the token on the hub, then forget it"
    )
    commands.add_parser(
        "mcp",
        parents=[profile],
        help="serve a local MCP client on standard input and output",
        description=(
            "Serve a local MCP client on standard input and output, forwarding to the profile's "
            "hub with the profile's token."
        ),
    )
    for command in TABLE:
        command.configure(commands.add_parser(command.name, parents=[common], help=command.help))
    return main


def _read_token(io: Io) -> str:
    if io.stdin.isatty():
        given = getpass.getpass("Token: ", stream=io.stderr)
    else:
        given = io.stdin.read(_MOST_TOKEN + 1)
    words = given.split()
    if len(words) != 1 or not _TOKEN_TEXT.fullmatch(words[0]):
        raise PanError("Standard input held no token: give the token alone, on one line.", USAGE)
    return words[0]


async def _login(args: argparse.Namespace, io: Io, profiles: Profiles, profile: str) -> int:
    if args.url is not None and _TOKEN.match(args.url):
        raise PanError(FROM_STANDARD_INPUT, USAGE)
    url = checked_url(args.url) if args.url is not None else profiles.url(profile)
    if url is None:
        raise PanError("pan needs the hub's address the first time: pan login URL.", USAGE)
    if args.token:
        credentials = Credentials(_read_token(io))
    else:
        url, credentials = await oauth.sign_in(
            url,
            browse=io.browse or _print_only,
            say=io.stderr.write,
            transport=io.transport,
        )
    try:
        # Kept only once the hub has taken it, so that a mistyped token is not saved.
        async with connect(url, credentials.token, transport=io.transport):
            pass
    except PanError:
        if credentials.refresh_token is not None:
            # A grant pan cannot use is ended rather than left in force, unseen.
            await oauth.revoke(url, credentials, transport=io.transport)
        raise
    replaced, replaced_url = profiles.credentials(profile), profiles.url(profile)
    profiles.set_url(profile, url)
    await profiles.store(profile, credentials)
    io.stdout.write(f"Signed in to {clean(url)} as the profile {profile}.\n")
    # The token this one replaces would otherwise stay in force, kept nowhere pan can reach.
    if replaced is not None and replaced.token != credentials.token and replaced_url is not None:
        ended = await _revoke(replaced_url, replaced, io)
        if ended == "failed":
            io.stderr.write(
                "pan could not revoke the token this one replaces, so it stays in force until "
                "it expires: revoke it on the hub's Access page.\n"
            )
    return OK


async def _revoke(url: str, kept: Credentials, io: Io) -> str:
    if kept.refresh_token is not None:
        return await oauth.revoke(url, kept, transport=io.transport)
    return await revoke(url, kept.token, transport=io.transport)


async def _logout(io: Io, profiles: Profiles, profile: str) -> int:
    kept, url = profiles.credentials(profile), profiles.url(profile)
    if kept is None:
        raise PanError(
            f"pan holds nothing for the profile {profile}, so there is nothing to sign out of.",
            REFUSED,
        )
    revoked = "failed" if url is None else await _revoke(url, kept, io)
    await profiles.forget(profile)
    if revoked == "failed":
        io.stderr.write(
            "pan could not revoke the token on the hub, so it stays in force until it expires: "
            "revoke it on the hub's Access page. pan has forgotten it.\n"
        )
    io.stdout.write(f"Signed out of the profile {profile}.\n")
    return OK


async def _hub_for(io: Io, profiles: Profiles, profile: str) -> tuple[str, Token]:
    """The hub's address and the token to present to it: `PAN_TOKEN` and `PAN_URL` first, for
    cron and CI, then the profile's, renewed first when it is due."""
    token = io.env.get("PAN_TOKEN")
    kept: Credentials | None = None
    if token is not None:
        # A trailing newline from `$(cat file)` or a CI secret is no part of it.
        token = token.strip()
        if not _TOKEN_TEXT.fullmatch(token):
            raise PanError("PAN_TOKEN holds something other than one token.", USAGE)
    else:
        kept = profiles.credentials(profile)
    if token is None and kept is None:
        raise PanError(
            f"pan is not signed in for the profile {profile}: pan login URL.", AUTHENTICATION
        )
    url = io.env.get("PAN_URL") or profiles.url(profile)
    if url is None:
        raise PanError("pan does not know the hub's address: set PAN_URL.", USAGE)
    url = checked_url(url)
    if kept is None:
        return url, str(token)
    if kept.refresh_token is None:
        return url, kept.token
    renewing = _Renewing(io, profiles, profile, url)
    # Renewed before the first request too, so that a grant the hub has ended says so plainly.
    await renewing.token(strict=True)
    return url, renewing.token


class _Renewing:
    """The access token pan signed in for by OAuth, renewed under the profile's lock once it is
    due, whichever pan gets there first: the others then read what it saved."""

    def __init__(self, io: Io, profiles: Profiles, profile: str, url: str) -> None:
        self._io, self._profiles, self._profile, self._url = io, profiles, profile, url
        self._kept: Credentials | None = None

    async def _refresh(self, old: Credentials) -> Credentials:
        return await oauth.refresh(self._url, old, transport=self._io.transport)

    async def token(self, *, strict: bool = False) -> str:
        if self._kept is None or oauth.due(self._kept):
            try:
                self._kept = await self._profiles.refreshed(self._profile, oauth.due, self._refresh)
            except PanError:
                # Mid-session the hub's own refusal of the old token says to sign in again.
                if strict or self._kept is None:
                    raise
        return self._kept.token


async def _command(args: argparse.Namespace, io: Io) -> int:
    profiles = Profiles(io.config_dir, io.vault or (lambda: default_vault(io.config_dir)))
    profile = chosen_profile(getattr(args, "profile", None), io.env, profiles.default())
    if args.command == "login":
        return await _login(args, io, profiles, profile)
    if args.command == "logout":
        return await _logout(io, profiles, profile)
    if args.command == "mcp" and getattr(args, "json", False):
        raise PanError("pan mcp answers in MCP's own JSON; --json does not apply.", USAGE)
    url, token = await _hub_for(io, profiles, profile)
    if args.command == "mcp":
        async with connect(url, token, transport=io.transport) as session:
            await serve(session, io.stdio or stdio_server)
        return OK
    command = next(command for command in TABLE if command.name == args.command)
    output = Output(io.stdout, io.stderr, getattr(args, "json", False), io.stdin)
    async with connect(url, token, transport=io.transport) as session:
        return await command.run(session, args, output)


def _quiet_libraries() -> None:
    """The libraries pan uses log what they cannot read, quoting it, and with no handler of pan's
    Python would print that on the terminal as it came. pan says what went wrong itself."""
    root = logging.getLogger()
    if not any(isinstance(handler, logging.NullHandler) for handler in root.handlers):
        root.addHandler(logging.NullHandler())


async def run(argv: Sequence[str], io: Io) -> int:
    """pan run with `argv`, returning its exit code."""
    _quiet_libraries()
    try:
        return await _run(argv, io)
    except PanError as error:
        io.stderr.write(clean(_TOKEN.sub("[a token]", error.message)) + "\n")
        return error.exit_code
    except Exception as error:
        # Its message may quote a hub, a file or a token; its kind alone is enough to report.
        io.stderr.write(FAILED.format(kind=error.__class__.__name__) + "\n")
        return UNEXPECTED


async def _run(argv: Sequence[str], io: Io) -> int:
    if sys.platform == "win32":
        raise PanError(ON_WINDOWS, UNEXPECTED)
    with contextlib.redirect_stdout(io.stdout), contextlib.redirect_stderr(io.stderr):
        try:
            args = _parser().parse_args(argv)
        except SystemExit as done:
            # --help and --version end here, having printed.
            return done.code if isinstance(done.code, int) else USAGE
    return await _command(args, io)


def main() -> None:
    try:
        sys.exit(asyncio.run(run(sys.argv[1:], Io.of_process())))
    except KeyboardInterrupt:
        sys.exit(130)
