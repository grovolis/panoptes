import type { ComponentChildren } from "preact";
import { useId, useRef, useState } from "preact/hooks";

import { dateOf, plural } from "../format";
import { useToast } from "../toast";
import type { Mark } from "../ui";
import { type IssueRow, LEVELS } from "./issue";
import {
  copyDetails,
  RowCheck,
  RowControls,
  rowSuggestion,
  useListActions,
} from "./list-actions";
import { RowHeadline } from "./opened";
import { rateWords } from "./rate";
import { Headline, headlineText, isLive, rowState } from "./row";
import { Strip } from "./strip";

export type RowContext = {
  kinds: Map<number, string>;
  // Under a host heading the row need not name the host again.
  named: boolean;
  now: number;
  // When the owner last looked at the list, for what is new since then.
  since: number | null;
};

const QUIET_DAY = Array<number>(24).fill(0);

// The state's mark, drawn in a 10 px box at 9 px.
const STATE_PATHS: Record<Mark, string> = {
  down: "M1.5 1.5h7v7h-7Z",
  worse: "M5 1 9.5 9 0.5 9Z",
  new: "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9Z",
  quiet:
    "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9ZM5 2a3 3 0 1 0 0 6a3 3 0 1 0 0-6Z",
  done: "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9Z",
};

// Each type's glyph: a ring, a diamond, a triangle, or a small dot for the
// rest.
const TYPE_PATHS: Record<string, string> = {
  observation:
    "M5 1a4 4 0 1 1 0 8a4 4 0 1 1 0-8ZM5 2.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 1 0 0-4.6Z",
  critical: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  error: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  warning: "M5 1.2 9.4 8.8 0.6 8.8Z",
};

const DOT = "M5 2a3 3 0 1 1 0 6a3 3 0 1 1 0-6Z";

// The type a row is tinted by, as the hub names types.
const LEVEL_TYPES: Record<number, string> = {
  50: "critical",
  40: "error",
  30: "warning",
  20: "info",
  10: "debug",
};

export function typeOf(issue: IssueRow): string {
  if (issue.kind === "observation") return "observation";
  return (
    (issue.level === null ? undefined : LEVEL_TYPES[issue.level]) ?? "other"
  );
}

export function kindText(issue: IssueRow): string {
  if (issue.kind === "observation") return "Observation";
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}

// Without a stream an issue is about the host, or the Home Assistant
// instance, as a whole.
function streamText(issue: IssueRow, kinds: Map<number, string>): string {
  if (issue.stream !== null) return issue.stream.name;
  return kinds.get(issue.source.id) === "home_assistant"
    ? "The whole instance"
    : "The whole host";
}

export function Where(props: { issue: IssueRow; context: RowContext }) {
  const { issue, context } = props;
  return (
    <div class="lrow-where">
      {!context.named && <b class="lrow-host">{issue.source.name}</b>}
      <span class="lrow-stream">{streamText(issue, context.kinds)}</span>
    </div>
  );
}

export function StateWord(props: { state: [Mark, string] }) {
  const [mark, word] = props.state;
  return (
    <span class={`lrow-state ${mark}`}>
      <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true">
        <path d={STATE_PATHS[mark]} />
      </svg>
      {word}
    </span>
  );
}

export function TypeWord(props: { issue: IssueRow }) {
  const type = typeOf(props.issue);
  return (
    <>
      <svg
        class={`lrow-glyph type-${type}`}
        width="10"
        height="10"
        viewBox="0 0 10 10"
        aria-hidden="true"
      >
        <path d={TYPE_PATHS[type] ?? DOT} />
      </svg>
      <span class={`lrow-type type-tag type-${type}`}>
        {kindText(props.issue)}
      </span>
    </>
  );
}

export function Chevron(props: {
  open: boolean;
  label: string;
  controls?: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      class="lrow-chev"
      aria-label={`${props.open ? "Close" : "Open"} ${props.label}`}
      aria-expanded={props.open ? "true" : "false"}
      aria-controls={props.controls}
      onClick={props.onToggle}
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 14 14"
        aria-hidden="true"
        class={props.open ? "open" : undefined}
      >
        <path d="M3 5.5l4 4 4-4" />
      </svg>
    </button>
  );
}

// A quiet Digest inside a what-to-do group is said by the group itself.
function stateShown(state: [Mark, string], grouped: boolean): boolean {
  return !(grouped && state[1] === "Digest");
}

function mutedFact(issue: IssueRow, now: number): string | null {
  if (!issue.muted) return null;
  return issue.muted_until_ms === null
    ? "Muted"
    : `Muted until ${dateOf(issue.muted_until_ms, now)}`;
}

// The model's suggestion, or Reopen for a resolved row, as one small button;
// an ignore asks first under the row.
function Suggestion(props: {
  issue: IssueRow;
  describedBy: string;
  ignoring: boolean;
  onIgnore: (open: boolean) => void;
  button: { current: HTMLButtonElement | null };
}) {
  const { issue } = props;
  const value = useListActions();
  const toast = useToast();
  if (value === null) return null;
  const busy = value.busy;
  if (issue.status === "resolved") {
    return (
      <button
        ref={props.button}
        type="button"
        class="lrow-suggest"
        data-action="reopen"
        aria-describedby={props.describedBy}
        aria-disabled={busy ? "true" : undefined}
        onClick={() => {
          if (!busy) void value.act([issue], { kind: "reopen" }, "row");
        }}
      >
        Reopen
      </button>
    );
  }
  const suggested = rowSuggestion(issue);
  if (suggested === null) return null;
  const { run } = suggested;
  const reason = issue.action_reason ?? null;
  return (
    <button
      ref={props.button}
      type="button"
      class="lrow-suggest"
      title={reason !== null && reason !== "" ? reason : undefined}
      aria-describedby={props.describedBy}
      aria-expanded={
        run === "ignore" ? (props.ignoring ? "true" : "false") : undefined
      }
      aria-disabled={busy ? "true" : undefined}
      onClick={() => {
        if (busy) return;
        if (run === "ignore") props.onIgnore(!props.ignoring);
        else if (run === "copy") void copyDetails(issue).then(toast);
        else void value.act([issue], run, "row");
      }}
    >
      {suggested.label}
    </button>
  );
}

// One issue in two lines: how it stands and what it is called, then its type
// and summary; where it is, how often it is seen, and what to do about it.
export function LedgerRow(props: {
  issue: IssueRow;
  context: RowContext;
  grouped: boolean;
  open: boolean;
  onToggle: () => void;
  children?: ComponentChildren;
}) {
  const { issue, context } = props;
  const value = useListActions();
  const headlineId = useId();
  const openedId = useId();
  // Only what is drawn under an open row can be named as what it opens.
  const opened =
    props.open && props.children != null && props.children !== false;
  const [ignoring, setIgnoring] = useState(false);
  const suggest = useRef<HTMLButtonElement>(null);
  const state = rowState(issue);
  const label = headlineText(issue);
  const muted = mutedFact(issue, context.now);
  const fresh = context.since !== null && issue.first_seen_ms > context.since;
  const { rate, aside } = rateWords(issue, context.now);
  const failure = value?.failures.get(issue.id);
  return (
    <li class="lrow" data-issue={String(issue.id)}>
      <div class="lrow-main">
        <RowCheck issue={issue} label={label} />
        <button
          type="button"
          class="lrow-words"
          aria-expanded={props.open ? "true" : "false"}
          aria-controls={opened ? openedId : undefined}
          onClick={props.onToggle}
        >
          <span class="lrow-l1">
            {stateShown(state, props.grouped) && <StateWord state={state} />}
            <Headline issue={issue} id={headlineId} />
            {muted !== null && <span class="fact">{muted}</span>}
            {fresh && <span class="fact">New since you looked</span>}
          </span>
          <span class="lrow-l2">
            <TypeWord issue={issue} />
            {issue.summary !== null && issue.summary !== "" && (
              <span class="lrow-summary">{issue.summary}</span>
            )}
          </span>
        </button>
        <Where issue={issue} context={context} />
        <div class="lrow-activity">
          <Strip
            hours={issue.last_day ?? QUIET_DAY}
            present={issue.present ?? null}
            live={isLive(issue.last_seen_ms, context.now)}
          />
          <div class="lrow-counts">
            <span class="lrow-rate">{rate}</span>
            <span class="lrow-aside">{aside}</span>
          </div>
        </div>
        <div class="lrow-do">
          <Suggestion
            issue={issue}
            describedBy={headlineId}
            ignoring={ignoring}
            onIgnore={setIgnoring}
            button={suggest}
          />
          <Chevron
            open={props.open}
            label={label}
            controls={opened ? openedId : undefined}
            onToggle={props.onToggle}
          />
        </div>
      </div>
      {ignoring && (
        <RowControls
          issue={issue}
          question={{
            onClose: () => {
              setIgnoring(false);
              suggest.current?.focus();
            },
          }}
        />
      )}
      {failure !== undefined && <p class="row-failure">{failure}</p>}
      {opened && (
        <div id={openedId}>
          <RowHeadline.Provider value={headlineId}>
            {props.children}
          </RowHeadline.Provider>
        </div>
      )}
    </li>
  );
}

// A group's head on one line: its tick box in the rows' tick column, then
// its name, count, what it means and its own action.
export function GroupHead(props: {
  id: string;
  name: string;
  count: number;
  line: string;
  select: ComponentChildren;
  action?: ComponentChildren;
  needs?: boolean;
}) {
  return (
    <div class={props.needs === true ? "lhead needs" : "lhead"}>
      {props.select}
      <h2 id={props.id}>{props.name}</h2>
      <span class="lhead-count">{plural(props.count, "issue")}</span>
      <span class="lhead-line">{props.line}</span>
      {props.action}
    </div>
  );
}
