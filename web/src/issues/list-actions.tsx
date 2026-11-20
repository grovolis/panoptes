import { createContext } from "preact";
import { useContext, useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { BanIcon, BellOffIcon, CheckIcon } from "../icons";
import { Link } from "../router";
import { Button, messageOf } from "../ui";
import { MUTES } from "./actions";
import type { IssueRow } from "./issue";

export type ListAction =
  | { kind: "resolve" }
  | { kind: "mute"; minutes: number | null; label: string }
  | { kind: "ignore" };

export type Outcome = {
  done: IssueRow[];
  skipped: number;
  failed: { issue: IssueRow; message: string }[];
};

// The same rules as the issue page's own controls: an ignore needs a log
// pattern of a stream, and nothing is done to an issue already resolved.
export function fits(issue: IssueRow, action: ListAction): boolean {
  if (issue.status === "resolved") return false;
  if (action.kind === "ignore") {
    return issue.kind === "log" && issue.stream !== null;
  }
  return true;
}

function path(issue: IssueRow, action: ListAction): string {
  return `/api/issues/${String(issue.id)}/${action.kind}`;
}

// One request at a time, in the order shown, so that a failure stops nothing
// after it and each answer is the hub's own.
export async function runAction(
  issues: IssueRow[],
  action: ListAction,
): Promise<Outcome> {
  const outcome: Outcome = { done: [], skipped: 0, failed: [] };
  for (const issue of issues) {
    if (!fits(issue, action)) {
      outcome.skipped += 1;
      continue;
    }
    const body =
      action.kind === "mute" ? { for_minutes: action.minutes } : undefined;
    try {
      outcome.done.push(await api<IssueRow>("POST", path(issue, action), body));
    } catch (caught) {
      outcome.failed.push({ issue, message: messageOf(caught) });
    }
  }
  return outcome;
}

function doneText(action: ListAction, n: number): string {
  switch (action.kind) {
    case "resolve":
      return `Resolved ${count(n)}.`;
    case "mute":
      return action.minutes === null
        ? `Muted ${count(n)} until you unmute.`
        : `Muted ${count(n)} for ${action.label}.`;
    case "ignore":
      return `Ignored ${plural(n, "pattern")}.`;
  }
}

// A failure leads, since it is what the owner has still to deal with.
export function outcomeText(action: ListAction, outcome: Outcome): string {
  const parts: string[] = [];
  const [first] = outcome.failed;
  if (first !== undefined) {
    parts.push(
      outcome.failed.length === 1
        ? `1 failed: ${first.message}`
        : `${count(outcome.failed.length)} failed, the first: ${first.message}`,
    );
  }
  if (outcome.done.length > 0 || first === undefined) {
    parts.push(doneText(action, outcome.done.length));
  }
  if (outcome.skipped > 0) parts.push(`${count(outcome.skipped)} skipped.`);
  return parts.join(" ");
}

export type ListActionsValue = {
  selected: ReadonlySet<number>;
  toggle: (id: number) => void;
  act: (
    issues: IssueRow[],
    action: ListAction,
    scope: "row" | "bulk",
  ) => Promise<void>;
  busy: boolean;
  // The hub's sentence for each issue the last action failed on.
  failures: ReadonlyMap<number, string>;
};

// The list's selection and actions, reached by its rows whatever groups they
// sit in; null anywhere else a row is drawn.
export const ListActions = createContext<ListActionsValue | null>(null);

export function useListActions(): ListActionsValue | null {
  return useContext(ListActions);
}

type Open = "mute" | "ignore" | null;

// Resolve, Mute… and Ignore over the issues given: one row's, or those ticked.
function Controls(props: {
  issues: IssueRow[];
  scope: "row" | "bulk";
  value: ListActionsValue;
  // The row's title, which tells its buttons from every other row's.
  describedBy?: string;
}) {
  const { issues, scope, value, describedBy } = props;
  const [open, setOpen] = useState<Open>(null);
  const muteButton = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const menuId = useId();
  const confirmId = useId();
  const headingId = useId();
  const resolvable = issues.filter((i) => fits(i, { kind: "resolve" }));
  const ignorable = issues.filter((i) => fits(i, { kind: "ignore" }));
  const busy = value.busy;

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
    else if (open === "ignore") heading.current?.focus();
  }, [open]);

  function close() {
    const trigger = open === "ignore" ? ignoreButton : muteButton;
    setOpen(null);
    trigger.current?.focus();
  }

  function act(action: ListAction) {
    if (busy) return;
    setOpen(null);
    void value.act(issues, action, scope);
  }

  function toggle(which: Exclude<Open, null>) {
    if (busy) return;
    if (open === which) close();
    else setOpen(which);
  }

  // A row offers only what fits it; the bar offers all three, and skips the
  // ticked issues an action does not fit.
  const showResolve = scope === "bulk" || resolvable.length > 0;
  const showMute = showResolve;
  const showIgnore = scope === "bulk" || ignorable.length > 0;
  const many = ignorable.length !== 1;
  const stream = ignorable[0]?.stream?.name ?? "";

  return (
    <div
      class={scope === "row" ? "row-actions" : "bulk-actions"}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || open === null) return;
        event.preventDefault();
        close();
      }}
    >
      {showResolve && (
        <button
          type="button"
          class="btn quiet"
          data-action="resolve"
          aria-describedby={describedBy}
          aria-disabled={busy || resolvable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (resolvable.length > 0) act({ kind: "resolve" });
          }}
        >
          <CheckIcon />
          Resolve
        </button>
      )}
      {showMute && (
        <button
          ref={muteButton}
          type="button"
          class="btn quiet"
          data-action="mute"
          aria-describedby={describedBy}
          aria-expanded={open === "mute" ? "true" : "false"}
          aria-controls={menuId}
          aria-disabled={busy || resolvable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (resolvable.length > 0) toggle("mute");
          }}
        >
          <BellOffIcon />
          Mute…
        </button>
      )}
      {showIgnore && (
        <button
          ref={ignoreButton}
          type="button"
          class="btn quiet"
          data-action="ignore"
          aria-describedby={describedBy}
          aria-expanded={open === "ignore" ? "true" : "false"}
          aria-controls={confirmId}
          aria-disabled={busy || ignorable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (ignorable.length > 0) toggle("ignore");
          }}
        >
          <BanIcon />
          {scope === "row" ? "Ignore…" : "Ignore patterns…"}
        </button>
      )}
      {open === "mute" && (
        <div
          id={menuId}
          ref={menu}
          class="menu"
          role="group"
          aria-label="Mute for"
        >
          {MUTES.map(([label, minutes]) => (
            <Button
              key={label}
              onClick={() => {
                act({ kind: "mute", minutes, label: label.toLowerCase() });
              }}
            >
              {label}
            </Button>
          ))}
        </div>
      )}
      {open === "ignore" && (
        <div
          id={confirmId}
          class="confirm"
          role="group"
          aria-labelledby={headingId}
        >
          <h3 id={headingId} ref={heading} tabIndex={-1}>
            {scope === "row"
              ? "Ignore this pattern?"
              : `Ignore ${plural(ignorable.length, "pattern")}?`}
          </h3>
          <p>
            {scope === "row"
              ? `Panoptes stops raising this pattern on ${stream} and resolves this issue.`
              : `Panoptes stops raising each pattern on its stream and resolves its issue.${
                  issues.length > ignorable.length
                    ? ` ${count(issues.length - ignorable.length)} ticked ${issues.length - ignorable.length === 1 ? "issue is" : "issues are"} not a log pattern and will be skipped.`
                    : ""
                }`}{" "}
            {many ? "Rules" : "The rule"} can be removed in{" "}
            <Link href="/ignore-rules">Ignore rules</Link>.
          </p>
          <div class="actions">
            <Button
              primary
              onClick={() => {
                act({ kind: "ignore" });
              }}
            >
              {many ? "Ignore the patterns" : "Ignore the pattern"}
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function RowActions(props: { issue: IssueRow; describedBy: string }) {
  const value = useListActions();
  if (value === null) return null;
  const failure = value.failures.get(props.issue.id);
  return (
    <>
      <Controls
        issues={[props.issue]}
        scope="row"
        value={value}
        describedBy={props.describedBy}
      />
      {failure !== undefined && <p class="row-failure">{failure}</p>}
    </>
  );
}

// The box sits in a label that fills the row's gutter, so that it is easy to
// hit and a near miss does not open the issue.
export function RowCheck(props: { issue: IssueRow }) {
  const value = useListActions();
  if (value === null) return null;
  return (
    <label class="row-check">
      <input
        type="checkbox"
        aria-label={`Select ${props.issue.title}`}
        checked={value.selected.has(props.issue.id)}
        onChange={() => {
          value.toggle(props.issue.id);
        }}
      />
    </label>
  );
}

export function BulkBar(props: { issues: IssueRow[]; onClear: () => void }) {
  const value = useListActions();
  if (value === null || props.issues.length === 0) return null;
  return (
    <div class="bulk-bar surface" role="group" aria-label="Selected issues">
      <span class="bulk-count">{count(props.issues.length)} selected</span>
      <Controls issues={props.issues} scope="bulk" value={value} />
      <Button quiet onClick={props.onClear}>
        Clear
      </Button>
    </div>
  );
}
