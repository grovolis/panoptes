"""`pan`: the command line, signing in and out, and running a command against the profile's hub."""

import argparse
import asyncio
import contextlib
import getpass
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, TextIO

import httpx2

from pan.commands import TABLE, Output
from pan.errors import AUTHENTICATION, OK, REFUSED, USAGE, PanError
from pan.hub import checked_url, connect, pan_version, revoke
from pan.profiles import Credentials, Profiles, Vault, chosen_profile, default_vault
from pan.render import clean

# Panoptes's own token shapes, kept out of anything pan prints.
_TOKEN = re.compile(r"pn[oarc]_[A-Za-z0-9_-]+")
# Far above any token's length, so that a file sent by mistake is not read whole.
_MOST_TOKEN = 512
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

    @classmethod
    def of_process(cls) -> Io:
        env = os.environ
        base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        return cls(sys.stdin, sys.stdout, sys.stderr, env, base / "pan")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse repeats what it could not read, which may be a token given by mistake.
        raise PanError(f"{self.prog}: {_TOKEN.sub('[a token]', message)}", USAGE)


def _parser() -> _Parser:
    # On every command as well, so that they can go before or after its name.
    common = _Parser(add_help=False)
    common.add_argument("--profile", default=argparse.SUPPRESS, help="the hub's profile")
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
    login.add_argument("url", nargs="?", help="the hub's address, such as http://hub:7266")
    login.add_argument(
        "--token", action="store_true", help="read an owner-made token from standard input"
    )
    commands.add_parser(
        "logout", parents=[common], help="revoke the token on the hub, then forget it"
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
    if len(words) != 1 or len(words[0]) > _MOST_TOKEN or not words[0].isprintable():
        raise PanError("Standard input held no token: give the token alone, on one line.", USAGE)
    return words[0]


async def _login(args: argparse.Namespace, io: Io, profiles: Profiles, profile: str) -> int:
    if args.url is not None and _TOKEN.match(args.url):
        raise PanError(FROM_STANDARD_INPUT, USAGE)
    if not args.token:
        raise PanError(
            "pan signs in with an owner-made token for now: pan login URL --token.", USAGE
        )
    url = checked_url(args.url) if args.url is not None else profiles.url(profile)
    if url is None:
        raise PanError("pan needs the hub's address the first time: pan login URL --token.", USAGE)
    token = _read_token(io)
    # Kept only once the hub has taken it, so that a mistyped token is not saved.
    async with connect(url, token, transport=io.transport):
        pass
    profiles.set_url(profile, url)
    await profiles.store(profile, Credentials(token))
    io.stdout.write(f"Signed in to {clean(url)} as the profile {profile}.\n")
    return OK


async def _logout(io: Io, profiles: Profiles, profile: str) -> int:
    kept, url = profiles.credentials(profile), profiles.url(profile)
    if kept is None:
        raise PanError(
            f"pan holds nothing for the profile {profile}, so there is nothing to sign out of.",
            REFUSED,
        )
    revoked = "failed" if url is None else await revoke(url, kept.token, transport=io.transport)
    await profiles.forget(profile)
    if revoked == "failed":
        io.stderr.write(
            "pan could not revoke the token on the hub, so it stays in force until it expires: "
            "revoke it on the hub's Access page. pan has forgotten it.\n"
        )
    io.stdout.write(f"Signed out of the profile {profile}.\n")
    return OK


def _hub_for(io: Io, profiles: Profiles, profile: str) -> tuple[str, str]:
    """The hub's address and the token to present to it: `PAN_TOKEN` and `PAN_URL` first, for
    cron and CI, then the profile's."""
    token = io.env.get("PAN_TOKEN")
    if token is None:
        kept = profiles.credentials(profile)
        token = None if kept is None else kept.token
    if token is None:
        raise PanError(
            f"pan is not signed in for the profile {profile}: pan login URL --token.",
            AUTHENTICATION,
        )
    url = io.env.get("PAN_URL") or profiles.url(profile)
    if url is None:
        raise PanError("pan does not know the hub's address: set PAN_URL.", USAGE)
    return checked_url(url), token


async def _command(args: argparse.Namespace, io: Io) -> int:
    profiles = Profiles(io.config_dir, io.vault or default_vault(io.config_dir))
    profile = chosen_profile(getattr(args, "profile", None), io.env, profiles.default())
    if args.command == "login":
        return await _login(args, io, profiles, profile)
    if args.command == "logout":
        return await _logout(io, profiles, profile)
    command = next(command for command in TABLE if command.name == args.command)
    url, token = _hub_for(io, profiles, profile)
    output = Output(io.stdout, io.stderr, getattr(args, "json", False), io.stdin)
    async with connect(url, token, transport=io.transport) as session:
        return await command.run(session, args, output)


async def run(argv: Sequence[str], io: Io) -> int:
    """pan run with `argv`, returning its exit code."""
    try:
        with contextlib.redirect_stdout(io.stdout), contextlib.redirect_stderr(io.stderr):
            try:
                args = _parser().parse_args(argv)
            except SystemExit as done:
                # --help and --version end here, having printed.
                return done.code if isinstance(done.code, int) else USAGE
        return await _command(args, io)
    except PanError as error:
        io.stderr.write(clean(_TOKEN.sub("[a token]", error.message)) + "\n")
        return error.exit_code


def main() -> None:
    try:
        sys.exit(asyncio.run(run(sys.argv[1:], Io.of_process())))
    except KeyboardInterrupt:
        sys.exit(130)
