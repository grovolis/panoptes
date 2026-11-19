import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock } from "../format";
import { Link } from "../router";
import { Button, ErrorAlert, useAction } from "../ui";
import type { IssueDetail, IssueRow, Pin } from "./issue";

const PINS: [string, string][] = [
  ["", "As assessed"],
  ["alert", "Always alert"],
  ["digest", "Digest only"],
  ["ignore", "Ignore"],
];

const MUTES: [string, number | null][] = [
  ["1 hour", 60],
  ["1 day", 1440],
  ["1 week", 10080],
  ["Until I unmute", null],
];

// Five minutes either side of the newest sample.
const AROUND_MS = 5 * 60_000;

export function pinned(pin: Pin | null): string {
  if (pin === null) return "Pin removed.";
  const label = (PINS.find(([value]) => value === pin) ?? ["", pin])[1];
  return `Pinned to ${label.charAt(0).toLowerCase()}${label.slice(1)}.`;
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
  onChange: (pin: Pin | null) => void;
}) {
  const id = useId();
  const hintId = useId();
  return (
    <div class="field pin">
      <label for={id}>{props.label}</label>
      <select
        id={id}
        class="input"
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
      </select>
      {props.hint !== undefined && (
        <p id={hintId} class="hint">
          {props.hint}
        </p>
      )}
    </div>
  );
}

// The issue's own actions are equals, so none of them is filled.
export function Actions(props: {
  issue: IssueDetail;
  onStart: () => void;
  onDone: (row: IssueRow, text: string) => void;
}) {
  const { issue } = props;
  const action = useAction();
  const [menu, setMenu] = useState<"mute" | "ignore" | null>(null);
  // The first button of the row is always there, as Mute… or Unmute, so the
  // focus can rest on it when the control that had it goes away.
  const first = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
  const firstChoice = useRef<HTMLDivElement>(null);
  const confirmHeading = useRef<HTMLHeadingElement>(null);
  const settled = useRef(false);
  const menuId = useId();
  const confirmId = useId();
  const headingId = useId();
  const path = `/api/issues/${String(issue.id)}`;
  const logs = surrounding(issue);
  const resolved = issue.status === "resolved";
  const ignorable = issue.kind === "log" && issue.stream !== null && !resolved;

  useEffect(() => {
    if (menu === "mute") {
      firstChoice.current?.querySelector<HTMLElement>("button")?.focus();
    } else if (menu === "ignore") {
      confirmHeading.current?.focus();
    }
  }, [menu]);

  // After an action the button that was pressed may have gone (a menu item,
  // Mute… turned into Unmute, Mark resolved once resolved).
  useEffect(() => {
    if (action.busy || !settled.current) return;
    settled.current = false;
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      first.current?.focus();
    }
  });

  function close() {
    const trigger = menu === "ignore" ? ignoreButton.current : first.current;
    setMenu(null);
    trigger?.focus();
  }

  function post(what: string, text: (row: IssueRow) => string, body?: unknown) {
    if (menu !== null) close();
    props.onStart();
    settled.current = true;
    void action.run(async () => {
      const row = await api<IssueRow>("POST", `${path}/${what}`, body);
      props.onDone(row, text(row));
    });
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
              { for_minutes: minutes },
            );
          }}
        >
          {label}
        </Button>
      ))}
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
        <Link href="/ignore-rules">Ignore rules</Link>.
      </p>
      <div class="actions">
        <Button
          primary
          onClick={() => {
            const name = issue.stream?.name ?? "";
            post(
              "ignore",
              () =>
                `This pattern is ignored on ${name} from now on, and the issue is resolved.`,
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
        {issue.muted ? (
          <button
            ref={first}
            type="button"
            class="btn"
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (!action.busy) post("unmute", () => "Unmuted.");
            }}
          >
            Unmute
          </button>
        ) : (
          <button
            ref={first}
            type="button"
            class="btn"
            aria-expanded={menu === "mute" ? "true" : "false"}
            aria-controls={menuId}
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (action.busy) return;
              if (menu === "mute") close();
              else setMenu("mute");
            }}
          >
            Mute…
          </button>
        )}
        {muteMenu}
        {ignorable && (
          <button
            ref={ignoreButton}
            type="button"
            class="btn"
            aria-expanded={menu === "ignore" ? "true" : "false"}
            aria-controls={confirmId}
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (action.busy) return;
              if (menu === "ignore") close();
              else setMenu("ignore");
            }}
          >
            Ignore this pattern
          </button>
        )}
        {confirm}
        {!resolved && (
          <Button
            disabled={action.busy}
            onClick={() => {
              post("resolve", () => "Marked resolved.");
            }}
          >
            Mark resolved
          </Button>
        )}
        {logs !== null && (
          <Link href={logs} class="issue-logs">
            Surrounding logs
          </Link>
        )}
      </div>
      <ErrorAlert message={action.error} />
    </div>
  );
}
