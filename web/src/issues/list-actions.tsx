import { type ComponentChildren, createContext } from "preact";
import { useContext, useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { BanIcon, BellOffIcon, CheckIcon, UndoIcon } from "../icons";
import { Link } from "../router";
import { Button, messageOf } from "../ui";
import { MUTES } from "./actions";
import { KeyAsk } from "./keys";
import { ReasonField, reasonOf } from "./reason";
import type { IssueRow, Pin } from "./issue";
import type { Done } from "./undo";

export type ListAction =
  | { kind: "resolve" }
  | { kind: "mute"; minutes: number | null; label: string; reason?: string }
  | { kind: "ignore"; reason?: string }
  | { kind: "pin"; pin: Pin; label: string }
  | { kind: "reopen" };

// The hub's answer to one action on one issue: the row as it is now, with
// the rule an ignore added, null when the rule was already there.
export type Answer = IssueRow & { changed?: boolean; rule_id?: number | null };

export type Outcome = {
  done: Answer[];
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
      const after = await api<Answer>("POST", path(issue, action), body);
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

export const COPIED_DETAILS = "Copied the details for your agent.";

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
export function copyDetails(issue: IssueRow): Promise<string> {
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
  // What a row's own action did, said where its suggestion was until the
  // row's group is read again after a later read of the hub's, with the
  // hub's answer, which what is done to the row next acts on.
  done: ReadonlyMap<number, Done & { answer: IssueRow }>;
  undo: (id: number) => void;
  // Takes back the latest change that can be taken back.
  undoLast: () => void;
  // Copies a row's details for an agent, and says so on the row once copied.
  copy: (issue: IssueRow) => void;
  // A new assessment changes the row's closed line, so the rows are read again.
  assessed: () => void;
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
  // The ignore question alone, asked by a row's suggestion; it is gone once
  // answered or cancelled.
  only?: { onClose: () => void };
  // A count that opens the ignore question each time it goes up, for a
  // suggestion shown apart from these buttons.
  ask?: number;
  // What else a row offers, after these buttons and before a menu or
  // question, which take a line of their own under them.
  children?: ComponentChildren;
}) {
  const { issues, scope, value, describedBy, only } = props;
  const [open, setOpen] = useState<Open>(only === undefined ? null : "ignore");
  useEffect(() => {
    if ((props.ask ?? 0) > 0 && !value.busy) setOpen("ignore");
  }, [props.ask]);
  const [reason, setReason] = useState("");
  const muteButton = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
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

  // A key asks for a row's Mute menu, which only its opened well offers, or
  // for whatever menu is open to close.
  const keyAsk = useContext(KeyAsk);
  useEffect(() => {
    const { ask } = keyAsk;
    if (ask === null) return;
    if (ask.what === "close") {
      if (open === null) return;
      close();
      keyAsk.settle();
    } else if (
      ask.what === "mute" &&
      scope === "row" &&
      only === undefined &&
      issues[0]?.id === ask.id
    ) {
      keyAsk.settle();
      if (!busy && resolvable.length > 0) setOpen("mute");
    }
  }, [keyAsk.ask]);

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
    else if (open === "ignore") heading.current?.focus();
    else if (only !== undefined) only.onClose();
  }, [open]);

  function close() {
    const trigger =
      open === "ignore" ? ignoreButton.current : muteButton.current;
    setOpen(null);
    trigger?.focus();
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
  const buttons = only === undefined;
  const showResolve = buttons && (scope === "bulk" || resolvable.length > 0);
  const showMute = buttons && (scope === "bulk" || resolvable.length > 0);
  const showReopen = buttons && reopenable.length > 0;
  const showIgnore = buttons && (scope === "bulk" || ignorable.length > 0);
  const many = ignorable.length !== 1;
  const stream = ignorable[0]?.stream?.name ?? "";
  // A row's are the small buttons of its opened well, in words alone; the
  // bar's are quiet buttons with their icons.
  const row = scope === "row";
  const look = row ? "lopen-btn" : "btn quiet";

  return (
    <div
      class={row ? (buttons ? "lopen-actions" : "lrow-under") : "bulk-actions"}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || open === null) return;
        event.preventDefault();
        close();
      }}
    >
      {/* A space after each button, so that their words read apart where
          the buttons' text is taken together. */}
      {showReopen && (
        <button
          type="button"
          class={look}
          data-action="reopen"
          aria-describedby={describedBy}
          aria-disabled={busy ? "true" : undefined}
          onClick={() => {
            act({ kind: "reopen" });
          }}
        >
          {!row && <UndoIcon />}
          Reopen
        </button>
      )}{" "}
      {showResolve && (
        <button
          type="button"
          class={look}
          data-action="resolve"
          aria-describedby={describedBy}
          aria-disabled={busy || resolvable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (resolvable.length > 0) act({ kind: "resolve" });
          }}
        >
          {!row && <CheckIcon />}
          Resolve
        </button>
      )}{" "}
      {showMute && (
        <button
          ref={muteButton}
          type="button"
          class={look}
          data-action="mute"
          aria-describedby={describedBy}
          aria-expanded={open === "mute" ? "true" : "false"}
          aria-controls={menuId}
          aria-disabled={busy || resolvable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (resolvable.length > 0) toggle("mute");
          }}
        >
          {!row && <BellOffIcon />}
          Mute…
        </button>
      )}{" "}
      {showIgnore && (
        <button
          ref={ignoreButton}
          type="button"
          class={look}
          data-action="ignore"
          aria-describedby={describedBy}
          aria-expanded={open === "ignore" ? "true" : "false"}
          aria-controls={confirmId}
          aria-disabled={busy || ignorable.length === 0 ? "true" : undefined}
          onClick={() => {
            if (ignorable.length > 0) toggle("ignore");
          }}
        >
          {!row && <BanIcon />}
          {row ? "Ignore…" : "Ignore patterns…"}
        </button>
      )}{" "}
      {buttons && props.children}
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

// One row's Resolve, Mute… and Ignore…, with what else its opened well
// offers after them; or, with `question`, only the ignore question its
// suggestion asks, under the row.
export function RowControls(props: {
  issue: IssueRow;
  describedBy?: string;
  question?: { onClose: () => void };
  ask?: number;
  children?: ComponentChildren;
}) {
  const value = useListActions();
  if (value === null) return null;
  return (
    <Controls
      issues={[props.issue]}
      scope="row"
      value={value}
      describedBy={props.describedBy}
      only={props.question}
      ask={props.ask}
    >
      {props.children}
    </Controls>
  );
}

// The box sits in a label that fills the row's tick column, so that it is
// easy to hit and a near miss does not open the row.
export function RowCheck(props: { issue: IssueRow; label: string }) {
  const value = useListActions();
  if (value === null) return null;
  return (
    <label class="row-check lrow-tick">
      <input
        type="checkbox"
        aria-label={`Select ${props.label}`}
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
