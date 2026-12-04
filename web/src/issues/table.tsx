import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { issueName, issueType } from "../dashboard/timeline-model";
import { count } from "../format";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import {
  asTimeline,
  groupOrder,
  nextSort,
  type Sort,
  type SortKey,
  sortRows,
  stateName,
  whenWords,
} from "./words";

export type Grouping = "none" | "todo" | "host";

const COLUMNS: [SortKey, string, boolean][] = [
  ["issue", "Issue", false],
  ["host", "Host", false],
  ["svc", "Service", false],
  ["state", "State", false],
  ["began", "Began", false],
  ["last", "Last seen", false],
  ["seen", "Seen", true],
];

// Every column, the tick box's included.
const SPAN = COLUMNS.length + 1;

function keyOf(issue: IssueRow, grouping: Grouping): string | null {
  if (grouping === "todo") return stateName(issue);
  if (grouping === "host") return issue.source.name;
  return null;
}

function grouped(rows: IssueRow[], grouping: Grouping): IssueRow[] {
  if (grouping === "none") return rows;
  // Stable, so that within a group the chosen sort holds.
  return [...rows].sort((a, b) =>
    grouping === "todo"
      ? groupOrder(a.bucket) - groupOrder(b.bucket)
      : a.source.name.localeCompare(b.source.name),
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

// The issues one to a row, for working through many: sorted by any column,
// grouped by what to do or by host, ticked for one action over several.
export function IssueTable(props: {
  rows: IssueRow[];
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
  const { now, grouping } = props;
  const rows = grouped(sortRows(props.rows, props.sort), grouping);
  let head: string | null = null;
  const body: ComponentChildren[] = [];
  for (const issue of rows) {
    const key = keyOf(issue, grouping);
    if (key !== null && key !== head) {
      head = key;
      const n = rows.filter((r) => keyOf(r, grouping) === key).length;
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
    body.push(
      <tr
        key={issue.id}
        tabIndex={0}
        data-row={String(issue.id)}
        class={
          [need ? "need" : "", on ? "on" : ""].join(" ").trim() || undefined
        }
        aria-current={on ? "true" : undefined}
        onClick={(event) => {
          if ((event.target as Element).closest("input, a, button") !== null) {
            return;
          }
          props.onChoose(on ? null : issue.id);
        }}
        onKeyDown={(event) => {
          if (event.key !== "Enter" || event.target !== event.currentTarget) {
            return;
          }
          event.preventDefault();
          props.onChoose(issue.id);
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
          <span class={`il-type t-${type}`}>{kindText(issue)}</span>
          {name}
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
            </tr>
          </thead>
          <tbody>
            {body}
            {rows.length === 0 && (
              <tr>
                <td colSpan={SPAN} class="it-empty">
                  {props.empty}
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
