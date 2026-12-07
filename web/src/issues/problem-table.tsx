import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { Strip } from "../charts";
import { count } from "../format";
import { State } from "../ui";
import type { Sort, SortKey, TabName } from "./address";
import type { IssueRow } from "./issue";
import { IssueLink } from "./issue-link";
import { COPY_GROUP, rowSuggestion } from "./list-actions";
import { dayOf, type Problem } from "./problems";
import { type Rule, ruleWords, shownMembers, type Story } from "./stories";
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

// The columns, with what a press on the head sorts by where the column is
// one of the hub's orders, and the class of a column that gives way where
// the list is narrow.
const COLUMNS: [string, SortKey | null, string | undefined][] = [
  ["Issue", "issue", undefined],
  ["State", "state", undefined],
  ["Since", "began", "iss-wide iss-since"],
  ["Rate", null, "iss-wide iss-rate"],
  ["Last 24 hours", null, "iss-wide iss-strip"],
  ["Suggested", null, "iss-wide iss-sug"],
];

const SPAN = COLUMNS.length + 1;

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

// Why a story's issues belong together: the rule's own sentence, and the
// model's of the likely cause where it wrote one.
function storyWhy(story: Story | null, now: number): string {
  if (story === null) return "";
  const names = Object.fromEntries(
    shownMembers(story).flatMap((member) =>
      member.issue === null ? [] : [[member.issue_id, issueName(member.issue)]],
    ),
  ) as Record<number, string>;
  const rule =
    "together" in story.rule ? ruleWords(story.rule as Rule, names, now) : "";
  return [rule, story.cause ?? ""].filter((part) => part !== "").join(" ");
}

// One row for each problem: its name and where, its state, since when and
// when last, its rate against the usual one, its day as cells and what
// Panoptes suggests. A row's name is the link that opens its pane.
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
}) {
  const { now, tab } = props;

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
      const why = storyWhy(row.story, now);
      body.push(
        <tr key={`story-${String(row.id)}`} class="iss-story">
          <td colSpan={SPAN}>
            <b>Began together.</b> {row.story?.title ?? row.title}.
            {why !== "" && <span class="iss-w"> {why}</span>}
          </td>
        </tr>,
      );
      continue;
    }
    const { problem } = row;
    const { lead } = problem;
    const name = issueName(lead);
    const on = props.chosen !== null && problem.ids.includes(props.chosen);
    const [kind, word] = stateOf(lead);
    const day = dayOf(problem);
    const [rateNow, usually] = rateLines(day, tab);
    const suggested = rowSuggestion(lead);
    const classes = ["iss-pick", on ? "sel" : "", row.child ? "child" : ""];
    body.push(
      <tr
        key={lead.id}
        class={classes.filter(Boolean).join(" ")}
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
          <input
            type="checkbox"
            aria-label={`Select ${name}`}
            checked={props.picked.has(lead.id)}
            onChange={() => {
              props.onPick([lead.id], !props.picked.has(lead.id));
            }}
          />
        </td>
        <td>
          <IssueLink
            class="iss-t"
            id={lead.id}
            href={props.hrefOf(lead.id)}
            current={on}
            row
          >
            {name}
          </IssueLink>
          <span class="iss-w">
            {placeOf(lead)}
            {problem.members > 1 && `, ${count(problem.members)} patterns`}
          </span>
        </td>
        <td class="iss-nowrap">
          <State kind={kind}>{word}</State>
        </td>
        <td class="iss-nowrap iss-wide iss-since">
          {sinceWords(problem.first_seen_ms, now)}
          <span class="iss-w">{`last ${lastWords(problem.last_seen_ms, now)}`}</span>
        </td>
        <td class="iss-nowrap iss-wide iss-rate">
          {rateNow}
          {usually !== "" && <span class="iss-w">{usually}</span>}
        </td>
        <td class="iss-strip iss-wide">
          <Strip
            cells={dayCells(day, now, since(problem))}
            label={dayWords(day)}
          />
        </td>
        <td class="iss-wide iss-sug">
          <div class="iss-sugs">
            {suggested !== null && suggested.run !== "copy" && (
              <button
                type="button"
                class="iss-chip"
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
                class="iss-chip"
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
            {COLUMNS.map(([name, key, narrow]) => {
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
                      <span aria-hidden="true">
                        {on ? (props.sort.dir === "asc" ? " ↑" : " ↓") : ""}
                      </span>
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
