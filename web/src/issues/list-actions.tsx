import { createContext } from "preact";
import { useContext, useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { BanIcon, BellOffIcon, CheckIcon, UndoIcon } from "../icons";
import { Link } from "../router";
import { useToast } from "../toast";
import { Button, messageOf } from "../ui";
import { MUTES } from "./actions";
import { ReasonField, reasonOf } from "./reason";
import type { IssueRow, Pin } from "./issue";

export type ListAction =
  | { kind: "resolve" }
  | { kind: "mute"; minutes: number | null; label: string; reason?: string }
  | { kind: "ignore"; reason?: string }
  | { kind: "pin"; pin: Pin; label: string }
  | { kind: "reopen" };

export type Outcome = {
  done: IssueRow[];
  skipped: number;
  failed: { issue: IssueRow; message: string }[];
};

// The same rules as the issue page's own controls: an ignore needs a log
// pattern of a stream, and nothing is done to an issue already resolved.
export function fits(issue: IssueRow, action: ListAction): boolean {
  if (action.kind === "reopen") return issue.status === "resolved";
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
    const why =
      (action.kind === "mute" || action.kind === "ignore") &&
      action.reason !== undefined
        ? { reason: action.reason }
        : {};
    const body =
      action.kind === "mute"
        ? { for_minutes: action.minutes, ...why }
        : action.kind === "pin"
          ? { pin: action.pin }
          : action.kind === "ignore" && action.reason !== undefined
            ? why
            : undefined;
    try {
      const after = await api<IssueRow & { changed?: boolean }>(
        "POST",
        path(issue, action),
        body,
      );
      // Resolved by a pass or another tab before this request came.
      if (after.changed === false) outcome.skipped += 1;
      else outcome.done.push(after);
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
    case "pin":
      return `Set ${count(n)} to ${action.label}.`;
    case "reopen":
      return `Reopened ${count(n)}.`;
  }
}

// The model's suggestion as the row's first button, in the page's own words:
// what it runs, or the ignore that asks first, or the details to copy.
export type Suggested = {
  label: string;
  run: ListAction | "ignore" | "copy";
};

const SUGGESTED: Record<string, Suggested> = {
  fix: { label: "Copy details for your agent", run: "copy" },
  ignore_pattern: { label: "Ignore this pattern…", run: "ignore" },
  mute_hour: {
    label: "Mute for an hour",
    run: { kind: "mute", minutes: 60, label: "an hour" },
  },
  mute_day: {
    label: "Mute for a day",
    run: { kind: "mute", minutes: 1440, label: "a day" },
  },
  mute_week: {
    label: "Mute for a week",
    run: { kind: "mute", minutes: 10080, label: "a week" },
  },
  pin_ignore: {
    label: "Set to Noise",
    run: { kind: "pin", pin: "ignore", label: "Noise" },
  },
  pin_digest: {
    label: "Set to Digest only",
    run: { kind: "pin", pin: "digest", label: "Digest only" },
  },
  pin_alert: {
    label: "Set to Always alert",
    run: { kind: "pin", pin: "alert", label: "Always alert" },
  },
  resolve: { label: "Resolve", run: { kind: "resolve" } },
};

export function rowSuggestion(issue: IssueRow): Suggested | null {
  const action = issue.action ?? null;
  if (action === null || issue.status === "resolved") return null;
  return Object.hasOwn(SUGGESTED, action)
    ? (SUGGESTED[action] as Suggested)
    : null;
}

const CANNOT_COPY_DETAILS =
  "The details could not be copied here. Open the issue to copy them.";

const COPIED_DETAILS = "Copied the details for your agent.";

function detailsOf(issue: IssueRow): Promise<string> {
  return api<{ agent_details?: string | null }>(
    "GET",
    `/api/issues/${String(issue.id)}`,
  ).then((detail) => {
    const text = detail.agent_details ?? null;
    if (text === null) throw new Error("No details to copy.");
    return text;
  });
}

// Safari lets a page write to the clipboard only within the click itself, so
// the write is asked for at once with the text still on its way; a browser
// without ClipboardItem writes it once it has come.
function copyDetails(issue: IssueRow): Promise<string> {
  const text = detailsOf(issue);
  let done: Promise<void>;
  try {
    done =
      typeof ClipboardItem === "undefined"
        ? text.then((t) => navigator.clipboard.writeText(t))
        : navigator.clipboard.write([
            new ClipboardItem({
              "text/plain": text.then(
                (t) => new Blob([t], { type: "text/plain" }),
              ),
            }),
          ]);
  } catch {
    done = Promise.reject(new Error("No clipboard."));
  }
  // No clipboard on a page served over plain HTTP from another machine.
  return done.then(
    () => COPIED_DETAILS,
    () => CANNOT_COPY_DETAILS,
  );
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
  // A row's menu or confirm opening or closing, which holds the list's own
  // reads while it is open.
  opened: (key: string, open: boolean) => void;
  // Ticks every row given, or takes the ticks off when all are ticked; `more`
  // reads the rest of a group not yet shown, which are ticked as they come.
  selectAll: (rows: IssueRow[], more?: () => Promise<IssueRow[]>) => void;
};

// A tick box over a whole group of rows: ticked when every row is, mixed
// when some are.
export function GroupCheck(props: {
  label: string;
  rows: IssueRow[];
  total: number;
  more?: () => Promise<IssueRow[]>;
}) {
  const value = useListActions();
  const box = useRef<HTMLInputElement>(null);
  const ticked = props.rows.filter((r) => value?.selected.has(r.id)).length;
  const all = ticked > 0 && ticked >= props.total;
  useEffect(() => {
    if (box.current !== null) box.current.indeterminate = ticked > 0 && !all;
  }, [ticked, all]);
  if (value === null || props.total === 0) return null;
  return (
    <label class="row-check group-check">
      <input
        ref={box}
        type="checkbox"
        aria-label={props.label}
        checked={all}
        onChange={() => {
          value.selectAll(props.rows, all ? undefined : props.more);
        }}
      />
    </label>
  );
}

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
  const [reason, setReason] = useState("");
  const muteButton = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
  const suggestButton = useRef<HTMLButtonElement>(null);
  const toast = useToast();
  const suggested =
    scope === "row" && issues[0] !== undefined
      ? rowSuggestion(issues[0])
      : null;
  const menu = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const menuId = useId();
  const confirmId = useId();
  const headingId = useId();
  const resolvable = issues.filter((i) => fits(i, { kind: "resolve" }));
  const reopenable = issues.filter((i) => fits(i, { kind: "reopen" }));
  const ignorable = issues.filter((i) => fits(i, { kind: "ignore" }));
  const busy = value.busy;

  const openedKey = useId();
  useEffect(() => {
    value.opened(openedKey, open !== null);
  }, [open]);
  useEffect(
    () => () => {
      value.opened(openedKey, false);
    },
    [],
  );

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
    else if (open === "ignore") heading.current?.focus();
  }, [open]);

  function close() {
    const trigger =
      open === "ignore"
        ? (ignoreButton.current ?? suggestButton.current)
        : muteButton.current;
    setOpen(null);
    trigger?.focus();
  }

  function suggest(run: Suggested["run"]) {
    if (busy) return;
    if (run === "ignore") toggle("ignore");
    else if (run === "copy") {
      const [issue] = issues;
      if (issue !== undefined) void copyDetails(issue).then(toast);
    } else act(run);
  }

  function act(action: ListAction) {
    if (busy) return;
    setOpen(null);
    setReason("");
    void value.act(issues, action, scope);
  }

  function toggle(which: Exclude<Open, null>) {
    if (busy) return;
    if (open === which) close();
    else setOpen(which);
  }

  // A row offers only what fits it; the bar offers all three, and skips the
  // ticked issues an action does not fit.
  const showResolve =
    (scope === "bulk" || resolvable.length > 0) &&
    suggested?.label !== "Resolve";
  const showMute = scope === "bulk" || resolvable.length > 0;
  const showReopen = reopenable.length > 0;
  const showIgnore =
    (scope === "bulk" || ignorable.length > 0) && suggested?.run !== "ignore";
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
      {suggested !== null && (
        <span class="sug-wrap">
          <span class="muted">Suggested</span>
          <button
            ref={suggestButton}
            type="button"
            class="btn sug"
            aria-describedby={describedBy}
            aria-expanded={
              suggested.run === "ignore"
                ? open === "ignore"
                  ? "true"
                  : "false"
                : undefined
            }
            aria-controls={suggested.run === "ignore" ? confirmId : undefined}
            aria-disabled={busy ? "true" : undefined}
            onClick={() => {
              suggest(suggested.run);
            }}
          >
            {suggested.label}
          </button>
        </span>
      )}
      {showReopen && (
        <button
          type="button"
          class="btn quiet"
          data-action="reopen"
          aria-describedby={describedBy}
          aria-disabled={busy ? "true" : undefined}
          onClick={() => {
            act({ kind: "reopen" });
          }}
        >
          <UndoIcon />
          Reopen
        </button>
      )}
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
                act({
                  kind: "mute",
                  minutes,
                  label: label.toLowerCase(),
                  reason: reasonOf(reason),
                });
              }}
            >
              {label}
            </Button>
          ))}
          <ReasonField value={reason} onInput={setReason} />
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
          <ReasonField value={reason} onInput={setReason} />
          <div class="actions">
            <Button
              primary
              onClick={() => {
                act({ kind: "ignore", reason: reasonOf(reason) });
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
