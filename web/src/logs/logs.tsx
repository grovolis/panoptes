import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView } from "../dashboard/dashboard";
import { count } from "../format";
import { typing, useKeysSetting } from "../issues/keys";
import { navigate, useQuery } from "../router";
import { StreamOptions, useSources } from "../streams";
import { ErrorAlert, messageOf, useTitle } from "../ui";
import {
  type Fold,
  followed,
  type Made,
  MadeWords,
  madeClasses,
  type Named,
  Opened,
  type Pattern,
  PatternText,
  seenWords,
  worth,
} from "./made";
import { HOUR, hourOf, Volume, type VolumeHour } from "./volume";

type Range = "15m" | "1h" | "24h";
type LevelName = "info" | "warning" | "error";
type View = "lines" | "patterns";

type Choice = {
  stream: string;
  range: Range;
  // A window of its own, from a bar of the strip or a link from an issue.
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
const DEFAULT_RANGE: Range = "1h";
// Periods the page offered before, by the one now offered that holds all of
// it, so that an old link shows no fewer lines: six hours and a day both open
// the last 24 hours, since an hour would leave most of six hours out.
const OLD_RANGES: Record<string, Range> = { "6h": "24h", "1d": "24h" };
const VIEWS: [View, string][] = [
  ["lines", "Lines"],
  ["patterns", "Patterns"],
];
const LEVEL_CHIPS: [LevelName, string][] = [
  ["info", "Info"],
  ["warning", "Warning"],
  ["error", "Error"],
];
// The level as a line's own word, with the colour of its chip.
const LEVEL_WORDS: Record<number, [string, LevelName]> = {
  10: ["Debug", "info"],
  20: ["Info", "info"],
  30: ["Warning", "warning"],
  40: ["Error", "error"],
  50: ["Critical", "error"],
};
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
  const search = query.toString();
  return search === "" ? "/logs" : `/logs?${search}`;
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

// The stream's stored hours, for the strip; a strip that cannot be read is
// left out, and the lines are shown without it.
function useHours(stream: string): VolumeHour[] | null {
  const [hours, setHours] = useState<VolumeHour[] | null>(null);
  useEffect(() => {
    setHours(null);
    if (stream === "") return;
    const controller = new AbortController();
    read<{ hours: VolumeHour[] }>(`/api/streams/${stream}/hours`, controller)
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
      class="lg-search"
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
          {index > 0 && <span class="lg-tok">redacted</span>}
          {part}
        </span>
      ))}
    </>
  );
}

function Lines(props: {
  events: Shown[];
  patterns: Map<string, Pattern>;
  named: Named;
  period: string;
  now: number;
  onPattern: (fingerprint: string) => void;
}) {
  const [opened, setOpened] = useState<number | null>(null);
  // Newest first, as a log is read back from now.
  const newest = [...props.events].reverse();
  return (
    <ol class="lg-lines" aria-label="Lines, newest first">
      {newest.map((event) => {
        const ms = millis(event.ts_ns);
        const level = event.level === null ? null : LEVEL_WORDS[event.level];
        const open = opened === event.n;
        const pattern =
          event.pattern === undefined
            ? undefined
            : props.patterns.get(event.pattern);
        return (
          <li key={event.n}>
            <button
              type="button"
              class={`lg-ln${madeClasses(event.made, props.named)}${open ? " on" : ""}`}
              aria-expanded={open}
              onClick={() => {
                setOpened(open ? null : event.n);
              }}
            >
              <time dateTime={new Date(ms).toISOString()}>{timeOf(ms)}</time>
              <span class={level ? `lg-lv lv-${level[1]}` : "lg-lv"}>
                {level?.[0] ?? ""}
              </span>
              <span class="lg-txt">
                <Text text={event.text} />
              </span>
              <MadeWords made={event.made} named={props.named} />
            </button>
            {open && (
              <Opened
                text={event.text}
                pattern={pattern}
                made={event.made}
                period={props.period}
                now={props.now}
                onPattern={() => {
                  if (event.pattern !== undefined)
                    props.onPattern(event.pattern);
                }}
              />
            )}
          </li>
        );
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
  if (rows.length === 0) return <p class="lg-foot">No pattern matches.</p>;
  return (
    <div class="lg-pats-box">
      <table class="lg-pats">
        <thead>
          <tr>
            <th scope="col">Pattern</th>
            <th scope="col">Level</th>
            <th scope="col" class="num">
              Lines
            </th>
            <th scope="col" class="lg-share">
              <span class="sr">Share of the lines</span>
            </th>
            <th scope="col">First seen</th>
            <th scope="col">What Panoptes made of it</th>
            <th scope="col">
              <span class="sr">Lines</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((pattern) => {
            const level =
              pattern.level === null ? null : LEVEL_WORDS[pattern.level];
            const share = Math.max(1, (pattern.lines / total) * 100);
            return (
              <tr
                key={pattern.fingerprint}
                class={`lg-prow${madeClasses(pattern.made, props.named)}`}
              >
                <td class="lg-pat">
                  <PatternText text={pattern.text} />
                </td>
                <td class="lg-plv">
                  <span class={level ? `lg-lv lv-${level[1]}` : "lg-lv"}>
                    {level?.[0] ?? ""}
                  </span>
                </td>
                <td class="num">{count(pattern.lines)}</td>
                <td class="lg-share">
                  <i style={{ width: `${share.toFixed(1)}%` }} />
                </td>
                <td class="lg-seen">
                  {seenWords(pattern.first_seen_ms, props.now)}
                </td>
                <td>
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

function Summary(props: {
  choice: Choice;
  matched: number;
  cut: boolean;
  shown: boolean;
  fold: Fold | null;
}) {
  const { choice, fold } = props;
  const narrowed = choice.q !== "" || choice.levels.length > 0;
  if (!props.shown) return null;
  const lines = fold?.lines ?? props.matched;
  const head = (
    <>
      <b>
        {props.cut ? "More than " : ""}
        {count(lines)} {linesWord(lines)}
      </b>{" "}
      {rangeWords(choice)}
      {narrowed ? (lines === 1 ? " that matches" : " that match") : ""}
    </>
  );
  if (fold === null) return <p class="lg-sum">{head}.</p>;
  const ignored =
    fold.lines > 0 ? Math.round((fold.ignored / fold.lines) * 100) : 0;
  return (
    <p class="lg-sum">
      {head} {lines === 1 ? "comes" : "come"} down to{" "}
      <b>
        {count(fold.patterns)} {fold.patterns === 1 ? "pattern" : "patterns"}
      </b>
      .{" "}
      {fold.in_issue > 0 ? (
        <>
          <b>{count(fold.in_issue)}</b> of them{" "}
          {fold.in_issue === 1 ? "belongs" : "belong"} to an open issue
        </>
      ) : (
        "None belongs to an open issue"
      )}
      {fold.lines > 0 && fold.ignored > 0
        ? `, and your rules ignore ${String(ignored)} % of the lines`
        : ""}
      .
    </p>
  );
}

function hostOf(sources: SourceView[] | null, stream: string) {
  const source = sources?.find((s) =>
    s.streams.some((st) => String(st.id) === stream),
  );
  const found = source?.streams.find((st) => String(st.id) === stream);
  return { source, name: found?.name ?? null };
}

export function Logs() {
  const query = useQuery();
  const choice = choiceOf(query);
  const sources = useSources();
  const hidden = useHidden();
  const [keys] = useKeysSetting();
  const { source, name } = hostOf(sources, choice.stream);
  const fromHomeAssistant = source?.kind === "home_assistant";
  const windowed = choice.from !== null;
  // Home Assistant's journal cannot be followed by time, since many of its
  // lines carry none; and until the sources are known, neither can be told.
  const canFollow = sources !== null && !fromHomeAssistant && !windowed;
  const live = choice.live && canFollow;
  const logs = useLogs({ ...choice, live }, hidden);
  const hours = useHours(choice.stream);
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
  const noStreams =
    sources !== null && sources.every((s) => s.streams.length === 0);
  const title =
    name === null
      ? "Logs"
      : source === undefined
        ? name
        : `${name} on ${source.name}`;
  useTitle(name === null ? "Logs" : `Logs of ${title}`);
  const shownCount = logs.events.length;
  const byPattern = new Map(logs.patterns.map((p) => [p.fingerprint, p]));
  const scoped =
    choice.pattern === null ? undefined : byPattern.get(choice.pattern);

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
  const more = logs.matched > shownCount;

  return (
    <div class="logs-page">
      <header class="lg-head">
        <div>
          <h1>{title}</h1>
          {choice.stream === "" ? (
            <p class="lg-sum">
              {noStreams
                ? "There are no streams to read yet."
                : "Choose a stream to read its lines."}
            </p>
          ) : (
            <Summary
              choice={choice}
              matched={logs.matched}
              cut={logs.cut}
              shown={logs.state.kind === "shown"}
              fold={logs.fold}
            />
          )}
        </div>
        <div class="lg-controls">
          <span class="select-box">
            <select
              class="select"
              aria-label="Stream"
              aria-describedby={fromHomeAssistant ? liveNote : undefined}
              value={choice.stream}
              onChange={(event) => {
                choose({
                  stream: event.currentTarget.value,
                  from: null,
                  to: null,
                });
              }}
            >
              {choice.stream === "" && (
                <option value="">Choose a stream</option>
              )}
              {/* A stream the list does not hold, or not yet, is still chosen. */}
              {choice.stream !== "" && name === null && (
                <option value={choice.stream}>Stream {choice.stream}</option>
              )}
              {sources !== null && <StreamOptions sources={sources} on />}
            </select>
          </span>
          <div class="seg" role="group" aria-label="Period">
            {RANGES.map(([range, words]) => (
              <button
                key={range}
                type="button"
                aria-pressed={!windowed && choice.range === range}
                onClick={() => {
                  choose({ range, from: null, to: null });
                }}
              >
                {words}
              </button>
            ))}
          </div>
          <div class="seg" role="group" aria-label="View">
            {VIEWS.map(([view, words]) => (
              <button
                key={view}
                type="button"
                aria-pressed={choice.view === view}
                onClick={() => {
                  if (choice.view !== view) choose({ view });
                }}
              >
                {words}
              </button>
            ))}
          </div>
        </div>
      </header>
      <div class="lg-tools">
        <SearchField
          value={choice.q}
          field={search}
          keys={keys}
          onChange={(q) => {
            choose({ q });
          }}
        />
        <div class="lg-chips" role="group" aria-label="Level">
          {LEVEL_CHIPS.map(([level, words]) => (
            <button
              key={level}
              type="button"
              class={`lg-chip lv-${level}`}
              aria-pressed={choice.levels.includes(level)}
              onClick={() => {
                toggleLevel(level);
              }}
            >
              {words}
            </button>
          ))}
        </div>
        <label class="lg-check">
          <input
            type="checkbox"
            checked={choice.only}
            disabled={choice.stream === ""}
            onChange={(event) => {
              choose({ only: event.currentTarget.checked });
            }}
          />
          Only what is new or part of an issue
        </label>
        <label class="lg-check live">
          <input
            type="checkbox"
            checked={live}
            disabled={!canFollow || choice.stream === ""}
            aria-describedby={
              fromHomeAssistant || windowed ? liveNote : undefined
            }
            onChange={(event) => {
              choose({ live: event.currentTarget.checked });
            }}
          />
          Follow live
        </label>
        {fromHomeAssistant && (
          <p id={liveNote} class="lg-note">
            Home Assistant's logs show their latest 500 entries, and a line
            without a time of its own takes the time of the line before it, so
            they cannot be followed live. Choose the period again to see newer
            entries.
          </p>
        )}
        {windowed && !fromHomeAssistant && (
          <p id={liveNote} class="lg-note">
            Follow live reads on from now, so it waits until the whole period is
            shown again.
          </p>
        )}
      </div>
      {choice.stream !== "" && (
        <section class="lg-well" aria-label="Log lines">
          {hours !== null && hours.length > 0 && (
            <Volume
              hours={hours}
              chosen={chosenHour}
              now={now}
              onChoose={chooseHour}
            />
          )}
          {(windowed || choice.pattern !== null) && (
            <div class="lg-scope">
              <span>
                {choice.from !== null &&
                  choice.to !== null &&
                  (chosenHour !== null
                    ? `Only ${hourOf(chosenHour)} to ${hourOf(chosenHour + HOUR)}. `
                    : `Only ${timeOf(choice.from)} to ${timeOf(choice.to)}. `)}
                {choice.pattern !== null && (
                  <>
                    Only the pattern{" "}
                    <span class="lg-mono">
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
          {live && (
            <p class="lg-status" role="status">
              {hidden
                ? "Paused while this page is hidden."
                : "Following live: new lines are read every 3 s and shown at the top."}
            </p>
          )}
          {logs.state.kind === "loading" && (
            <p role="status" class="lg-foot">
              Reading the lines.
            </p>
          )}
          {logs.state.kind === "failed" && (
            <div class="lg-failed">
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
                <div class="lg-failed">
                  <ErrorAlert message={logs.tailError} />
                </div>
              )}
              {logs.skipped && (
                <p class="lg-status">
                  Lines came faster than Panoptes reads them; some were skipped.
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
                    patterns={byPattern}
                    named={logs.named}
                    period={rangeWords(choice)}
                    now={now}
                    onPattern={showPattern}
                  />
                )
              )}
              {choice.view === "lines" && (
                <p class="lg-foot">
                  {`${shownWords()} Read from ${source?.name ?? "the host"} just now and redacted; Panoptes stores none of it.`}
                </p>
              )}
              {logs.rulesCut && (
                <p class="lg-foot">
                  Your pattern rules took too long on these lines, so some were
                  judged without them.
                </p>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
