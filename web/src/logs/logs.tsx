import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count } from "../format";
import { typing, useKeysSetting } from "../issues/keys";
import { useMedia } from "../media";
import { Link, navigate, useQuery } from "../router";
import { ErrorAlert, messageOf, Seg, useTitle } from "../ui";
import { HOUR, type Hour, HourBars, hourOf } from "./hours";
import {
  Detail,
  type Fold,
  followed,
  levelWord,
  type Made,
  MadeWords,
  madeClass,
  type Named,
  type Pattern,
  PatternText,
  seenWords,
  worth,
} from "./made";
import { runsOf, spanWords } from "./runs";
import {
  noServices,
  serviceOf,
  ServicePicker,
  ServiceTree,
  useServices,
} from "./services";

type Range = "15m" | "1h" | "24h";
type LevelName = "info" | "warning" | "error";
type View = "lines" | "patterns";

type Choice = {
  stream: string;
  range: Range;
  // A window of its own, from a bar of the chart or a link from an issue.
  from: number | null;
  to: number | null;
  q: string;
  levels: LevelName[];
  live: boolean;
  view: View;
  // Only what is new or part of an issue.
  only: boolean;
  // Only one pattern's lines, by its fingerprint.
  pattern: string | null;
  // Runs of the same line folded into one row each, which the page does
  // itself: the hub is not asked again.
  fold: boolean;
};

type LogEvent = {
  ts_ns: string;
  stderr: boolean;
  level: number | null;
  text: string;
  pattern?: string;
  made?: Made;
};

type Answer = {
  events: LogEvent[];
  truncated: boolean;
  until_ns: string;
  matched?: number;
  cut?: boolean;
  patterns?: Pattern[];
  fold?: Fold;
  rules_cut_short?: boolean;
} & Partial<Named>;

// Each shown event carries a number of its own, since two can share a time.
type Shown = LogEvent & { n: number };

type Read =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown" };

const MIN = 60_000;
const RANGES: [Range, string, string, number][] = [
  ["15m", "15 minutes", "the last 15 minutes", 15 * MIN],
  ["1h", "1 hour", "the last hour", 60 * MIN],
  ["24h", "24 hours", "the last 24 hours", 1440 * MIN],
];
const PERIODS = RANGES.map(([range, words]) => [range, words] as const);
const DEFAULT_RANGE: Range = "1h";
// Periods the page offered before, by the one now offered that holds all of
// it, so that an old link shows no fewer lines: six hours and a day both open
// the last 24 hours, since an hour would leave most of six hours out.
const OLD_RANGES: Record<string, Range> = { "6h": "24h", "1d": "24h" };
const VIEWS: readonly (readonly [View, string])[] = [
  ["lines", "Lines"],
  ["patterns", "Patterns"],
];
const LEVEL_CHIPS: [LevelName, string][] = [
  ["info", "Info"],
  ["warning", "Warning"],
  ["error", "Error"],
];
// About a screen and a half of lines: the newest, since a log is read back
// from now. A bar or a search narrows to older ones.
const LIMIT = 170;
const TAIL_MS = 3_000;
// The most events the page keeps while it follows a stream live.
const KEEP = 2_000;
// As on the dashboard, so that a hub that has stopped answering cannot hold
// the tail for ever.
const READ_TIMEOUT_MS = 15_000;
const MAX_FILTER = 200;
const TYPING_MS = 300;
// The widths under which the stylesheet drops the list of services, and
// under which a line has no room for its level and its margin. The
// stylesheet has the same figures.
const NO_LIST = "(max-width: 1080px)";
const PHONE = "(max-width: 820px)";

function stamp(text: string | null): number | null {
  if (text === null || !/^\d{1,15}$/.test(text)) return null;
  return Number(text);
}

function levelsOf(text: string | null): LevelName[] {
  const named = new Set((text ?? "").split(","));
  return LEVEL_CHIPS.map(([level]) => level).filter((l) => named.has(l));
}

function choiceOf(query: URLSearchParams): Choice {
  const stream = query.get("stream") ?? "";
  const from = stamp(query.get("from"));
  const to = stamp(query.get("to"));
  const named = query.get("range");
  const windowed = from !== null && to !== null;
  return {
    stream: /^[1-9]\d{0,15}$/.test(stream) ? stream : "",
    range:
      RANGES.find(([r]) => r === named)?.[0] ??
      (named !== null && Object.hasOwn(OLD_RANGES, named)
        ? OLD_RANGES[named]
        : undefined) ??
      DEFAULT_RANGE,
    from: windowed ? from : null,
    to: windowed ? to : null,
    q: (query.get("q") ?? "").slice(0, MAX_FILTER),
    levels: levelsOf(query.get("level")),
    live: !windowed && query.get("live") === "1",
    view: query.get("view") === "patterns" ? "patterns" : "lines",
    only: query.get("only") === "1",
    pattern: /^[0-9a-f]{32}$/.test(query.get("pattern") ?? "")
      ? query.get("pattern")
      : null,
    fold: query.get("fold") !== "0",
  };
}

function address(choice: Choice): string {
  const query = new URLSearchParams();
  if (choice.stream !== "") query.set("stream", choice.stream);
  if (choice.from !== null && choice.to !== null) {
    query.set("from", String(choice.from));
    query.set("to", String(choice.to));
  } else if (choice.range !== DEFAULT_RANGE) {
    query.set("range", choice.range);
  }
  if (choice.q !== "") query.set("q", choice.q);
  if (choice.levels.length > 0) query.set("level", choice.levels.join(","));
  if (choice.live && choice.from === null) query.set("live", "1");
  if (choice.view === "patterns") query.set("view", "patterns");
  if (choice.only) query.set("only", "1");
  if (choice.pattern !== null) query.set("pattern", choice.pattern);
  if (!choice.fold) query.set("fold", "0");
  const search = query.toString();
  return search === "" ? "/logs" : `/logs?${search}`;
}

// Another service keeps the period and what narrows the lines, and lets go
// of the hour and the pattern, which were the service's own.
function serviceAddress(choice: Choice, stream: string): string {
  return address({ ...choice, stream, from: null, to: null, pattern: null });
}

function narrowing(choice: Choice, query: URLSearchParams) {
  if (choice.q !== "") query.set("q", choice.q);
  if (choice.levels.length > 0) query.set("level", choice.levels.join(","));
  if (choice.only) query.set("only", "1");
  if (choice.pattern !== null) query.set("pattern", choice.pattern);
  query.set("limit", String(LIMIT));
}

function windowStart(choice: Choice): number {
  if (choice.from !== null) return choice.from;
  const span = RANGES.find(([r]) => r === choice.range)?.[3] ?? HOUR;
  return Date.now() - span;
}

function windowRequest(choice: Choice, start: number): string {
  const query = new URLSearchParams();
  query.set("from_ms", String(start));
  if (choice.from !== null && choice.to !== null) {
    query.set("to_ms", String(choice.to));
  }
  narrowing(choice, query);
  // A sample of each pattern, so that a line that comes once an hour is not
  // lost among the noise.
  query.set("sample", "1");
  return `/api/streams/${choice.stream}/logs?${query.toString()}`;
}

// From its position, with the period's start, which tells the hub what is
// new.
function tailRequest(choice: Choice, after: string, start: number): string {
  const query = new URLSearchParams({ after_ns: after });
  query.set("from_ms", String(start));
  narrowing(choice, query);
  return `/api/streams/${choice.stream}/logs?${query.toString()}`;
}

function millis(tsNs: string): number {
  try {
    return Number(BigInt(tsNs) / 1_000_000n);
  } catch {
    return 0;
  }
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function timeOf(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
}

function useHidden(): boolean {
  const [hidden, setHidden] = useState(document.hidden);
  useEffect(() => {
    const update = () => {
      setHidden(document.hidden);
    };
    document.addEventListener("visibilitychange", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  return hidden;
}

async function read<T>(path: string, controller: AbortController): Promise<T> {
  const timer = window.setTimeout(() => {
    controller.abort();
  }, READ_TIMEOUT_MS);
  try {
    return await api<T>("GET", path, undefined, controller.signal);
  } finally {
    window.clearTimeout(timer);
  }
}

function failure(caught: unknown, controller: AbortController): string {
  return controller.signal.aborted
    ? "The hub did not answer in time."
    : messageOf(caught);
}

function windowKey(choice: Choice): string {
  return [
    choice.stream,
    choice.range,
    choice.from,
    choice.to,
    choice.q,
    choice.levels.join(","),
    choice.only,
    choice.pattern,
  ].join("|");
}

// Reads the chosen window, then, while live, what came after it every few
// seconds; one read at a time, and none while the page is hidden.
function useLogs(choice: Choice, hidden: boolean) {
  const [state, setState] = useState<Read>({ kind: "idle" });
  const [events, setEvents] = useState<Shown[]>([]);
  const [matched, setMatched] = useState(0);
  const [cut, setCut] = useState(false);
  const [skipped, setSkipped] = useState(false);
  const [dropped, setDropped] = useState(false);
  const [tailError, setTailError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [sampled, setSampled] = useState(false);
  const [patterns, setPatterns] = useState<Pattern[]>([]);
  const [fold, setFold] = useState<Fold | null>(null);
  // What a tail adds to, as of the last answer rather than the last render.
  const patternsNow = useRef<Pattern[]>([]);
  const foldNow = useRef<Fold | null>(null);
  function keepPatterns(next: Pattern[]) {
    patternsNow.current = next;
    setPatterns(next);
  }
  function keepFold(next: Fold | null) {
    foldNow.current = next;
    setFold(next);
  }
  const [rulesCut, setRulesCut] = useState(false);
  const [named, setNamed] = useState<Named>({ rules: {}, issues: {} });
  const start = useRef(0);
  const shown = useRef<Shown[]>([]);
  const until = useRef<string | null>(null);
  const busy = useRef(false);
  const reading = useRef<AbortController | null>(null);
  const numbered = useRef(0);
  const key = windowKey(choice);

  function number(found: LogEvent[]): Shown[] {
    return found.map((e) => ({ ...e, n: (numbered.current += 1) }));
  }

  function show(next: Shown[]) {
    shown.current = next;
    setEvents(next);
  }

  async function load() {
    reading.current?.abort();
    until.current = null;
    setReady(false);
    show([]);
    setMatched(0);
    setCut(false);
    setSkipped(false);
    setDropped(false);
    setTailError(null);
    setSampled(false);
    keepPatterns([]);
    keepFold(null);
    setRulesCut(false);
    setNamed({ rules: {}, issues: {} });
    if (choice.stream === "") {
      reading.current = null;
      busy.current = false;
      setState({ kind: "idle" });
      return;
    }
    const controller = new AbortController();
    reading.current = controller;
    busy.current = true;
    setState({ kind: "loading" });
    try {
      start.current = windowStart(choice);
      const answer = await read<Answer>(
        windowRequest(choice, start.current),
        controller,
      );
      if (reading.current !== controller) return;
      until.current = answer.until_ns;
      show(number(answer.events));
      setMatched(answer.matched ?? answer.events.length);
      setCut(answer.cut ?? false);
      setSampled(answer.truncated && !(answer.cut ?? false));
      keepPatterns(answer.patterns ?? []);
      keepFold(answer.fold ?? null);
      setRulesCut(answer.rules_cut_short ?? false);
      setNamed({ rules: answer.rules ?? {}, issues: answer.issues ?? {} });
      setState({ kind: "shown" });
      setReady(true);
    } catch (caught) {
      if (reading.current !== controller) return;
      setState({ kind: "failed", message: failure(caught, controller) });
    } finally {
      if (reading.current === controller) busy.current = false;
    }
  }

  async function tail() {
    const after = until.current;
    if (busy.current || after === null) return;
    const controller = new AbortController();
    reading.current = controller;
    busy.current = true;
    try {
      const answer = await read<Answer>(
        tailRequest(choice, after, start.current),
        controller,
      );
      if (reading.current !== controller) return;
      until.current = answer.until_ns;
      setTailError(null);
      setNamed((was) => ({
        rules: { ...was.rules, ...answer.rules },
        issues: { ...was.issues, ...answer.issues },
      }));
      const merged = followed(
        { patterns: patternsNow.current, fold: foldNow.current },
        answer,
      );
      keepPatterns(merged.patterns);
      keepFold(merged.fold);
      if (answer.truncated) setSkipped(true);
      if (answer.rules_cut_short === true) setRulesCut(true);
      if (answer.events.length > 0) {
        const all = [...shown.current, ...number(answer.events)];
        if (all.length > KEEP) setDropped(true);
        setMatched((n) => n + (answer.matched ?? answer.events.length));
        show(all.slice(-KEEP));
      }
    } catch (caught) {
      if (reading.current !== controller) return;
      setTailError(failure(caught, controller));
    } finally {
      if (reading.current === controller) {
        busy.current = false;
        reading.current = null;
      }
    }
  }

  useEffect(() => {
    void load();
  }, [key]);

  useEffect(
    () => () => {
      reading.current?.abort();
      reading.current = null;
    },
    [],
  );

  const following = choice.live && ready && !hidden;
  useEffect(() => {
    if (!following) return;
    const timer = window.setInterval(() => {
      void tail();
    }, TAIL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [following, key]);

  return {
    state,
    events,
    matched,
    cut,
    skipped,
    dropped,
    tailError,
    load,
    sampled,
    patterns,
    fold,
    rulesCut,
    named,
  };
}

// The stream's stored hours, for the chart; a chart that cannot be read is
// left out, and the lines are shown without it.
function useHours(stream: string): Hour[] | null {
  const [hours, setHours] = useState<Hour[] | null>(null);
  useEffect(() => {
    setHours(null);
    if (stream === "") return;
    const controller = new AbortController();
    read<{ hours: Hour[] }>(`/api/streams/${stream}/hours`, controller)
      .then((body) => {
        setHours(body.hours);
      })
      .catch(() => {
        // Left out: the lines are what the page is for.
      });
    return () => {
      controller.abort();
    };
  }, [stream]);
  return hours;
}

function SearchField(props: {
  value: string;
  field: { current: HTMLInputElement | null };
  keys: boolean;
  onChange: (q: string) => void;
}) {
  const [text, setText] = useState(props.value);
  const onChange = useRef(props.onChange);
  onChange.current = props.onChange;
  // The field follows the address when it changes from outside it.
  useEffect(() => {
    setText(props.value);
  }, [props.value]);
  useEffect(() => {
    if (text.trim() === props.value) return;
    const timer = window.setTimeout(() => {
      onChange.current(text.trim().slice(0, MAX_FILTER));
    }, TYPING_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [text]);
  return (
    <input
      ref={props.field}
      class="input logs-search"
      type="search"
      placeholder="Search these lines"
      aria-label="Search these lines"
      aria-keyshortcuts={props.keys ? "/" : undefined}
      maxLength={MAX_FILTER}
      spellcheck={false}
      autocapitalize="off"
      value={text}
      onInput={(event) => {
        setText(event.currentTarget.value);
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") onChange.current(text.trim());
        if (event.key === "Escape") event.currentTarget.blur();
      }}
    />
  );
}

// What the hub redacted is drawn as a token and never as a value.
function Text(props: { text: string }) {
  const parts = props.text.split("[redacted]");
  return (
    <>
      {parts.map((part, index) => (
        <span key={index}>
          {index > 0 && <span class="logs-tok">redacted</span>}
          {part}
        </span>
      ))}
    </>
  );
}

type LinesProps = {
  patterns: Map<string, Pattern>;
  named: Named;
  period: string;
  now: number;
  phone: boolean;
  onPattern: (fingerprint: string) => void;
};

// Each line is a button that opens it in place. What became of it is in its
// margin, outside the button, since for an issue's line that is a link. A
// phone has room for the time and the text alone, so there the level and
// what became of the line are said in the opened line.
function Line(
  props: LinesProps & {
    event: Shown;
    open: boolean;
    inRun: boolean;
    onToggle: () => void;
  },
) {
  const { event, open } = props;
  const ms = millis(event.ts_ns);
  const level = levelWord(event.level);
  const pattern =
    event.pattern === undefined ? undefined : props.patterns.get(event.pattern);
  return (
    <li
      class={`logline${madeClass(event.made, props.named)}${props.inRun ? " in-run" : ""}${open ? " open" : ""}`}
    >
      <i aria-hidden="true" />
      <button type="button" aria-expanded={open} onClick={props.onToggle}>
        <time dateTime={new Date(ms).toISOString()}>{timeOf(ms)}</time>
        {!props.phone && <span class="level">{level}</span>}
        <span class="text">
          <Text text={event.text} />
        </span>
      </button>
      {!props.phone && event.made !== undefined && (
        <span class="made">
          <MadeWords made={event.made} named={props.named} />
        </span>
      )}
      {open && (
        <Detail
          text={event.text}
          pattern={pattern}
          made={event.made}
          period={props.period}
          now={props.now}
          what={
            props.phone && (level !== "" || event.made !== undefined) ? (
              <p class="logs-what">
                {level !== "" && <span class="level">{level}</span>}
                <span class="made">
                  <MadeWords made={event.made} named={props.named} />
                </span>
              </p>
            ) : undefined
          }
          onPattern={() => {
            if (event.pattern !== undefined) props.onPattern(event.pattern);
          }}
        />
      )}
    </li>
  );
}

// A run of one pattern with one outcome, folded into a row of its newest
// line with how many and over what time; opened, its lines follow it.
function Run(
  props: LinesProps & { lines: Shown[]; open: boolean; onToggle: () => void },
) {
  const newest = props.lines[0] as Shown;
  const ms = millis(newest.ts_ns);
  const span = spanWords(millis((props.lines.at(-1) as Shown).ts_ns), ms);
  const n = count(props.lines.length);
  return (
    <li
      class={`logline logs-run${madeClass(newest.made, props.named)}${props.open ? " open" : ""}`}
    >
      <i aria-hidden="true" />
      <button
        type="button"
        aria-expanded={props.open}
        // The count and the span are said in words, and the text after them,
        // since a sign and a figure read badly aloud.
        aria-label={`${n} lines from ${span}, the newest: ${newest.text}`}
        onClick={props.onToggle}
      >
        <time dateTime={new Date(ms).toISOString()}>{timeOf(ms)}</time>
        {!props.phone && <span class="level">{levelWord(newest.level)}</span>}
        <span class="text">
          <Text text={newest.text} />
        </span>
        <span class="count" aria-hidden="true">
          {`×${n}, ${span}`}
        </span>
      </button>
      {!props.phone && newest.made !== undefined && (
        <span class="made">
          <MadeWords made={newest.made} named={props.named} />
        </span>
      )}
    </li>
  );
}

function Lines(props: LinesProps & { events: Shown[]; fold: boolean }) {
  const [opened, setOpened] = useState<number | null>(null);
  const [openRuns, setOpenRuns] = useState<ReadonlySet<number>>(new Set());
  // Newest first, as a log is read back from now. A run folds what the read
  // returned, so after a search or a level it folds only the lines found.
  const rows = runsOf([...props.events].reverse(), props.fold);
  const line = (event: Shown, inRun: boolean) => {
    const open = opened === event.n;
    return (
      <Line
        key={event.n}
        {...props}
        event={event}
        open={open}
        inRun={inRun}
        onToggle={() => {
          setOpened(open ? null : event.n);
        }}
      />
    );
  };
  return (
    <ol class="logs-lines" aria-label="Lines, newest first">
      {rows.flatMap((row) => {
        if (row.kind === "line") return [line(row.line, false)];
        const open = openRuns.has(row.key);
        return [
          <Run
            key={`run-${String(row.key)}`}
            {...props}
            lines={row.lines}
            open={open}
            onToggle={() => {
              const next = new Set(openRuns);
              if (open) next.delete(row.key);
              else next.add(row.key);
              setOpenRuns(next);
            }}
          />,
          ...(open ? row.lines.map((event) => line(event, true)) : []),
        ];
      })}
    </ol>
  );
}

function Patterns(props: {
  patterns: Pattern[];
  fold: Fold | null;
  named: Named;
  only: boolean;
  now: number;
  onPattern: (fingerprint: string) => void;
}) {
  const rows = props.patterns.filter((p) => !props.only || worth(p.made));
  const total = Math.max(1, props.fold?.lines ?? 0);
  if (rows.length === 0) return <p class="logs-foot">No pattern matches.</p>;
  return (
    <div class="logs-scroll">
      <table class="logs-patterns">
        <thead>
          <tr>
            <th scope="col">Pattern</th>
            <th scope="col">Level</th>
            <th scope="col" class="lines">
              Lines
            </th>
            <th scope="col" class="share">
              <span class="sr">Share of the lines</span>
            </th>
            <th scope="col">First seen</th>
            <th scope="col">What Panoptes made of it</th>
            <th scope="col">
              <span class="sr">Its lines</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((pattern) => {
            const share = Math.max(1, (pattern.lines / total) * 100);
            return (
              <tr
                key={pattern.fingerprint}
                class={madeClass(pattern.made, props.named).trim()}
              >
                <td class="pattern">
                  <div>
                    <i aria-hidden="true" />
                    <span>
                      <PatternText text={pattern.text} />
                    </span>
                  </div>
                </td>
                <td class="level">{levelWord(pattern.level)}</td>
                <td class="lines">{count(pattern.lines)}</td>
                <td class="share">
                  <span>
                    <i style={{ width: `${share.toFixed(1)}%` }} />
                  </span>
                </td>
                <td class="seen">
                  {seenWords(pattern.first_seen_ms, props.now)}
                </td>
                <td class="made">
                  <MadeWords made={pattern.made} named={props.named} />
                </td>
                <td>
                  <button
                    type="button"
                    class="btn"
                    onClick={() => {
                      props.onPattern(pattern.fingerprint);
                    }}
                  >
                    Show its lines
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function rangeWords(choice: Choice): string {
  if (choice.from !== null && choice.to !== null) {
    return `from ${timeOf(choice.from)} to ${timeOf(choice.to)}`;
  }
  return `in ${RANGES.find(([r]) => r === choice.range)?.[2] ?? "the last hour"}`;
}

function linesWord(n: number): string {
  return n === 1 ? "line" : "lines";
}

// The sentence under the heading, which folds the lines to their patterns.
function summary(
  choice: Choice,
  matched: number,
  cut: boolean,
  fold: Fold | null,
): string {
  const narrowed = choice.q !== "" || choice.levels.length > 0;
  const lines = fold?.lines ?? matched;
  const head = `${cut ? "More than " : ""}${count(lines)} ${linesWord(lines)} ${rangeWords(choice)}${
    narrowed ? (lines === 1 ? " that matches" : " that match") : ""
  }`;
  if (fold === null) return `${head}.`;
  const ignored =
    fold.lines > 0 ? Math.round((fold.ignored / fold.lines) * 100) : 0;
  const folded = `${head} ${lines === 1 ? "comes" : "come"} down to ${count(fold.patterns)} ${
    fold.patterns === 1 ? "pattern" : "patterns"
  }.`;
  const inIssue =
    fold.in_issue > 0
      ? `${count(fold.in_issue)} of them ${fold.in_issue === 1 ? "belongs" : "belong"} to an open issue`
      : "None belongs to an open issue";
  const rules =
    fold.lines > 0 && fold.ignored > 0
      ? `, and your rules ignore ${String(ignored)} % of the lines`
      : "";
  return `${folded} ${inIssue}${rules}.`;
}

export function Logs() {
  const query = useQuery();
  const choice = choiceOf(query);
  const { listed, reload } = useServices();
  const hidden = useHidden();
  const [keys] = useKeysSetting();
  const noList = useMedia(NO_LIST);
  const phone = useMedia(PHONE);
  const found = serviceOf(listed, choice.stream);
  // A gone container's logs cannot be read any more, so the page shows no
  // reader for one, and asks the hub for no lines until the services are
  // known, which say whether the one chosen is gone.
  const gone = found?.service.gone === true;
  const opened = gone ? "" : choice.stream;
  const reading = listed.kind === "loading" ? "" : opened;
  const fromHomeAssistant = found?.host.kind === "home_assistant";
  const windowed = choice.from !== null;
  // Home Assistant's journal cannot be followed by time, since many of its
  // lines carry none; and until the services are known, neither can be told.
  const canFollow =
    listed.kind !== "loading" && !fromHomeAssistant && !windowed;
  const live = choice.live && canFollow;
  const logs = useLogs({ ...choice, stream: reading, live }, hidden);
  const hours = useHours(reading);
  const search = useRef<HTMLInputElement>(null);
  const liveNote = useId();
  const now = Date.now();

  useEffect(() => {
    if (!keys) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "/" || typing(event.target)) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      event.preventDefault();
      search.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [keys]);

  function choose(change: Partial<Choice>) {
    const next = address({ ...choice, ...change });
    // Unchanged choices read again, so that a period ending now ends now again.
    if (next === address(choice)) void logs.load();
    else navigate(next, { replace: true });
  }

  function chooseHour(hourMs: number | null) {
    if (hourMs === null) {
      choose({ from: null, to: null });
      return;
    }
    choose({ from: hourMs, to: hourMs + HOUR - 1, live: false });
  }

  function toggleLevel(level: LevelName) {
    const on = choice.levels.includes(level);
    const next = LEVEL_CHIPS.map(([l]) => l).filter((l) =>
      l === level ? !on : choice.levels.includes(l),
    );
    choose({ levels: next });
  }

  const chosenHour =
    choice.from !== null &&
    choice.to === choice.from + HOUR - 1 &&
    choice.from % HOUR === 0
      ? choice.from
      : null;
  const none = noServices(listed);
  const title =
    found === null ? "Logs" : `${found.service.name} on ${found.host.name}`;
  useTitle(found === null ? "Logs" : `Logs of ${title}`);
  const shownCount = logs.events.length;
  const byPattern = new Map(logs.patterns.map((p) => [p.fingerprint, p]));
  const scoped =
    choice.pattern === null ? undefined : byPattern.get(choice.pattern);
  const more = logs.matched > shownCount;

  function shownWords(): string {
    const narrowed =
      choice.q !== "" ||
      choice.levels.length > 0 ||
      choice.only ||
      choice.pattern !== null;
    if (shownCount === 0) {
      const old =
        choice.to !== null && choice.to < now
          ? " The source may no longer keep lines this old."
          : "";
      return narrowed
        ? `No line matches. Clear a filter, or choose a longer period.${old}`
        : `No lines in this period. Choose a longer one, or another hour.${old}`;
    }
    const lines = `${count(shownCount)} ${linesWord(shownCount)}`;
    if (logs.dropped)
      return `Showing the newest ${lines}; older ones were dropped from this page.`;
    if (logs.cut)
      return `Showing the newest ${lines}. There are more than Panoptes reads at once: choose an hour, or search.`;
    if (more && logs.sampled)
      return `Showing ${lines} of ${count(logs.matched)}: a sample of each pattern, newest first.`;
    if (more)
      return `Showing the newest ${count(shownCount)} of ${count(logs.matched)} lines. Choose an hour, or search, to see older ones.`;
    return `Showing all ${lines}, newest first.`;
  }

  function showPattern(fingerprint: string) {
    choose({ pattern: fingerprint, view: "lines" });
  }

  return (
    <div class="logs">
      {!noList && (
        <ServiceTree
          listed={listed}
          chosen={choice.stream}
          hrefOf={(id) => serviceAddress(choice, String(id))}
          onRetry={reload}
        />
      )}
      <div class="logs-reader">
        {noList && (
          <ServicePicker
            listed={listed}
            chosen={choice.stream}
            describedBy={
              fromHomeAssistant && choice.stream !== "" ? liveNote : undefined
            }
            onChoose={(stream) => {
              navigate(serviceAddress(choice, stream));
            }}
            onRetry={reload}
          />
        )}
        <header class="logs-head">
          <div>
            <h1>{title}</h1>
            {choice.stream === "" ? (
              <p class="logs-lede">
                {none
                  ? "There are no services to read yet."
                  : "Choose a service to read its lines."}
              </p>
            ) : gone ? (
              <p class="logs-lede">
                Its container is gone, and its logs can no longer be read.{" "}
                <Link href="/logs">Choose another service</Link>, or see{" "}
                <Link
                  href={`/hosts/${String(found.host.id)}/services/${choice.stream}`}
                >
                  what Panoptes knows of it
                </Link>
                .
              </p>
            ) : logs.state.kind === "loading" || logs.state.kind === "idle" ? (
              <p class="logs-lede" role="status">
                Reading the lines.
              </p>
            ) : (
              logs.state.kind === "shown" && (
                <p class="logs-lede">
                  {summary(choice, logs.matched, logs.cut, logs.fold)}
                </p>
              )
            )}
          </div>
          {opened !== "" && (
            <div class="logs-tools">
              <Seg<Range | "window">
                label="Period"
                value={windowed ? "window" : choice.range}
                options={PERIODS}
                again
                onChange={(range) => {
                  if (range !== "window")
                    choose({ range, from: null, to: null });
                }}
              />
              <Seg
                label="View"
                value={choice.view}
                options={VIEWS}
                onChange={(view) => {
                  choose({ view });
                }}
              />
              <button
                type="button"
                class="btn"
                aria-pressed={live}
                aria-disabled={canFollow ? undefined : "true"}
                aria-describedby={
                  fromHomeAssistant || windowed ? liveNote : undefined
                }
                onClick={() => {
                  if (canFollow) choose({ live: !live });
                }}
              >
                Follow live
              </button>
            </div>
          )}
        </header>
        {opened !== "" && fromHomeAssistant && (
          <p id={liveNote} class="logs-note">
            Home Assistant's logs show their latest 500 entries, and a line
            without a time of its own takes the time of the line before it, so
            they cannot be followed live. Choose the period again to see newer
            entries.
          </p>
        )}
        {opened !== "" && windowed && !fromHomeAssistant && (
          <p id={liveNote} class="logs-note">
            Follow live reads on from now, so it waits until the whole period is
            shown again.
          </p>
        )}
        {opened !== "" && (
          <section aria-label="Log lines">
            {hours !== null && hours.length > 0 && (
              <HourBars
                hours={hours}
                chosen={chosenHour}
                now={now}
                onChoose={chooseHour}
              />
            )}
            {(windowed || choice.pattern !== null) && (
              <div class="logs-scope">
                <span>
                  {choice.from !== null &&
                    choice.to !== null &&
                    (chosenHour !== null
                      ? `Only ${hourOf(chosenHour)} to ${hourOf(chosenHour + HOUR)}. `
                      : `Only ${timeOf(choice.from)} to ${timeOf(choice.to)}. `)}
                  {choice.pattern !== null && (
                    <>
                      Only the pattern{" "}
                      <span class="logs-pattern">
                        {scoped === undefined ? (
                          "you chose"
                        ) : (
                          <PatternText text={scoped.text} />
                        )}
                      </span>
                    </>
                  )}
                </span>
                <button
                  type="button"
                  class="btn"
                  onClick={() => {
                    choose({ from: null, to: null, pattern: null });
                  }}
                >
                  Show everything again
                </button>
              </div>
            )}
            <div class="logs-bar">
              <SearchField
                value={choice.q}
                field={search}
                keys={keys}
                onChange={(q) => {
                  choose({ q });
                }}
              />
              <div class="logs-levels" role="group" aria-label="Level">
                {LEVEL_CHIPS.map(([level, words]) => (
                  <button
                    key={level}
                    type="button"
                    class="logs-chip"
                    aria-pressed={choice.levels.includes(level)}
                    onClick={() => {
                      toggleLevel(level);
                    }}
                  >
                    {words}
                  </button>
                ))}
              </div>
              {choice.view === "lines" && (
                <button
                  type="button"
                  class="logs-chip"
                  aria-pressed={choice.fold}
                  onClick={() => {
                    choose({ fold: !choice.fold });
                  }}
                >
                  Fold repeats
                </button>
              )}
              <button
                type="button"
                class="logs-chip"
                aria-pressed={choice.only}
                onClick={() => {
                  choose({ only: !choice.only });
                }}
              >
                Only what is new or part of an issue
              </button>
            </div>
            {live && (
              <p class="logs-status" role="status">
                {hidden
                  ? "Paused while this page is hidden."
                  : "Following live: new lines are read every 3 s and shown at the top."}
              </p>
            )}
            {logs.state.kind === "failed" && (
              <div class="logs-failed">
                <ErrorAlert message={logs.state.message} />
                <button
                  type="button"
                  class="btn"
                  onClick={() => {
                    void logs.load();
                  }}
                >
                  Try again
                </button>
              </div>
            )}
            {logs.state.kind === "shown" && (
              <>
                {logs.tailError !== null && (
                  <div class="logs-failed">
                    <ErrorAlert message={logs.tailError} />
                  </div>
                )}
                {logs.skipped && (
                  <p class="logs-status">
                    Lines came faster than Panoptes reads them; some were
                    skipped.
                  </p>
                )}
                {choice.view === "patterns" ? (
                  <Patterns
                    patterns={logs.patterns}
                    fold={logs.fold}
                    named={logs.named}
                    only={choice.only}
                    now={now}
                    onPattern={showPattern}
                  />
                ) : (
                  shownCount > 0 && (
                    <Lines
                      events={logs.events}
                      fold={choice.fold}
                      patterns={byPattern}
                      named={logs.named}
                      period={rangeWords(choice)}
                      now={now}
                      phone={phone}
                      onPattern={showPattern}
                    />
                  )
                )}
                {choice.view === "lines" && (
                  <p class="logs-foot">
                    {`${shownWords()} Read from ${found?.host.name ?? "the host"} just now and redacted on the hub. Panoptes stores none of it.`}
                  </p>
                )}
                {logs.rulesCut && (
                  <p class="logs-foot">
                    Your pattern rules took too long on these lines, so some
                    were judged without them.
                  </p>
                )}
              </>
            )}
          </section>
        )}
      </div>
    </div>
  );
}
