import { navigate } from "../router";
import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { issueName, issueType } from "../dashboard/timeline-model";
import { count, plural } from "../format";
import { hoursByDay, type IssueHours, midnight } from "./hours";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import {
  asTimeline,
  nextSort,
  type Sort,
  type SortKey,
  stateName,
  whenWords,
} from "./words";

export type Grouping = "none" | "todo" | "host";

// A group of the table as the hub counts it over every page: by what to do,
// a group's name ("needs", or "resolved"), or a host's.
export type TableGroup = { key: string; count: number };

const COLUMNS: [SortKey, string, boolean][] = [
  ["issue", "Issue", false],
  ["host", "Host", false],
  ["svc", "Service", false],
  ["state", "State", false],
  ["began", "Began", false],
  ["last", "Last seen", false],
  ["seen", "Seen", true],
];

// Every column, the tick box's and the week's included.
const SPAN = COLUMNS.length + 2;
// The panel a row's name opens; there is one on the page at a time.
export const DRAWER_ID = "it-drawer";
const WEEK = 7;
// The tallest a day's bar is drawn, in pixels, and the hours that reach it.
const TALLEST = 18;
const FULL_HOURS = 3;

function keyOf(issue: IssueRow, grouping: Grouping): string | null {
  if (grouping === "todo") return stateName(issue);
  if (grouping === "host") return issue.source.name;
  return null;
}

// A group's heading as a row's `keyOf` names it.
function headingOf(group: TableGroup, grouping: Grouping): string {
  if (grouping === "host") return group.key;
  return group.key === "resolved"
    ? stateName({ status: "resolved" })
    : stateName({ status: "open", bucket: group.key });
}

// Seven bars, a day each: how many hours of the day the issue was seen in.
// One that has gone on since before the week is drawn at its full height on
// every day it was seen, as the steady thing it is.
function Week(props: {
  issue: IssueRow;
  week: IssueHours | null;
  now: number;
}) {
  const { issue, week, now } = props;
  if (week === null) return null;
  const days = hoursByDay(
    week.seen.get(issue.id) ?? [],
    week.first_hour_ms,
    now,
    WEEK,
  );
  const steady =
    issue.flapping ||
    (issue.status !== "resolved" &&
      (issue.bucket === "live" || issue.bucket === "needs") &&
      issue.first_seen_ms < midnight(now, WEEK - 1));
  const tone =
    issue.bucket === "needs" ? "need" : `t-${issueType(asTimeline(issue))}`;
  const on = days.filter((h) => h > 0).length;
  return (
    <span
      class="it-week"
      role="img"
      aria-label={
        on === 0
          ? "Not seen in the last 7 days"
          : `Seen on ${plural(on, "day")} of the last 7`
      }
    >
      {days.map((hours, i) => (
        <i
          key={i}
          class={hours > 0 ? `on ${tone}` : undefined}
          style={{
            height: `${String(
              hours > 0
                ? Math.max(
                    4,
                    Math.round(
                      Math.min(1, steady ? 1 : hours / FULL_HOURS) * TALLEST,
                    ),
                  )
                : 2,
            )}px`,
          }}
        />
      ))}
    </span>
  );
}

function PickAll(props: {
  rows: IssueRow[];
  picked: ReadonlySet<number>;
  onPick: (ids: number[], on: boolean) => void;
}) {
  const box = useRef<HTMLInputElement>(null);
  const ticked = props.rows.filter((r) => props.picked.has(r.id)).length;
  const all = props.rows.length > 0 && ticked === props.rows.length;
  useEffect(() => {
    if (box.current !== null) box.current.indeterminate = ticked > 0 && !all;
  }, [ticked, all]);
  return (
    <input
      ref={box}
      type="checkbox"
      aria-label="Select every row"
      checked={all}
      onChange={() => {
        props.onPick(
          props.rows.map((r) => r.id),
          !all,
        );
      }}
    />
  );
}

// The issues one to a row, for working through many: a page of them, sorted
// by any column and grouped by what to do or by host by the hub over every
// page, ticked for one action over several.
export function IssueTable(props: {
  rows: IssueRow[];
  // Each group's count over every page.
  groups: TableGroup[];
  // The first page is still being read.
  reading: boolean;
  // The hours each row was seen in over the last seven days, once read.
  week: IssueHours | null;
  now: number;
  sort: Sort;
  onSort: (sort: Sort) => void;
  grouping: Grouping;
  picked: ReadonlySet<number>;
  onPick: (ids: number[], on: boolean) => void;
  chosen: number | null;
  onChoose: (id: number | null) => void;
  // The bar over the table while rows are ticked.
  bulk: ComponentChildren;
  foot: ComponentChildren;
  empty: string;
}) {
  const { now, grouping, rows } = props;
  const counts = new Map(
    props.groups.map((g) => [headingOf(g, grouping), g.count]),
  );
  let head: string | null = null;
  const body: ComponentChildren[] = [];
  for (const issue of rows) {
    const key = keyOf(issue, grouping);
    if (key !== null && key !== head) {
      head = key;
      const n =
        counts.get(key) ??
        rows.filter((r) => keyOf(r, grouping) === key).length;
      body.push(
        <tr key={`group-${key}`} class="it-grp">
          <th colSpan={SPAN} scope="colgroup">
            {key} <span>{count(n)}</span>
          </th>
        </tr>,
      );
    }
    const need = issue.bucket === "needs";
    const on = props.chosen === issue.id;
    const type = issueType(asTimeline(issue));
    const name = issueName(issue);
    const told = issue.story != null && issue.story.shown > 1;
    body.push(
      <tr
        key={issue.id}
        class={["it-row", need ? "need" : "", on ? "on" : ""].join(" ").trim()}
        aria-current={on ? "true" : undefined}
        onClick={(event) => {
          if ((event.target as Element).closest("input, a, button") !== null) {
            return;
          }
          props.onChoose(on ? null : issue.id);
        }}
      >
        <td>
          <input
            type="checkbox"
            aria-label={`Select ${name}`}
            checked={props.picked.has(issue.id)}
            onChange={() => {
              props.onPick([issue.id], !props.picked.has(issue.id));
            }}
          />
        </td>
        <td class="it-issue">
          <button
            type="button"
            class="it-open"
            data-row={String(issue.id)}
            // The type and the name as they read, which their markup would
            // otherwise run together.
            aria-label={`${kindText(issue)} ${name}${told ? `, one of a story of ${String(issue.story?.shown ?? 0)}` : ""}`}
            aria-expanded={on}
            aria-controls={on ? DRAWER_ID : undefined}
            onClick={() => {
              props.onChoose(on ? null : issue.id);
            }}
          >
            {/* Inside the button, so that a long name wraps beside its type
                as the rest of the row's text does. */}
            <span class={`il-type t-${type}`}>{kindText(issue)}</span>
            {name}
            {/* In the name's button, so that it follows the name's last line
                as the reference sets it; a press on it opens the story, which
                the panel's link also leads to. */}
            {told && (
              <span
                class="il-n"
                onClick={(event) => {
                  event.stopPropagation();
                  navigate(`/issues?story=${String(issue.story?.id ?? "")}`);
                }}
              >
                {`Story of ${String(issue.story?.shown ?? 0)}`}
              </span>
            )}
          </button>
        </td>
        <td>{issue.source.name}</td>
        <td>{issue.stream?.name ?? "The whole host"}</td>
        <td>
          <span class={need ? "it-state need" : "it-state"}>
            {stateName(issue)}
          </span>
        </td>
        <td>{whenWords(issue.first_seen_ms, now)}</td>
        <td>{whenWords(issue.last_seen_ms, now)}</td>
        <td class="it-num">{count(issue.count)}</td>
        <td>
          <Week issue={issue} week={props.week} now={now} />
        </td>
      </tr>,
    );
  }
  return (
    <>
      {props.bulk}
      <div class="it-wrap">
        <table class="it-table">
          <thead>
            <tr>
              <th>
                <PickAll
                  rows={props.rows}
                  picked={props.picked}
                  onPick={props.onPick}
                />
              </th>
              {COLUMNS.map(([key, name, num]) => {
                const on = props.sort.key === key;
                return (
                  <th
                    key={key}
                    class={num ? "it-num" : undefined}
                    aria-sort={
                      on
                        ? props.sort.dir === 1
                          ? "ascending"
                          : "descending"
                        : undefined
                    }
                  >
                    <button
                      type="button"
                      onClick={() => {
                        props.onSort(nextSort(props.sort, key));
                      }}
                    >
                      {name}
                      <span class="it-dir" aria-hidden="true">
                        {on ? (props.sort.dir === 1 ? "↑" : "↓") : ""}
                      </span>
                    </button>
                  </th>
                );
              })}
              <th>Last 7 days</th>
            </tr>
          </thead>
          <tbody>
            {body}
            {rows.length === 0 && (
              <tr>
                <td colSpan={SPAN} class="it-empty">
                  {props.reading ? "Reading the issues." : props.empty}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {props.foot}
    </>
  );
}
