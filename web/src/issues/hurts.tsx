import { useEffect, useId, useState } from "preact/hooks";

import { api } from "../api";
import type { Ref } from "../dashboard/dashboard";
import { type IssueType, TYPE_NAMES } from "../dashboard/timeline-model";
import { count, plural } from "../format";
import { Link } from "../router";
import { maintenanceHref } from "../maintenance";
import { hoursSince, hubHoursIn, midnight } from "./hours";

const H = 3_600_000;
const DAYS = 30;
const WEEK = 7;
const READ_TIMEOUT_MS = 15_000;
// A label under the header's cells every week, counted back from today.
const LABEL_EVERY = 7;

type TroubleIssue = {
  id: number;
  title: string;
  // Written by a model: shown only as text.
  topic: string | null;
  kind: string;
  level: number | null;
  status: string;
  bucket: string | null;
  flapping: boolean;
  source: Ref;
  stream: Ref | null;
  seen: number[];
};

type TroubleWindow = {
  id: number;
  words: string;
  source: Ref;
  stream: Ref | null;
  issues: number;
  seen: number[];
};

type TroubleBody = {
  first_hour_ms: number;
  hours: number;
  issues: TroubleIssue[];
  more: number;
  maintenance: TroubleWindow[];
  services: number;
};

type Item = {
  id: number;
  name: string;
  type: IssueType;
  hours: number;
  // Seen in every hour of its day that has passed.
  allDay: boolean;
};

type Cell = {
  hours: number;
  items: Item[];
  windows: { id: number; words: string }[];
  need: boolean;
  type: IssueType;
};

type Row = {
  key: string;
  service: string;
  host: string;
  // Oldest first, today last.
  days: Cell[];
  // Days with trouble of the service's own, of the 30 and of the last 7.
  n: number;
  week: number;
  rising: boolean;
  need: boolean;
  trend: string;
  score: number;
};

const RANK: Record<IssueType, number> = {
  info: 1,
  obs: 2,
  warning: 3,
  error: 4,
};

function typeOf(issue: { kind: string; level: number | null }): IssueType {
  if (issue.kind === "observation") return "obs";
  const level = issue.level ?? 0;
  if (level >= 40) return "error";
  if (level >= 30) return "warning";
  return "info";
}

// The type chips' own words for an issue, which the view filters by.
function chipOf(issue: { kind: string; level: number | null }): string {
  if (issue.kind === "observation") return "observation";
  const found: Record<number, string> = {
    50: "critical",
    40: "error",
    30: "warning",
    20: "info",
    10: "debug",
  };
  return (issue.level === null ? undefined : found[issue.level]) ?? "other";
}

function nameOf(issue: TroubleIssue): string {
  return issue.topic !== null && issue.topic !== "" ? issue.topic : issue.title;
}

// What needs the owner leads whatever else had more hours.
const NEED_FIRST = 1_000_000;

// A day something went on through, which is steady noise rather than a new
// trouble, however much else happened beside it.
function allDay(cell: Cell): boolean {
  return cell.items.some((i) => i.allDay);
}

function emptyCell(): Cell {
  return { hours: 0, items: [], windows: [], need: false, type: "info" };
}

// Each of the 30 days by its index, oldest first, as clock hours from the
// first the hub sent.
function dayOf(
  offset: number,
  body: TroubleBody,
  starts: number[],
): number | null {
  const at = body.first_hour_ms + offset * H;
  for (let d = starts.length - 1; d >= 0; d -= 1) {
    if (at >= (starts[d] ?? 0)) return d;
  }
  return null;
}

// How many hours of a day had passed: all of an earlier one, today's so far.
function hoursOfDay(d: number, starts: number[], now: number): number {
  const end = starts[d + 1] ?? now - (now % H) + H;
  return hubHoursIn(starts[d] ?? end, end);
}

function trendOf(row: Omit<Row, "trend" | "score" | "rising">, cells: Cell[]) {
  const sum = (from: number, to: number) =>
    cells.slice(from, to).reduce((n, c) => n + c.hours, 0);
  // Counted back from today, as the sentence reads.
  const back = [...cells].reverse();
  const hit = back.filter((c) => c.hours > 0);
  const last = back.slice(0, WEEK).reduce((n, c) => n + c.hours, 0);
  const prev = back.slice(WEEK, 2 * WEEK).reduce((n, c) => n + c.hours, 0);
  let oldest = -1;
  back.forEach((c, d) => {
    if (c.hours > 0) oldest = d;
  });
  const steady = hit.length >= WEEK && hit.every(allDay);
  const week = back
    .slice(0, WEEK)
    .filter((c) => c.hours > 0)
    .map((c) => c.hours)
    .reverse();
  const rising =
    week.length >= 3 && week.every((v, i) => i === 0 || v > (week[i - 1] ?? 0));
  const n = hit.length;
  let trend: string;
  if (row.need) trend = "Needs you";
  else if (n === 0) trend = "Explained each time";
  else if (steady)
    trend =
      n === DAYS ? "Every day this month" : `Every day for ${String(n)} days`;
  else if (oldest < WEEK) trend = "New this week";
  else if (last > prev * 1.5 && last > 0) trend = "More than last week";
  else if (last === 0) trend = "Quiet this week";
  else trend = "About the same";
  const score =
    (row.need ? NEED_FIRST : 0) +
    (steady ? n * 0.5 : last * 3 + sum(0, DAYS - WEEK));
  return { trend, rising, score };
}

function rowsOf(
  body: TroubleBody,
  issues: TroubleIssue[],
  windows: TroubleWindow[],
  now: number,
): Row[] {
  const starts = Array.from({ length: DAYS }, (_, d) =>
    midnight(now, DAYS - 1 - d),
  );
  const found = new Map<
    string,
    { service: string; host: string; days: Cell[]; hours: Set<number>[] }
  >();
  const rowOf = (source: Ref, stream: Ref | null) => {
    const key =
      stream === null ? `host:${String(source.id)}` : String(stream.id);
    let row = found.get(key);
    if (row === undefined) {
      row = {
        service: stream?.name ?? "The whole host",
        host: source.name,
        days: Array.from({ length: DAYS }, emptyCell),
        hours: Array.from({ length: DAYS }, () => new Set<number>()),
      };
      found.set(key, row);
    }
    return [key, row] as const;
  };
  for (const issue of issues) {
    const [, row] = rowOf(issue.source, issue.stream);
    const byDay = new Map<number, number>();
    for (const offset of issue.seen) {
      const d = dayOf(offset, body, starts);
      if (d === null) continue;
      byDay.set(d, (byDay.get(d) ?? 0) + 1);
      row.hours[d]?.add(offset);
    }
    const type = typeOf(issue);
    for (const [d, hours] of byDay) {
      const cell = row.days[d] as Cell;
      cell.items.push({
        id: issue.id,
        name: nameOf(issue),
        type,
        hours,
        allDay: hours >= hoursOfDay(d, starts, now),
      });
      if (cell.items.length === 1 || RANK[type] > RANK[cell.type]) {
        cell.type = type;
      }
      if (issue.bucket === "needs") cell.need = true;
    }
  }
  for (const w of windows) {
    const [, row] = rowOf(w.source, w.stream);
    const days = new Set<number>();
    for (const offset of w.seen) {
      const d = dayOf(offset, body, starts);
      if (d !== null) days.add(d);
    }
    for (const d of days)
      (row.days[d] as Cell).windows.push({ id: w.id, words: w.words });
  }
  return [...found.entries()].map(([key, row]) => {
    row.days.forEach((cell, d) => {
      cell.hours = row.hours[d]?.size ?? 0;
    });
    const need = row.days[DAYS - 1]?.need ?? false;
    const n = row.days.filter((c) => c.hours > 0).length;
    const week = row.days.slice(-WEEK).filter((c) => c.hours > 0).length;
    const base = {
      key,
      service: row.service,
      host: row.host,
      days: row.days,
      n,
      week,
      need,
    };
    return { ...base, ...trendOf(base, row.days) };
  });
}

// The shade of a day: steady noise is drawn light whatever its hours, so that
// a new trouble stands out against it.
function level(cell: Cell): number {
  if (cell.hours === 0) return 0;
  if (allDay(cell)) return 2;
  if (cell.hours >= 8) return 4;
  if (cell.hours >= 3) return 3;
  return 2;
}

const DAY_WORDS = new Intl.DateTimeFormat("en-GB", {
  weekday: "long",
  day: "numeric",
  month: "long",
});
const SHORT_DATE = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
});

// Today is not over, so seen in every hour of it so far is since midnight,
// which just after midnight is minutes, not the day.
function lasted(item: Item, today: boolean): string {
  if (item.allDay)
    return today ? "On and off since midnight" : "On and off all day";
  return `About ${plural(item.hours, "hour")}`;
}

function cellWords(row: Row, cell: Cell, day: number, today: boolean): string {
  const what =
    cell.hours === 0
      ? "maintenance only"
      : allDay(cell)
        ? `on and off ${today ? "since midnight" : "all day"}, ${TYPE_NAMES[cell.type].toLowerCase()} at worst`
        : `${plural(cell.hours, "hour")} of trouble, ${TYPE_NAMES[cell.type].toLowerCase()} at worst`;
  const need = cell.need ? ", needs you" : "";
  return `${row.service} on ${row.host}, ${DAY_WORDS.format(day)}: ${what}${need}`;
}

function useTrouble(
  now: number,
  refresh: unknown,
): {
  body: TroubleBody | null;
  failed: boolean;
} {
  const hours = hoursSince(now, DAYS);
  const [body, setBody] = useState<TroubleBody | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    api<TroubleBody>(
      "GET",
      `/api/issues/trouble?hours=${String(hours)}`,
      undefined,
      controller.signal,
    )
      .then(
        (found) => {
          if (controller.signal.aborted) return;
          setBody(found);
          setFailed(false);
        },
        () => {
          if (!controller.signal.aborted) setFailed(true);
        },
      )
      .finally(() => {
        window.clearTimeout(timer);
      });
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [hours, refresh]);
  return { body, failed };
}

// Arrow keys move between the days that can be chosen, a row at a time up and
// down, so that a month of cells is one stop in the tab order.
function move(event: KeyboardEvent) {
  const step: Record<string, [number, number]> = {
    ArrowLeft: [0, -1],
    ArrowRight: [0, 1],
    ArrowUp: [-1, 0],
    ArrowDown: [1, 0],
  };
  const by = step[event.key];
  const here = (event.target as Element).closest<HTMLElement>("[data-cell]");
  if (by === undefined || here === null) return;
  const grid = here.closest(".wh-grid");
  if (grid === null) return;
  const cells = [...grid.querySelectorAll<HTMLElement>("button[data-cell]")];
  const [r, d] = (here.dataset.cell ?? "0:0").split(":").map(Number) as [
    number,
    number,
  ];
  const at = (c: HTMLElement) =>
    (c.dataset.cell ?? "0:0").split(":").map(Number) as [number, number];
  let next: HTMLElement | undefined;
  if (by[0] === 0) {
    const same = cells.filter(
      (c) => at(c)[0] === r && Math.sign(at(c)[1] - d) === by[1],
    );
    next = by[1] > 0 ? same[0] : same.at(-1);
  } else {
    const rows = cells.filter((c) => Math.sign(at(c)[0] - r) === by[0]);
    const nearest = by[0] > 0 ? rows[0] : rows.at(-1);
    if (nearest !== undefined) {
      const row = at(nearest)[0];
      next = rows
        .filter((c) => at(c)[0] === row)
        .sort((a, b) => Math.abs(at(a)[1] - d) - Math.abs(at(b)[1] - d))[0];
    }
  }
  if (next === undefined) return;
  event.preventDefault();
  for (const c of cells) c.tabIndex = -1;
  next.tabIndex = 0;
  next.focus();
}

function Day(props: {
  row: Row;
  cell: Cell;
  day: number;
  today: boolean;
  onClose: () => void;
  onService: (name: string) => void;
}) {
  const { row, cell, day } = props;
  const heading = useId();
  return (
    <aside class="it-drawer" aria-labelledby={heading}>
      <button type="button" class="btn it-close" onClick={props.onClose}>
        Close
      </button>
      <div class="il-detail">
        <div>
          <h3 id={heading}>{`${row.service} on ${row.host}`}</h3>
          <p class="il-meta">{DAY_WORDS.format(day)}</p>
        </div>
      </div>
      <ul class="wh-items">
        {cell.items.map((item) => (
          <li key={`i${String(item.id)}`}>
            <span class={`il-type t-${item.type}`}>
              {TYPE_NAMES[item.type]}
            </span>
            <b>{item.name}</b>
            <span>
              {lasted(item, props.today)}{" "}
              <Link href={`/issues/${String(item.id)}`}>Open it</Link>
            </span>
          </li>
        ))}
        {cell.windows.map((w) => (
          <li key={`w${String(w.id)}`}>
            <span class="il-type t-mnt">Maintenance</span>
            <b>{w.words}</b>
            <span>
              Explained, no alert{" "}
              <Link href={maintenanceHref(w.id)}>Show its issues</Link>
            </span>
          </li>
        ))}
      </ul>
      <div class="il-acts">
        <button
          type="button"
          class="btn"
          onClick={() => {
            props.onService(row.service);
          }}
        >
          See this service in the table
        </button>
      </div>
    </aside>
  );
}

// A service a row and a day a cell over the last 30 days, shaded by the hours
// of trouble and coloured by the worst type, with the service to watch named.
export function WhereItHurts(props: {
  q: string;
  type: string;
  order: "most" | "host";
  now: number;
  refresh: unknown;
  onService: (name: string) => void;
}) {
  const { now } = props;
  const { body, failed } = useTrouble(now, props.refresh);
  const [chosen, setChosen] = useState<{ key: string; d: number } | null>(null);
  useEffect(() => {
    if (chosen === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      setChosen(null);
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [chosen]);
  if (body === null) {
    return (
      <section class="il-ledger" aria-label="Where it hurts">
        <p class="il-none">
          {failed
            ? "Where it hurts could not be read."
            : "Reading the last 30 days."}
        </p>
      </section>
    );
  }
  const q = props.q.toLowerCase();
  const matches = (words: string[]) =>
    q === "" || words.join(" ").toLowerCase().includes(q);
  const issues = body.issues.filter(
    (i) =>
      (props.type === "" || chipOf(i) === props.type) &&
      matches([nameOf(i), i.title, i.source.name, i.stream?.name ?? ""]),
  );
  const windows =
    props.type === ""
      ? body.maintenance.filter((w) =>
          matches([w.words, w.source.name, w.stream?.name ?? ""]),
        )
      : [];
  const all = rowsOf(body, issues, windows, now).filter(
    (r) => r.n > 0 || r.days.some((c) => c.windows.length > 0),
  );
  const rows = [...all].sort((a, b) =>
    props.order === "host"
      ? a.host.localeCompare(b.host) || b.score - a.score
      : b.score - a.score,
  );
  const top = [...all].sort((a, b) => b.score - a.score)[0];
  // A host as a whole is no service, so its row leaves the count of the rest.
  const untroubled = Math.max(
    0,
    body.services - rows.filter((r) => !r.key.startsWith("host:")).length,
  );
  const starts = Array.from({ length: DAYS }, (_, d) =>
    midnight(now, DAYS - 1 - d),
  );
  const open =
    chosen === null ? undefined : rows.find((r) => r.key === chosen.key);
  const openCell = open?.days[chosen?.d ?? 0];
  // The first day that can be chosen is the grid's one stop in the tab order.
  const firstStop = rows
    .flatMap((r) => r.days.map((c, d) => ({ r, c, d })))
    .find(({ c }) => c.hours > 0 || c.windows.length > 0);
  let head: string | null = null;
  return (
    <section class="il-ledger wh" aria-label="Where it hurts">
      <div class="wh-lead">
        {top !== undefined && top.n > 0 ? (
          <p>
            <b>{`${top.service} on ${top.host} is the one to watch.`}</b>
            {top.week > 0
              ? ` It had trouble on ${String(top.week)} of the last 7 days${top.rising ? ", and for longer each day" : ""}.`
              : ` It had trouble on ${String(top.n)} of the last 30 days, and none this week.`}
          </p>
        ) : (
          <p>
            <b>No service stands out.</b>
          </p>
        )}
        <div class="wh-key" aria-hidden="true">
          <span>Less</span>
          <i class="l1" />
          <i class="l2" />
          <i class="l3" />
          <i class="l4" />
          <span>more trouble in the day</span>
          <i class="mnt" />
          <span>Maintenance</span>
          <i class="need" />
          <span>Needs you</span>
        </div>
      </div>
      <div class="wh-row wh-head" aria-hidden="true">
        <div class="wh-lab">Service</div>
        <div class="wh-cells">
          {starts.map((start, d) => {
            const back = DAYS - 1 - d;
            return (
              <i
                key={start}
                class={back % LABEL_EVERY === 3 ? "wh-cell wk" : "wh-cell"}
              >
                {back === 0 ? (
                  <span class="wh-today">Today</span>
                ) : back % LABEL_EVERY === 3 && back > 5 ? (
                  <span>{SHORT_DATE.format(start)}</span>
                ) : null}
              </i>
            );
          })}
        </div>
        <div class="wh-tail">Last 30 days</div>
      </div>
      <div class="wh-grid" onKeyDown={move}>
        {rows.map((row, r) => {
          const group =
            props.order === "host" && row.host !== head ? row.host : null;
          if (group !== null) head = group;
          return (
            <div key={row.key}>
              {group !== null && <div class="wh-grp">{group}</div>}
              <div class="wh-row">
                <button
                  type="button"
                  class="wh-lab"
                  title="See this service in the table"
                  onClick={() => {
                    props.onService(row.service);
                  }}
                >
                  {row.service}
                  {props.order !== "host" && <small>{row.host}</small>}
                </button>
                <div class="wh-cells">
                  {row.days.map((cell, d) => {
                    const back = DAYS - 1 - d;
                    const wk = back % LABEL_EVERY === 3 ? " wk" : "";
                    if (cell.hours === 0 && cell.windows.length === 0) {
                      return <i key={d} class={`wh-cell${wk}`} />;
                    }
                    const shade = level(cell);
                    const on = chosen?.key === row.key && chosen.d === d;
                    const stop =
                      chosen === null
                        ? firstStop?.r === row && firstStop.d === d
                        : on;
                    return (
                      <button
                        key={d}
                        type="button"
                        class={`wh-cell${wk}${shade > 0 ? ` l${String(shade)} t-${cell.type}` : " mnt"}${cell.need ? " need" : ""}`}
                        data-cell={`${String(r)}:${String(d)}`}
                        tabIndex={stop ? 0 : -1}
                        aria-pressed={on}
                        aria-label={cellWords(
                          row,
                          cell,
                          starts[d] ?? 0,
                          d === DAYS - 1,
                        )}
                        onClick={() => {
                          setChosen(on ? null : { key: row.key, d });
                        }}
                      />
                    );
                  })}
                </div>
                <div class="wh-tail">
                  <b class={row.need ? "need" : undefined}>{row.trend}</b>
                  <span class="wh-n">
                    {row.n > 0
                      ? `Trouble on ${String(row.n)} of 30 days`
                      : "No trouble of its own"}
                  </span>
                </div>
              </div>
            </div>
          );
        })}
      </div>
      {rows.length === 0 && <p class="il-none">Nothing here matches.</p>}
      {(untroubled > 0 || body.more > 0) && (
        <div class="il-more">
          <span>
            {untroubled > 0 &&
              `${untroubled === 1 ? "1 other service" : `${count(untroubled)} other services`} had no trouble in the last 30 days.`}
            {untroubled > 0 && body.more > 0 && " "}
            {body.more > 0 &&
              `The ${count(body.more)} issues seen longest ago are not drawn.`}
          </span>
        </div>
      )}
      {open !== undefined && openCell !== undefined && chosen !== null && (
        <Day
          row={open}
          cell={openCell}
          day={starts[chosen.d] ?? 0}
          today={chosen.d === DAYS - 1}
          onClose={() => {
            setChosen(null);
          }}
          onService={props.onService}
        />
      )}
    </section>
  );
}
