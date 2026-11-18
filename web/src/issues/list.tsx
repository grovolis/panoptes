import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView } from "../dashboard/dashboard";
import { ago, plural, sourceLabel, times } from "../format";
import { Link, navigate, useQuery } from "../router";
import { issueState } from "../states";
import { StreamOptions, useSources } from "../streams";
import {
  Button,
  ErrorAlert,
  Fact,
  messageOf,
  PageHead,
  Panel,
  State,
  useAction,
} from "../ui";
import { type IssueRow, LEVELS, severityWord } from "./issue";

type Status = "open" | "resolved" | "all";

type Filters = {
  status: Status;
  source: string;
  stream: string;
  q: string;
  level: string;
  kind: string;
  severity: string;
};

type Page = { issues: IssueRow[]; next: number | null };

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; page: Page };

const STATUSES: [Status, string][] = [
  ["open", "Open"],
  ["resolved", "Resolved"],
  ["all", "All"],
];

const MIN_LEVELS: [string, string][] = [
  ["", "Any level"],
  ["30", "Warning or worse"],
  ["40", "Error or worse"],
];

const KINDS: [string, string][] = [
  ["", "Every kind"],
  ["log", "Log patterns"],
  ["observation", "Observations"],
];

const SEVERITIES: [string, string][] = [
  ["", "Any"],
  ["alert", "Alert"],
  ["digest", "Digest"],
  ["ignore", "Ignore"],
];

const PAGE_SIZE = 50;
// How long the search waits for the owner to stop typing before it reads again.
const TYPING_MS = 300;
// The hub refuses a longer search.
const MAX_SEARCH = 100;

const NOUNS: Record<Status, string> = {
  open: "open issues",
  resolved: "resolved issues",
  all: "issues",
};

function oneOf(value: string | null, allowed: [string, string][]): string {
  return allowed.some(([v]) => v === value) ? (value ?? "") : "";
}

// Anything in the address the hub would refuse is read as no filter at all.
function filtersOf(query: URLSearchParams): Filters {
  const status = query.get("status");
  const source = query.get("source") ?? "";
  const stream = query.get("stream") ?? "";
  const q = query.get("q") ?? "";
  return {
    status: status === "resolved" || status === "all" ? status : "open",
    source: /^[1-9]\d{0,15}$/.test(source) ? source : "",
    stream: /^[1-9]\d{0,15}$/.test(stream) ? stream : "",
    q: q.length <= MAX_SEARCH ? q : "",
    level: oneOf(query.get("level"), MIN_LEVELS),
    kind: oneOf(query.get("kind"), KINDS),
    severity: oneOf(query.get("severity"), SEVERITIES),
  };
}

function address(filters: Filters): string {
  const query = new URLSearchParams();
  if (filters.status !== "open") query.set("status", filters.status);
  if (filters.source !== "") query.set("source", filters.source);
  if (filters.stream !== "") query.set("stream", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.level !== "") query.set("level", filters.level);
  if (filters.kind !== "") query.set("kind", filters.kind);
  if (filters.severity !== "") query.set("severity", filters.severity);
  const search = query.toString();
  return search === "" ? "/issues" : `/issues?${search}`;
}

function request(filters: Filters, before: number | null): string {
  const query = new URLSearchParams({ status: filters.status });
  if (filters.source !== "") query.set("source_id", filters.source);
  if (filters.stream !== "") query.set("stream_id", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.level !== "") query.set("min_level", filters.level);
  if (filters.kind !== "") query.set("kind", filters.kind);
  if (filters.severity !== "") query.set("severity", filters.severity);
  query.set("limit", String(PAGE_SIZE));
  if (before !== null) query.set("before_id", String(before));
  return `/api/issues?${query.toString()}`;
}

function narrowed(filters: Filters): boolean {
  return (
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.q !== "" ||
    filters.level !== "" ||
    filters.kind !== "" ||
    filters.severity !== ""
  );
}

function Select(props: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  const id = useId();
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      <select
        id={id}
        class="input"
        value={props.value}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        {props.options.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
    </div>
  );
}

function StreamSelect(props: {
  value: string;
  sources: SourceView[] | null;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const known = (props.sources ?? []).some((source) =>
    source.streams.some((stream) => String(stream.id) === props.value),
  );
  return (
    <div class="field">
      <label for={id}>Stream</label>
      <select
        id={id}
        class="input"
        value={props.value}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        <option value="">Every stream</option>
        {/* A stream in the address that the list does not have yet is still chosen. */}
        {props.value !== "" && !known && (
          <option value={props.value}>Stream {props.value}</option>
        )}
        {props.sources !== null && <StreamOptions sources={props.sources} />}
      </select>
    </div>
  );
}

function SearchField(props: {
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const [text, setText] = useState(props.value);
  // The latest handler, so that a filter chosen while the owner types is not undone.
  const onChange = useRef(props.onChange);
  onChange.current = props.onChange;
  // The address changes it too, when the filters are cleared; what was typed since is kept.
  useEffect(() => {
    if (props.value !== text.trim()) setText(props.value);
  }, [props.value]);
  useEffect(() => {
    if (text.trim() === props.value) return;
    const timer = window.setTimeout(() => {
      onChange.current(text.trim());
    }, TYPING_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [text]);
  return (
    <div class="field">
      <label for={id}>Search</label>
      <input
        id={id}
        class="input"
        type="search"
        maxLength={MAX_SEARCH}
        spellcheck={false}
        autocapitalize="off"
        value={text}
        onInput={(event) => {
          setText(event.currentTarget.value);
        }}
      />
    </div>
  );
}

function Empty(props: { filters: Filters }) {
  const { filters } = props;
  const noun = NOUNS[filters.status];
  if (!narrowed(filters)) {
    return <p class="body muted">No {noun}.</p>;
  }
  return (
    <p class="body muted">
      No {noun} match these filters.{" "}
      <Link
        href={address({
          ...filters,
          source: "",
          stream: "",
          q: "",
          level: "",
          kind: "",
          severity: "",
        })}
      >
        Clear the filters
      </Link>
    </p>
  );
}

function Rows(props: { issues: IssueRow[]; kinds: Map<number, string> }) {
  const now = Date.now();
  return (
    <table class="problems">
      <thead>
        <tr>
          <th scope="col">Status</th>
          <th scope="col">Issue</th>
          <th scope="col">Where</th>
          <th scope="col" class="num">
            Last seen
          </th>
        </tr>
      </thead>
      <tbody>
        {props.issues.map((issue) => {
          const [mark, word] = issueState(issue);
          const source = sourceLabel(
            props.kinds.get(issue.source.id),
            issue.source.name,
          );
          const level = issue.level === null ? undefined : LEVELS[issue.level];
          const seen = `seen ${times(issue.count)}`;
          const sub =
            issue.kind === "observation"
              ? `Observation · ${seen}`
              : level === undefined
                ? `Seen ${times(issue.count)}`
                : `${level} · ${seen}`;
          return (
            <tr key={issue.id}>
              <td class="sev">
                <span class="badges">
                  <State mark={mark}>{word}</State>
                  {issue.hard_rule && <Fact>Serious</Fact>}
                  {issue.muted && <Fact>Muted</Fact>}
                  {/* An open digest issue's state already says so. */}
                  {issue.severity !== null &&
                    severityWord(issue.severity) !== word && (
                      <Fact>{severityWord(issue.severity)}</Fact>
                    )}
                </span>
              </td>
              <td class="title">
                <Link href={`/issues/${String(issue.id)}`}>{issue.title}</Link>
                <span class="sub">{sub}</span>
              </td>
              <td class="where">
                {issue.stream !== null && (
                  <>
                    <span class="where-part">{issue.stream.name} ·</span>{" "}
                  </>
                )}
                <span class="where-part">{source}</span>
              </td>
              <td class="num since">{ago(issue.last_seen_ms, now)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function IssueList() {
  const query = useQuery();
  const filters = filtersOf(query);
  const key = address(filters);
  const sources = useSources();
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  const more = useAction();
  const reading = useRef<AbortController | null>(null);
  const paging = useRef<AbortController | null>(null);
  const first = useRef(true);

  async function load() {
    reading.current?.abort();
    // A next page asked for under other filters must not land under these.
    paging.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    setShown({ kind: "loading" });
    try {
      const page = await api<Page>(
        "GET",
        request(filters, null),
        undefined,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setShown({ kind: "shown", page });
      if (!first.current) {
        setResult(`${plural(page.issues.length, "issue")} shown.`);
      }
      first.current = false;
    } catch (caught) {
      if (!controller.signal.aborted) {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  useEffect(() => {
    setResult(null);
    void load();
  }, [key]);

  useEffect(
    () => () => {
      reading.current?.abort();
      paging.current?.abort();
    },
    [],
  );

  function choose(change: Partial<Filters>) {
    navigate(address({ ...filters, ...change }), { replace: true });
  }

  function loadMore(page: Page) {
    if (page.next === null) return;
    const before = page.next;
    setResult(null);
    const controller = new AbortController();
    paging.current = controller;
    void more.run(async () => {
      let next: Page;
      try {
        next = await api<Page>(
          "GET",
          request(filters, before),
          undefined,
          controller.signal,
        );
      } catch (caught) {
        if (controller.signal.aborted) return;
        throw caught;
      }
      if (controller.signal.aborted) return;
      setShown({
        kind: "shown",
        page: { issues: [...page.issues, ...next.issues], next: next.next },
      });
      setResult(
        `${plural(next.issues.length, "more issue", "more issues")} shown.`,
      );
    });
  }

  const kinds = new Map((sources ?? []).map((s) => [s.id, s.kind]));
  const sourceOptions: [string, string][] = [
    ["", "Every source"],
    ...(sources ?? []).map((s): [string, string] => [
      String(s.id),
      sourceLabel(s.kind, s.name),
    ]),
  ];
  // A source in the address that the list does not have yet is still chosen.
  if (
    filters.source !== "" &&
    !sourceOptions.some(([v]) => v === filters.source)
  ) {
    sourceOptions.push([filters.source, `Source ${filters.source}`]);
  }

  return (
    <>
      <PageHead title="Issues" />
      <form
        class="filters"
        role="search"
        aria-label="Filter the issues"
        onSubmit={(event) => {
          event.preventDefault();
        }}
      >
        <Select
          label="Status"
          value={filters.status}
          options={STATUSES}
          onChange={(status) => {
            choose({ status: status as Status });
          }}
        />
        <Select
          label="Source"
          value={filters.source}
          options={sourceOptions}
          onChange={(source) => {
            choose({ source });
          }}
        />
        <StreamSelect
          value={filters.stream}
          sources={sources}
          onChange={(stream) => {
            choose({ stream });
          }}
        />
        <SearchField
          value={filters.q}
          onChange={(q) => {
            choose({ q });
          }}
        />
        <Select
          label="Level"
          value={filters.level}
          options={MIN_LEVELS}
          onChange={(level) => {
            choose({ level });
          }}
        />
        <Select
          label="Severity"
          value={filters.severity}
          options={SEVERITIES}
          onChange={(severity) => {
            choose({ severity });
          }}
        />
        <Select
          label="Kind"
          value={filters.kind}
          options={KINDS}
          onChange={(kind) => {
            choose({ kind });
          }}
        />
      </form>
      {/* One region, always present, so that each result is announced. */}
      <p role="status" aria-live="polite" class="result">
        {result}
      </p>
      {shown.kind === "loading" && <p class="muted">Reading the issues</p>}
      {shown.kind === "failed" && (
        <>
          <ErrorAlert message={shown.message} />
          <div class="actions">
            <Button
              onClick={() => {
                void load();
              }}
            >
              Try again
            </Button>
          </div>
        </>
      )}
      {shown.kind === "shown" && (
        <Panel
          title={
            NOUNS[filters.status].charAt(0).toUpperCase() +
            NOUNS[filters.status].slice(1)
          }
          aside={
            shown.page.issues.length === 0
              ? undefined
              : `${plural(shown.page.issues.length, "issue")} shown`
          }
        >
          {shown.page.issues.length === 0 ? (
            <Empty filters={filters} />
          ) : (
            <Rows issues={shown.page.issues} kinds={kinds} />
          )}
          {shown.page.next !== null && (
            <div class="panel-actions">
              <ErrorAlert message={more.error} />
              <Button
                disabled={more.busy}
                onClick={() => {
                  loadMore(shown.page);
                }}
              >
                Load more
              </Button>
            </div>
          )}
        </Panel>
      )}
    </>
  );
}
