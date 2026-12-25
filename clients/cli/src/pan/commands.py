"""pan's commands, one for each of the hub's tools and resources, from one table: what each takes,
what it asks the hub, which models of the contract read the answer, how a terminal shows it and
what it exits with."""

import json
import re
import time
from argparse import ArgumentParser, ArgumentTypeError, Namespace
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, TextIO

from pan import models, render
from pan.errors import OK, REFUSED, USAGE, PanError, exit_for
from pan.hub import Answer, Session, parsed
from pan.render import clean, cleaned


@dataclass(frozen=True)
class Output:
    out: TextIO
    err: TextIO
    as_json: bool
    stdin: TextIO

    def say(self, text: str) -> None:
        if text:
            self.out.write(text + "\n")

    def json(self, value: Any) -> None:
        self.out.write(json.dumps(cleaned(value), ensure_ascii=False, indent=2) + "\n")


Runner = Callable[[Session, Namespace, Output], Awaitable[int]]
Shown = Callable[[Any], str]


@dataclass(frozen=True)
class Command:
    name: str
    # The tool it calls, or the resources (or templates) it reads, or `tools/list` and
    # `tools/call`, which list the tools and call any one by name.
    targets: tuple[str, ...]
    help: str
    configure: Callable[[ArgumentParser], None]
    run: Runner


# --- reading the command line -------------------------------------------------------------------

_SPAN = re.compile(r"([1-9][0-9]{0,6})([smhd])")
_SPAN_MS = {"s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def since(text: str) -> int:
    """A time as milliseconds since the epoch, or a span back from now such as 30m, 2h or 1d."""
    if text.isdigit():
        return int(text)
    span = _SPAN.fullmatch(text)
    if span is None:
        raise ArgumentTypeError("give a span such as 30m, 2h or 1d, or milliseconds since 1970")
    return int(time.time() * 1000) - int(span[1]) * _SPAN_MS[span[2]]


def day(text: str) -> str:
    if not _DAY.fullmatch(text):
        raise ArgumentTypeError("give a day as YYYY-MM-DD")
    return text


def identifier(text: str) -> int | str:
    # An issue's or story's id, or for a digest also `latest` or its day.
    return int(text) if text.isdigit() else text


def given(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments the user gave, leaving the rest to the hub's defaults."""
    return {name: value for name, value in arguments.items() if value is not None}


def words(text: str, stdin: TextIO) -> str:
    # `-` reads standard input, for text a shell would mangle.
    return stdin.read().strip() if text == "-" else text


# --- asking the hub -----------------------------------------------------------------------------


async def answered(
    session: Session,
    output: Output,
    tool: str,
    arguments: Mapping[str, Any],
    read: Callable[[dict[str, Any]], models.Result],
    shown: Shown,
    verdict: Callable[[Any], int] = lambda _result: OK,
) -> int:
    answer: Answer = await session.call(tool, arguments)
    if answer.refusal is not None:
        return refused(output, answer, answer.refusal)
    result = read(answer.structured)
    if output.as_json:
        output.json(answer.structured)
    else:
        output.say(shown(result))
        output.say(clean(answer.summary))
    return verdict(result)


def refused(output: Output, answer: Answer, refusal: models.Refusal) -> int:
    # The refusal as JSON too, so that a script can read its code.
    if output.as_json:
        output.json(answer.structured)
    output.err.write(clean(refusal.detail) + "\n")
    return exit_for(refusal.code)


def tool_command[R: models.Result](
    name: str,
    tool: str,
    help: str,
    configure: Callable[[ArgumentParser], None],
    arguments: Callable[[Namespace, Output], Mapping[str, Any]],
    model: type[R],
    shown: Callable[[R], str],
    verdict: Callable[[R], int] = lambda _result: OK,
) -> Command:
    async def run(session: Session, args: Namespace, output: Output) -> int:
        return await answered(
            session,
            output,
            tool,
            arguments(args, output),
            lambda structured: parsed(model, structured),
            shown,
            verdict,
        )

    return Command(name, (tool,), help, configure, run)


def resource_command[R: models.Result](
    name: str,
    targets: tuple[str, ...],
    help: str,
    configure: Callable[[ArgumentParser], None],
    uri: Callable[[Namespace], str],
    model: type[R],
    shown: Callable[[R], str],
) -> Command:
    async def run(session: Session, args: Namespace, output: Output) -> int:
        answer = await session.read(uri(args))
        if answer.refusal is not None:
            return refused(output, answer, answer.refusal)
        result = parsed(model, answer.structured)
        if output.as_json:
            output.json(answer.structured)
        else:
            output.say(shown(result))
            output.say(clean(result.summary()))
        return OK

    return Command(name, targets, help, configure, run)


def _nothing(_parser: ArgumentParser) -> None:
    pass


def _no_arguments(_args: Namespace, _output: Output) -> dict[str, Any]:
    return {}


# --- status, issues, show, logs, doctor ---------------------------------------------------------


def _status(parser: ArgumentParser) -> None:
    parser.add_argument("--host", type=int, help="only this host, by id")


def _issues(parser: ArgumentParser) -> None:
    parser.add_argument("--host", type=int, help="only this host, by id")
    parser.add_argument("--stream", type=int, help="only this stream, by id")
    parser.add_argument("--status", choices=["open", "resolved", "all"])
    parser.add_argument("--severity", choices=["alert", "digest", "ignore"])
    parser.add_argument(
        "--min-severity", choices=["digest", "alert"], help="leave out what was judged below"
    )
    parser.add_argument("--kind", choices=["log", "observation"])
    parser.add_argument("--topic", help="only this topic, whatever its case")
    parser.add_argument("--story", type=int, help="only this story's issues, by id")
    parser.add_argument("--grep", help="only issues whose title or topic holds this")
    parser.add_argument("--since", type=since, help="last seen since: 30m, 2h, 1d or epoch ms")
    parser.add_argument("--limit", type=int, help="at most this many, 25 at most")
    parser.add_argument("--sort", choices=["newest", "last_seen", "count"])
    parser.add_argument("--cursor", help="the page after this cursor")


def _issues_arguments(args: Namespace, _output: Output) -> dict[str, Any]:
    names = ("host", "stream", "status", "severity", "kind", "topic", "story", "since", "limit")
    found = {name: getattr(args, name) for name in names}
    found |= {"min_severity": args.min_severity, "q": args.grep, "sort": args.sort}
    return given(found | {"cursor": args.cursor})


_DETAIL: dict[str, type[models.Result]] = {
    "issue": models.IssueDetail,
    "story": models.StoryDetail,
    "digest": models.DigestDetail,
}
_DETAIL_SHOWN: dict[str, Shown] = {
    "issue": render.issue,
    "story": render.story,
    "digest": render.digest,
}


def _show(parser: ArgumentParser) -> None:
    parser.add_argument("kind", choices=sorted(_DETAIL))
    parser.add_argument("id", type=identifier, help="an id; for a digest also latest or a day")
    parser.add_argument("--cursor", help="a story's members or a digest's items from here")


async def _show_run(session: Session, args: Namespace, output: Output) -> int:
    model = _DETAIL[args.kind]
    return await answered(
        session,
        output,
        "get",
        given({"kind": args.kind, "id": args.id, "cursor": args.cursor}),
        lambda structured: parsed(model, structured),
        _DETAIL_SHOWN[args.kind],
    )


_LISTS: dict[str, tuple[type[models.Result], Shown]] = {
    "streams": (models.StreamList, render.stream_list),
    "stories": (models.StoryList, render.story_list),
    "digests": (models.DigestList, render.digest_list),
    "watches": (models.WatchList, render.watch_list),
    "events": (models.TimelineList, render.timeline),
}


def _list(parser: ArgumentParser) -> None:
    parser.add_argument("kind", choices=list(_LISTS))
    parser.add_argument("--host", type=int, help="streams, watches, events: of this host, by id")
    parser.add_argument("--issue", type=int, help="events: around when this issue last began")
    parser.add_argument("--at", type=since, help="events: around 30m, 2h, 1d ago or epoch ms")
    parser.add_argument("--limit", type=int, help="at most this many, 50 at most")
    parser.add_argument("--cursor", help="the page after this cursor")


async def _list_run(session: Session, args: Namespace, output: Output) -> int:
    model, shown = _LISTS[args.kind]
    names = ("kind", "host", "issue", "at", "limit", "cursor")
    arguments = {name: getattr(args, name) for name in names}
    return await answered(
        session,
        output,
        "list",
        given(arguments),
        lambda structured: parsed(model, structured),
        shown,
    )


def _stats(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--days", type=int, help="this many days to today, 30 at most; 7 by default"
    )
    parser.add_argument("--host", type=int, help="only this host, by id")


def _logs(parser: ArgumentParser) -> None:
    parser.add_argument("stream", type=int, help="the stream, by id")
    parser.add_argument("--since", type=since, help="30m, 2h, 1d or epoch ms; 15m by default")
    parser.add_argument("--grep", help="only lines holding this")
    parser.add_argument("--limit", type=int, help="at most this many patterns, 100 at most")


def _logs_arguments(args: Namespace, _output: Output) -> dict[str, Any]:
    return given(
        {"stream": args.stream, "since": args.since, "grep": args.grep, "limit": args.limit}
    )


# --- the acts -----------------------------------------------------------------------------------


def _issue_id(parser: ArgumentParser) -> None:
    parser.add_argument("id", type=int, help="the issue, by id")


def _issue_arguments(args: Namespace, _output: Output) -> dict[str, Any]:
    return {"id": args.id}


def _note(parser: ArgumentParser) -> None:
    _issue_id(parser)
    parser.add_argument("text", help="the note; - reads it from standard input")
    parser.add_argument("--key", help="a key that makes a retried note one note")


def _note_arguments(args: Namespace, output: Output) -> dict[str, Any]:
    return given({"id": args.id, "text": words(args.text, output.stdin), "key": args.key})


_KINDS = {
    "settle": "settle",
    "snooze": "snooze",
    "fact": "fact",
    "ignore-rule": "ignore_rule",
    "quiet-hours": "quiet_hours",
    "watch": "watch",
}


def _propose(parser: ArgumentParser) -> None:
    parser.add_argument("kind", choices=list(_KINDS))
    parser.add_argument("--reason", required=True, help="why, for the owner to read")
    parser.add_argument("--issue", type=int, help="settle, snooze, watch: the issue")
    parser.add_argument("--minutes", type=int, help="snooze, quiet-hours: how long")
    parser.add_argument("--text", help="fact: what the model should know")
    parser.add_argument("--host", type=int, help="fact, quiet-hours: the host")
    parser.add_argument("--stream", type=int, help="fact, ignore-rule, quiet-hours: the stream")
    parser.add_argument("--rule", choices=["stream", "regex"], help="ignore-rule: its kind")
    parser.add_argument("--pattern", help="ignore-rule: the regular expression")
    parser.add_argument("--days", help="quiet-hours: days such as mon,tue")
    parser.add_argument("--start", help="quiet-hours: when they start, HH:MM")
    parser.add_argument(
        "--scope",
        choices=["issue", "topic-host", "topic", "stream"],
        help="watch: the issue, its topic on its host or on every host, or its whole stream",
    )
    parser.add_argument("--loud", choices=["alert", "digest"], help="watch: where it is told")


def _propose_arguments(args: Namespace, _output: Output) -> dict[str, Any]:
    change = given(
        {
            "kind": _KINDS[args.kind],
            "issue_id": args.issue,
            "minutes": args.minutes,
            "text": args.text,
            "host_id": args.host,
            "stream_id": args.stream,
            "rule": args.rule,
            "pattern": args.pattern,
            "days": None if args.days is None else args.days.split(","),
            "start": args.start,
            "scope": None if args.scope is None else args.scope.replace("-", "_"),
            "loud": args.loud,
        }
    )
    # What a kind does not take is left for the hub to refuse, by the same rules as every client.
    return {"change": change, "reason": args.reason}


# --- the resources ------------------------------------------------------------------------------


def _digest(parser: ArgumentParser) -> None:
    parser.add_argument("day", nargs="?", type=day, help="the day it is dated; the newest if none")


def _digest_uri(args: Namespace) -> str:
    return "panoptes://digest/latest" if args.day is None else f"panoptes://digest/{args.day}"


# --- any tool -----------------------------------------------------------------------------------


async def _tools_run(session: Session, _args: Namespace, output: Output) -> int:
    tools = await session.tools()
    if output.as_json:
        output.json(
            [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
        )
    else:
        output.say(render.table(["TOOL", "WHAT IT DOES"], [[t.name, t.description] for t in tools]))
    return OK


def _call(parser: ArgumentParser) -> None:
    parser.add_argument("tool", help="the tool's name, as pan tools lists it")
    parser.add_argument("arguments", nargs="?", default="{}", help="a JSON object; - reads it")


async def _call_run(session: Session, args: Namespace, output: Output) -> int:
    try:
        arguments = json.loads(words(args.arguments, output.stdin))
    except ValueError as error:
        raise PanError("The arguments are not JSON.", USAGE) from error
    if not isinstance(arguments, dict):
        raise PanError('The arguments are a JSON object, such as {"limit": 5}.', USAGE)
    answer = await session.call(args.tool, arguments)
    if answer.refusal is not None:
        return refused(output, answer, answer.refusal)
    if not output.as_json:
        output.say(clean(answer.summary))
    output.json(answer.structured)
    return OK


def _needs_attention(result: models.Overview) -> int:
    return REFUSED if result.needs else OK


def _failed(result: models.Doctor) -> int:
    return REFUSED if result.failed else OK


TABLE: tuple[Command, ...] = (
    tool_command(
        "status",
        "overview",
        "what needs attention; exits 1 when something does",
        _status,
        lambda args, _output: given({"host": args.host}),
        models.Overview,
        render.overview,
        _needs_attention,
    ),
    tool_command(
        "issues",
        "list_issues",
        "list issues, newest first",
        _issues,
        _issues_arguments,
        models.IssueList,
        render.issue_list,
    ),
    Command("show", ("get",), "an issue, a story or a digest in detail", _show, _show_run),
    Command("list", ("list",), "the streams, stories or digests, with their ids", _list, _list_run),
    tool_command(
        "stats",
        "stats",
        "figures per day: new issues, verdicts, templates seen most, model calls",
        _stats,
        lambda args, _output: given({"days": args.days, "host": args.host}),
        models.Stats,
        render.stats,
    ),
    tool_command(
        "logs",
        "read_logs",
        "a stream's recent lines",
        _logs,
        _logs_arguments,
        models.Logs,
        render.logs,
    ),
    tool_command(
        "doctor",
        "doctor",
        "the hub's checks; exits 1 when one fails",
        _nothing,
        _no_arguments,
        models.Doctor,
        render.doctor,
        _failed,
    ),
    tool_command(
        "note",
        "note_issue",
        "add an assistant's note to an issue",
        _note,
        _note_arguments,
        models.NoteKept,
        render.nothing,
    ),
    tool_command(
        "ack",
        "acknowledge_issue",
        "record that an issue was seen",
        _issue_id,
        _issue_arguments,
        models.Acknowledged,
        render.nothing,
    ),
    tool_command(
        "run",
        "run_pass",
        "ask for a pass now",
        _nothing,
        _no_arguments,
        models.PassAsked,
        render.nothing,
    ),
    tool_command(
        "assess",
        "assess_issue",
        "preview the model's assessment of an issue, saving nothing",
        _issue_id,
        _issue_arguments,
        models.AssessmentPreview,
        render.assessment,
    ),
    tool_command(
        "propose",
        "propose",
        "propose a change for the owner to decide",
        _propose,
        _propose_arguments,
        models.ProposalKept,
        render.nothing,
    ),
    resource_command(
        "digest",
        ("panoptes://digest/latest", "panoptes://digest/{date}"),
        "the newest digest, or the one dated a day",
        _digest,
        _digest_uri,
        models.DigestDetail,
        render.digest,
    ),
    resource_command(
        "facts",
        ("panoptes://facts",),
        "the facts the owner keeps for the model",
        _nothing,
        lambda _args: "panoptes://facts",
        models.Facts,
        render.facts,
    ),
    resource_command(
        "rules",
        ("panoptes://rules",),
        "the owner's ignore rules",
        _nothing,
        lambda _args: "panoptes://rules",
        models.Rules,
        render.rules,
    ),
    Command("tools", ("tools/list",), "the tools this token may call", _nothing, _tools_run),
    Command("call", ("tools/call",), "call any tool by name with JSON arguments", _call, _call_run),
)
