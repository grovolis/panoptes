import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock } from "../format";
import { BanIcon, BellOffIcon, CheckIcon, UndoIcon } from "../icons";
import { Link } from "../router";
import { Button, ErrorAlert, GoLink, Select, useAction } from "../ui";
import type { IssueDetail, IssueRow, Pin } from "./issue";
import { ReasonField, reasonOf } from "./reason";

const PINS: [string, string][] = [
  ["", "As assessed"],
  ["alert", "Always alert"],
  ["digest", "Digest only"],
  ["ignore", "Noise"],
];

export const MUTES: [string, number | null][] = [
  ["1 hour", 60],
  ["1 day", 1440],
  ["1 week", 10080],
  ["Until I unmute", null],
];

// Five minutes either side of the newest sample.
const AROUND_MS = 5 * 60_000;

// A pin by the name its severity choice gives it.
export function pinName(pin: string): string {
  return (PINS.find(([value]) => value === pin) ?? ["", pin])[1];
}

export const SUGGESTED_PIN_NOTE =
  "Set from a suggestion you accepted. It applies to log issues only: container and host problems keep their own severity.";

export function pinned(pin: Pin | null): string {
  if (pin === null) return "Pin removed.";
  return `Pinned to ${pinName(pin)}.`;
}

function surrounding(issue: IssueDetail): string | null {
  if (issue.stream === null || issue.samples.length === 0) return null;
  const newest = Math.max(...issue.samples.map((s) => s.at_ms));
  const query = new URLSearchParams({
    stream: String(issue.stream.id),
    from: String(newest - AROUND_MS),
    to: String(newest + AROUND_MS),
  });
  return `/logs?${query.toString()}`;
}

export function PinSelect(props: {
  label: string;
  value: Pin | null;
  busy?: boolean;
  hint?: string;
  // The pin the model suggested, which marks the field.
  suggested?: boolean;
  onChange: (pin: Pin | null) => void;
}) {
  const id = useId();
  const hintId = useId();
  return (
    <div class={props.suggested === true ? "field pin suggested" : "field pin"}>
      <label for={id}>{props.label}</label>
      <Select
        id={id}
        value={props.value ?? ""}
        aria-disabled={props.busy === true ? "true" : undefined}
        aria-describedby={props.hint === undefined ? undefined : hintId}
        onChange={(event) => {
          // Left enabled so that it keeps the focus; the change is not taken,
          // and the select goes back to the pin as it is.
          if (props.busy === true) {
            event.currentTarget.value = props.value ?? "";
            return;
          }
          const chosen = event.currentTarget.value;
          props.onChange(chosen === "" ? null : (chosen as Pin));
        }}
      >
        {PINS.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </Select>
      {props.hint !== undefined && (
        <p id={hintId} class="hint">
          {props.hint}
        </p>
      )}
    </div>
  );
}

// The issue's own actions are equals, so none of them is filled. `busy` is
// the page's, shared with the severity choices, so that one request runs at
// a time: `onStart` says whether this one may begin, and `onSettled` frees
// the page once it has ended either way.
export function Actions(props: {
  issue: IssueDetail;
  busy: boolean;
  onStart: () => boolean;
  onSettled: () => void;
  onDone: (
    row: IssueRow,
    text: string,
    undo?: () => void,
    reason?: (why: string) => Promise<string>,
  ) => void;
}) {
  const { issue } = props;
  const action = useAction();
  // What an Undo raised a few seconds ago needs is the page as it is now, not
  // as it was when the mute was sent.
  const current = useRef(props);
  current.current = props;
  const [menu, setMenu] = useState<"mute" | "ignore" | null>(null);
  const [reason, setReason] = useState("");
  // Mute… or Unmute is always in the row, so the focus can rest on it when
  // the control that had it goes away.
  const first = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
  const firstChoice = useRef<HTMLDivElement>(null);
  const confirmHeading = useRef<HTMLHeadingElement>(null);
  const sent = useRef<"idle" | "sent" | "running">("idle");
  const menuId = useId();
  const confirmId = useId();
  const headingId = useId();
  const path = `/api/issues/${String(issue.id)}`;
  const logs = surrounding(issue);
  const resolved = issue.status === "resolved";
  const ignorable = issue.kind === "log" && issue.stream !== null && !resolved;
  // The model's suggestion marks its control; nothing is done until it is used.
  const suggested = issue.assessment?.action ?? null;

  useEffect(() => {
    if (menu === "mute") {
      firstChoice.current?.querySelector<HTMLElement>("button")?.focus();
    } else if (menu === "ignore") {
      confirmHeading.current?.focus();
    }
  }, [menu]);

  // A request begun elsewhere on the page, such as a severity choice, closes
  // an open menu as one begun here does, leaving the focus where it is.
  // Once a request of this row has ended, the button that was pressed may
  // have gone (a menu item, Mute… turned into Unmute, Resolve once
  // resolved). The request counts as ended only after a render that showed
  // it running, since an effect still pending from before the press would
  // otherwise see the page not busy and look for the focus too soon.
  useEffect(() => {
    if (props.busy) {
      if (sent.current === "sent") sent.current = "running";
      setMenu(null);
      return;
    }
    if (sent.current !== "running") return;
    sent.current = "idle";
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      first.current?.focus();
    }
  }, [props.busy]);

  function close() {
    const trigger = menu === "ignore" ? ignoreButton.current : first.current;
    setMenu(null);
    trigger?.focus();
  }

  // The way back from an action, offered by the toast: what to post and what
  // to say once it is done.
  type Undo = { what: string; text: string };

  function post(
    what: string,
    text: (row: IssueRow) => string,
    body?: unknown,
    undo?: Undo,
    // Whether the toast offers a reason to keep with what was done.
    askReason = false,
  ) {
    if (!props.onStart()) return;
    if (menu !== null) close();
    sent.current = "sent";
    void action
      .run(async () => {
        const row = await api<IssueRow>("POST", `${path}/${what}`, body);
        props.onDone(
          row,
          text(row),
          undo === undefined
            ? undefined
            : () => {
                takeBack(path, undo);
              },
          askReason
            ? async (why: string) => {
                await api("POST", `${path}/reason`, { reason: why });
                return "Reason kept.";
              }
            : undefined,
        );
      })
      .then(props.onSettled);
  }

  // The way back goes to the issue the action was taken on, and the page
  // takes the result only if it is still on that issue.
  function takeBack(undoPath: string, undo: Undo) {
    const page = current.current;
    if (!page.onStart()) return;
    // Undo's own button has gone with the toast, so the focus is looked for
    // as after any other action of the row.
    sent.current = "sent";
    void action
      .run(async () => {
        const row = await api<IssueRow>("POST", `${undoPath}/${undo.what}`);
        if (row.id === current.current.issue.id) {
          current.current.onDone(row, undo.text);
        }
      })
      .then(page.onSettled);
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Escape" || menu === null) return;
    event.preventDefault();
    close();
  }

  const muteMenu = menu === "mute" && (
    <div
      id={menuId}
      ref={firstChoice}
      class="menu"
      role="group"
      aria-label="Mute for"
    >
      {MUTES.map(([label, minutes]) => (
        <Button
          key={label}
          onClick={() => {
            post(
              "mute",
              (row) =>
                row.muted_until_ms === null
                  ? "Muted until you unmute."
                  : `Muted until ${clock(row.muted_until_ms)}.`,
              {
                for_minutes: minutes,
                ...(reasonOf(reason) === undefined
                  ? {}
                  : { reason: reasonOf(reason) }),
              },
              { what: "unmute", text: "Unmuted." },
            );
          }}
        >
          {label}
        </Button>
      ))}
      <ReasonField value={reason} onInput={setReason} />
    </div>
  );

  const confirm = menu === "ignore" && issue.stream !== null && (
    <div
      id={confirmId}
      class="confirm"
      role="group"
      aria-labelledby={headingId}
    >
      <h3 id={headingId} ref={confirmHeading} tabIndex={-1}>
        Ignore this pattern?
      </h3>
      <p>
        Panoptes stops raising this pattern on {issue.stream.name} and resolves
        this issue. The rule can be removed in{" "}
        <Link href="/tuning/rules">Ignore rules</Link>, under Tuning.
      </p>
      <ReasonField value={reason} onInput={setReason} />
      <div class="actions">
        <Button
          primary
          onClick={() => {
            const name = issue.stream?.name ?? "";
            const why = reasonOf(reason);
            post(
              "ignore",
              () =>
                `This pattern is ignored on ${name} from now on, and the issue is resolved.`,
              why === undefined ? undefined : { reason: why },
            );
          }}
        >
          Ignore the pattern
        </Button>
        <Button quiet onClick={close}>
          Cancel
        </Button>
      </div>
    </div>
  );

  return (
    <div class="issue-actions" onKeyDown={onKeyDown}>
      {/* Each menu comes straight after its button, so that it is next in the
          tab order; it takes a line of its own in the row. */}
      <div class="actions">
        {!resolved && (
          <Button
            icon={<CheckIcon />}
            primary={suggested === "resolve"}
            disabled={props.busy}
            onClick={() => {
              post(
                "resolve",
                () => "Resolved.",
                undefined,
                { what: "reopen", text: "Reopened." },
                true,
              );
            }}
          >
            Resolve
          </Button>
        )}
        {resolved && (
          <Button
            icon={<UndoIcon />}
            disabled={props.busy}
            onClick={() => {
              post("reopen", () => "Reopened.", undefined, {
                what: "resolve",
                text: "Resolved.",
              });
            }}
          >
            Reopen
          </Button>
        )}
        {issue.muted ? (
          <button
            ref={first}
            type="button"
            class="btn"
            aria-disabled={props.busy ? "true" : undefined}
            onClick={() => {
              if (!props.busy) post("unmute", () => "Unmuted.");
            }}
          >
            Unmute
          </button>
        ) : (
          <button
            ref={first}
            type="button"
            class={
              suggested?.startsWith("mute_") === true ? "btn primary" : "btn"
            }
            aria-expanded={menu === "mute" ? "true" : "false"}
            aria-controls={menuId}
            aria-disabled={props.busy ? "true" : undefined}
            onClick={() => {
              if (props.busy) return;
              if (menu === "mute") close();
              else setMenu("mute");
            }}
          >
            <BellOffIcon />
            Mute…
          </button>
        )}
        {muteMenu}
        {ignorable && (
          <button
            ref={ignoreButton}
            type="button"
            class={suggested === "ignore_pattern" ? "btn primary" : "btn"}
            aria-expanded={menu === "ignore" ? "true" : "false"}
            aria-controls={confirmId}
            aria-disabled={props.busy ? "true" : undefined}
            onClick={() => {
              if (props.busy) return;
              if (menu === "ignore") close();
              else setMenu("ignore");
            }}
          >
            <BanIcon />
            Ignore this pattern…
          </button>
        )}
        {confirm}
        {logs !== null && <GoLink href={logs}>Surrounding logs</GoLink>}
      </div>
      <ErrorAlert message={action.error} />
    </div>
  );
}
