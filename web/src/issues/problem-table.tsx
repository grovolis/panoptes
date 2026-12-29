import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { rowAhead } from "../ahead";
import { Strip } from "../charts";
import { count } from "../format";
import { CheckIcon, ClockIcon, SortIcon } from "../icons";
import { Chip, State } from "../ui";
import type { Sort, SortKey, TabName } from "./address";
import type { IssueRow } from "./issue";
import { IssueLink } from "./issue-link";
import { COPY_GROUP, rowSuggestion } from "./list-actions";
import { dayOf, type Problem } from "./problems";
import { shownMembers, type Story, storyWhy } from "./stories";
import {
  dayCells,
  dayWords,
  issueName,
  lastWords,
  placeOf,
  rateLines,
  sinceWords,
  stateOf,
} from "./words";

type Column = [string, SortKey | null, string | undefined];

// The columns, with what a press on the head sorts by where the column is
// one of the hub's orders, and the class of a column that gives way where
// the list's own column narrows beside the pane.
const ISSUE: Column = ["Issue", "issue", undefined];
const DAY: Column = ["Last 24 hours", null, "iss-strip"];
const WIDE: Column[] = [
  ISSUE,
  ["State", "state", undefined],
  ["Since", "began", "iss-since"],
  ["Rate", null, "iss-rate"],
  DAY,
];
const ACTIONS: Column = ["Actions", null, "iss-sug"];
// A phone keeps what tells one row from the next: its name and its day.
const NARROW: Column[] = [ISSUE, DAY];

// Tabs whose rows can each be in a state of their own; on the others every
// row's state is the tab's, which the tab already says.
const MIXED: ReadonlySet<TabName> = new Set(["needs", "aside"]);

function PickAll(props: {
  problems: Problem[];
  picked: ReadonlySet<number>;
  onPick: (ids: number[], on: boolean) => void;
}) {
  const box = useRef<HTMLInputElement>(null);
  const ticked = props.problems.filter((p) => props.picked.has(p.lead.id));
  const all =
    props.problems.length > 0 && ticked.length === props.problems.length;
  useEffect(() => {
    if (box.current !== null) {
      box.current.indeterminate = ticked.length > 0 && !all;
    }
  }, [ticked.length, all]);
  return (
    <input
      ref={box}
      type="checkbox"
      aria-label="Select every row"
      checked={all}
      onChange={() => {
        props.onPick(
          props.problems.map((p) => p.lead.id),
          !all,
        );
      }}
    />
  );
}

// The rows in the order drawn. Sorted by what to do, the problems of one
// story that needs the owner sit together under its line, after the first of
// them; under any other sort each row keeps its own place.
type Drawn =
  | { kind: "story"; story: Story | null; title: string; id: number }
  | { kind: "problem"; problem: Problem; child: boolean };

export function drawn(
  problems: Problem[],
  tab: TabName,
  sort: Sort,
  stories: Story[],
): Drawn[] {
  const plain = (problem: Problem): Drawn => ({
    kind: "problem",
    problem,
    child: false,
  });
  if (tab !== "needs" || sort.key !== "state" || sort.dir !== "asc") {
    return problems.map(plain);
  }
  const told = new Set<number>();
  const rows: Drawn[] = [];
  for (const problem of problems) {
    const ref = problem.lead.story ?? null;
    if (ref === null) {
      rows.push(plain(problem));
      continue;
    }
    if (told.has(ref.id)) continue;
    const together = problems.filter((p) => p.lead.story?.id === ref.id);
    if (together.length < 2) {
      rows.push(plain(problem));
      continue;
    }
    told.add(ref.id);
    rows.push({
      kind: "story",
      id: ref.id,
      title: ref.title,
      story: stories.find((story) => story.id === ref.id) ?? null,
    });
    together.forEach((p, at) => {
      rows.push({ kind: "problem", problem: p, child: at > 0 });
    });
  }
  return rows;
}

// What a row's chip offers, where it offers one; a copy is offered only for
// a row of several patterns, by its own button.
function suggestionOf(problem: Problem) {
  const suggested = rowSuggestion(problem.lead);
  return suggested !== null && suggested.run !== "copy" ? suggested : null;
}

// Why a story's issues belong together, by the names its rows give them.
function whyOf(story: Story | null, now: number): string {
  if (story === null) return "";
  const names = Object.fromEntries(
    shownMembers(story).flatMap((member) =>
      member.issue === null ? [] : [[member.issue_id, issueName(member.issue)]],
    ),
  ) as Record<number, string>;
  return storyWhy(story, names, now);
}

// "Since 19:10", or "For 9 days" once it is counted in days.
function sinceChip(ms: number, now: number): string {
  const since = sinceWords(ms, now);
  return `${since.endsWith("days") ? "For" : "Since"} ${since}`;
}

// One row for each problem: its emblem, which holds the state's mark and is
// the label of the box that ticks the row, its name and where, its state,
// since when and when last, its rate against the usual one, its day as cells
// and what can be done to it. On a phone a row is its name, where, its state
// where the tab's rows can differ, and its day. A row's name is the link that
// opens its pane.
export function ProblemTable(props: {
  problems: Problem[];
  tab: TabName;
  now: number;
  sort: Sort;
  onSort: (key: SortKey) => void;
  stories: Story[];
  // Since when each issue has needed the owner, where the hub said.
  needsFrom: ReadonlyMap<number, number> | null;
  picked: ReadonlySet<number>;
  onPick: (ids: number[], on: boolean) => void;
  // The issue in the pane.
  chosen: number | null;
  hrefOf: (id: number) => string;
  onOpen: (id: number) => void;
  onSuggested: (issue: IssueRow) => void;
  // A report of every issue of a problem that holds several, for the owner's
  // own agent.
  onCopyGroup: (problem: Problem) => void;
  busy: boolean;
  // A read of other rows is on its way.
  reading: boolean;
  // The window is a phone's, where a row is laid out for a narrow screen.
  phone: boolean;
}) {
  const { now, tab, phone } = props;
  const acting = props.problems.some(
    (problem) => suggestionOf(problem) !== null || problem.members > 1,
  );
  const columns = phone ? NARROW : acting ? [...WIDE, ACTIONS] : WIDE;
  const span = columns.length + 1;

  // Since when a row has needed the owner: the earliest the hub said of its
  // issues, and where it said nothing, for as long as it was seen.
  function since(problem: Problem): number | null {
    if (tab !== "needs") return null;
    const known = problem.ids.flatMap((id) => {
      const from = props.needsFrom?.get(id);
      return from === undefined ? [] : [from];
    });
    return known.length === 0 ? 0 : Math.min(...known);
  }

  const body: ComponentChildren[] = [];
  for (const row of drawn(props.problems, tab, props.sort, props.stories)) {
    if (row.kind === "story") {
      const why = whyOf(row.story, now);
      body.push(
        <tr key={`story-${String(row.id)}`} class="iss-story">
          <td colSpan={span} class="iss-name">
            <div
              class="iss-cut"
              title={`Began together. ${row.story?.title ?? row.title}.${why === "" ? "" : ` ${why}`}`}
            >
              <b>Began together.</b> {row.story?.title ?? row.title}.
              {why !== "" && <span class="iss-w"> {why}</span>}
            </div>
          </td>
        </tr>,
      );
      continue;
    }
    const { problem } = row;
    const { lead } = problem;
    const name = issueName(lead);
    const where =
      placeOf(lead) +
      (problem.members > 1 ? `, ${count(problem.members)} patterns` : "") +
      ((problem.resolved ?? 0) > 0
        ? `, ${count(problem.resolved ?? 0)} resolved`
        : "");
    const on = props.chosen !== null && problem.ids.includes(props.chosen);
    const [kind, word] = stateOf(lead);
    const day = dayOf(problem);
    const [rateNow, usually] = rateLines(day, tab);
    const suggested = suggestionOf(problem);
    const state = <State kind={kind}>{word}</State>;
    const strip = (
      <td class="iss-strip">
        <Strip
          thin
          cells={dayCells(day, now, since(problem))}
          label={dayWords(day)}
        />
      </td>
    );
    const classes = ["iss-pick", on ? "sel" : "", row.child ? "child" : ""];
    body.push(
      <tr
        key={lead.id}
        class={classes.filter(Boolean).join(" ")}
        {...rowAhead(props.hrefOf(lead.id))}
        onClick={(event) => {
          // The row opens wherever it is pressed, but for its own controls.
          if (
            (event.target as Element).closest("input, a, button, label") !==
            null
          ) {
            return;
          }
          props.onOpen(lead.id);
        }}
      >
        <td class="iss-check">
          {/* Named by the box's own label, so the mark says nothing here. */}
          <label class="emblem small iss-emblem">
            <input
              type="checkbox"
              aria-label={`Select ${name}`}
              checked={props.picked.has(lead.id)}
              onChange={() => {
                props.onPick([lead.id], !props.picked.has(lead.id));
              }}
            />
            {props.picked.has(lead.id) ? <CheckIcon /> : <State kind={kind} />}
          </label>
        </td>
        <td class="iss-name">
          <IssueLink
            class="iss-t iss-cut"
            id={lead.id}
            href={props.hrefOf(lead.id)}
            current={on}
            row
            title={name}
          >
            {name}
          </IssueLink>
          <span class="iss-w iss-cut" title={where}>
            {where}
          </span>
          {phone && MIXED.has(tab) && <span class="iss-st">{state}</span>}
        </td>
        {phone ? (
          strip
        ) : (
          <>
            <td class="iss-nowrap iss-st">{state}</td>
            <td class="iss-nowrap iss-since">
              <Chip>
                <ClockIcon />
                {sinceChip(problem.first_seen_ms, now)}
              </Chip>
              <span class="iss-w">{`last ${lastWords(problem.last_seen_ms, now)}`}</span>
            </td>
            <td class="iss-nowrap iss-rate">
              <b>{rateNow}</b>
              {usually !== "" && <span class="iss-w">{usually}</span>}
            </td>
            {strip}
            {acting && (
              <td class="iss-sug">
                <div class="iss-sugs">
                  {suggested !== null && (
                    <button
                      type="button"
                      class="chip"
                      title={lead.action_reason ?? undefined}
                      aria-disabled={props.busy ? "true" : undefined}
                      onClick={() => {
                        if (!props.busy) props.onSuggested(lead);
                      }}
                    >
                      {suggested.label.replace(/…$/, "")}
                    </button>
                  )}
                  {problem.members > 1 && (
                    <button
                      type="button"
                      class="chip"
                      aria-label={`${COPY_GROUP}: ${name}, ${count(problem.members)} patterns`}
                      title="Every issue of this row in one report, to paste into your own AI agent"
                      onClick={() => {
                        props.onCopyGroup(problem);
                      }}
                    >
                      {COPY_GROUP}
                    </button>
                  )}
                </div>
              </td>
            )}
          </>
        )}
      </tr>,
    );
  }

  return (
    <div class="iss-scroll">
      <table aria-busy={props.reading ? "true" : undefined}>
        <thead>
          <tr>
            <th class="iss-check">
              <PickAll
                problems={props.problems}
                picked={props.picked}
                onPick={props.onPick}
              />
            </th>
            {columns.map(([name, key, narrow]) => {
              const on = key !== null && props.sort.key === key;
              return (
                <th
                  key={name}
                  class={narrow}
                  aria-sort={
                    on
                      ? props.sort.dir === "asc"
                        ? "ascending"
                        : "descending"
                      : undefined
                  }
                >
                  {key === null ? (
                    name
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        props.onSort(key);
                      }}
                    >
                      {name}
                      {on && <SortIcon up={props.sort.dir === "asc"} />}
                    </button>
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>{body}</tbody>
      </table>
    </div>
  );
}
