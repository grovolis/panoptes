import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { Link } from "../router";
import type { IssueRow } from "./issue";
import { fits, type ListAction, MUTE_DAY } from "./list-actions";
import { MAX_REASON, reasonOf } from "./reason";

// Every length a mute can have; a day is also the button's own.
const MUTES: [string, number | null, string][] = [
  ["1 hour", 60, "an hour"],
  ["1 day", 1440, "a day"],
  ["1 week", 10080, "a week"],
  ["Until I unmute", null, "until you unmute"],
];

// A key's name on its button, where the keys work.
export function Key(props: { shown: boolean; children: string }) {
  // The space before it comes with it, so that a button without its key
  // ends on its last word.
  return props.shown ? (
    <>
      {" "}
      <span class="key" aria-hidden="true">
        {props.children}
      </span>
    </>
  ) : null;
}

// A button that says it is busy rather than going grey and losing the focus.
export function Act(props: {
  children: ComponentChildren;
  onClick: () => void;
  busy?: boolean;
  primary?: boolean;
  quiet?: boolean;
  small?: boolean;
  label?: string;
  keys?: string;
  expanded?: boolean;
  controls?: string;
  title?: string | undefined;
  button?: { current: HTMLButtonElement | null };
}) {
  const names = [
    "iss-btn",
    props.primary === true ? "primary" : "",
    props.quiet === true ? "quiet" : "",
    props.small === true ? "sm" : "",
  ];
  return (
    <button
      ref={props.button}
      type="button"
      class={names.filter(Boolean).join(" ")}
      aria-label={props.label}
      aria-keyshortcuts={props.keys}
      aria-expanded={props.expanded}
      aria-controls={props.controls}
      aria-disabled={props.busy === true ? "true" : undefined}
      title={props.title}
      onClick={() => {
        if (props.busy !== true) props.onClick();
      }}
    >
      {props.children}
    </button>
  );
}

export function ReasonField(props: {
  value: string;
  onInput: (value: string) => void;
}) {
  return (
    <label class="iss-reason">
      <span>Reason (optional)</span>
      <input
        class="iss-field"
        type="text"
        maxLength={MAX_REASON}
        value={props.value}
        onInput={(event) => {
          props.onInput(event.currentTarget.value);
        }}
      />
    </label>
  );
}

export function RulesWhere(props: { many: boolean }) {
  return (
    <>
      {props.many ? "Rules" : "The rule"} can be removed in{" "}
      <Link href="/tuning/rules">Ignore rules</Link>, under Tuning.
    </>
  );
}

// A question asked before anything is sent: an ignore, or an action over a
// whole tab. Escape takes it back and goes no further, so that the pane
// behind it stays open.
export function Ask(props: {
  title: string;
  children: ComponentChildren;
  confirm: string;
  onConfirm: (reason: string | undefined) => void;
  onCancel: () => void;
  // An ignore keeps the owner's reason with its rule.
  reason?: boolean;
  id?: string;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [reason, setReason] = useState("");
  const headingId = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      id={props.id}
      class="iss-ask"
      role="group"
      aria-labelledby={headingId}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        props.onCancel();
      }}
    >
      <h3 id={headingId} ref={heading} tabIndex={-1}>
        {props.title}
      </h3>
      <p>{props.children}</p>
      {props.reason === true && (
        <ReasonField value={reason} onInput={setReason} />
      )}
      <div class="iss-acts">
        <Act
          primary
          onClick={() => {
            props.onConfirm(reasonOf(reason));
          }}
        >
          {props.confirm}
        </Act>
        <Act quiet onClick={props.onCancel}>
          Cancel
        </Act>
      </div>
    </div>
  );
}

// What can be done to one issue: Resolve or Reopen, Mute for a day at once or
// for another length with a reason, Unmute, and Ignore this pattern, which
// asks first. Each menu comes straight after its button, so that it is next
// in the tab order.
export function IssueActs(props: {
  issue: IssueRow;
  busy: boolean;
  // The keys are named on the buttons only where they work.
  keys: boolean;
  onAct: (action: ListAction) => void;
  // The model's suggestion, which fills the button that would take it.
  suggested?: string | null;
  // Counts up each time something else asks for the ignore question.
  askIgnore?: number;
  children?: ComponentChildren;
}) {
  const { issue, busy } = props;
  const [open, setOpen] = useState<"mute" | "ignore" | null>(null);
  const [reason, setReason] = useState("");
  const more = useRef<HTMLButtonElement>(null);
  const ignore = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  // Whichever of Mute and Unmute is shown: the focus rests on it when the
  // button that was pressed has gone.
  const rest = useRef<HTMLButtonElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const sent = useRef<"idle" | "sent" | "running">("idle");
  const menuId = useId();
  const askId = useId();
  const resolved = issue.status === "resolved";
  const ignorable = fits(issue, { kind: "ignore" });
  const suggested = props.suggested ?? null;

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
  }, [open]);

  useEffect(() => {
    if ((props.askIgnore ?? 0) > 0 && !busy && ignorable) setOpen("ignore");
  }, [props.askIgnore]);

  // A request closes whatever was open. Once it has ended, the button that
  // was pressed may have gone, as Mute does once muted. The request counts
  // as ended only after a render that showed it running, since an effect
  // still pending from before the press would otherwise see the page not
  // busy and look for the focus too soon.
  useEffect(() => {
    if (busy) {
      if (sent.current === "sent") sent.current = "running";
      setOpen(null);
      return;
    }
    if (sent.current !== "running") return;
    sent.current = "idle";
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      (rest.current ?? root.current?.querySelector("button"))?.focus();
    }
  }, [busy]);

  function close() {
    const trigger = open === "ignore" ? ignore.current : more.current;
    setOpen(null);
    trigger?.focus();
  }

  function act(action: ListAction) {
    if (busy) return;
    // Only a press from among these buttons has a focus to look after.
    if (root.current?.contains(document.activeElement) === true) {
      sent.current = "sent";
    }
    setOpen(null);
    setReason("");
    props.onAct(action);
  }

  return (
    <div
      ref={root}
      class="iss-acts"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || open === null) return;
        event.preventDefault();
        event.stopPropagation();
        close();
      }}
    >
      {resolved ? (
        <Act
          busy={busy}
          onClick={() => {
            act({ kind: "reopen" });
          }}
        >
          Reopen
        </Act>
      ) : (
        <Act
          primary
          busy={busy}
          onClick={() => {
            act({ kind: "resolve" });
          }}
        >
          Resolve<Key shown={props.keys}>E</Key>
        </Act>
      )}
      {!resolved && issue.muted && (
        <Act
          button={rest}
          busy={busy}
          onClick={() => {
            act({ kind: "unmute" });
          }}
        >
          Unmute
        </Act>
      )}
      {!resolved && !issue.muted && (
        <span class="iss-pair">
          <Act
            button={rest}
            busy={busy}
            primary={suggested === "mute_day"}
            onClick={() => {
              act(MUTE_DAY);
            }}
          >
            Mute for a day<Key shown={props.keys}>M</Key>
          </Act>
          <Act
            button={more}
            busy={busy}
            label="Mute for another length"
            expanded={open === "mute"}
            controls={menuId}
            onClick={() => {
              if (open === "mute") close();
              else setOpen("mute");
            }}
          >
            <span class="iss-caret" aria-hidden="true" />
          </Act>
        </span>
      )}
      {open === "mute" && (
        <div
          id={menuId}
          ref={menu}
          class="iss-menu"
          role="group"
          aria-label="Mute for"
        >
          <div class="iss-acts">
            {MUTES.map(([label, minutes, words]) => (
              <Act
                key={label}
                small
                onClick={() => {
                  const why = reasonOf(reason);
                  act({
                    kind: "mute",
                    minutes,
                    label: words,
                    ...(why === undefined ? {} : { reason: why }),
                  });
                }}
              >
                {label}
              </Act>
            ))}
          </div>
          <ReasonField value={reason} onInput={setReason} />
        </div>
      )}
      {ignorable && (
        <Act
          button={ignore}
          busy={busy}
          primary={suggested === "ignore_pattern"}
          expanded={open === "ignore"}
          controls={askId}
          onClick={() => {
            if (open === "ignore") close();
            else setOpen("ignore");
          }}
        >
          Ignore this pattern…
        </Act>
      )}
      {open === "ignore" && (
        <Ask
          id={askId}
          title="Ignore this pattern?"
          confirm="Ignore the pattern"
          reason
          onConfirm={(why) => {
            act({
              kind: "ignore",
              ...(why === undefined ? {} : { reason: why }),
            });
          }}
          onCancel={close}
        >
          {`Panoptes stops raising this pattern on ${issue.stream?.name ?? ""} and resolves this issue. `}
          <RulesWhere many={false} />
        </Ask>
      )}
      {props.children}
    </div>
  );
}
