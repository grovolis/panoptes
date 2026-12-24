import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { Link } from "../router";
import { MoreToIt } from "./evidence";
import { type GroupScope, ignoreWords, muteWords, resolveWords } from "./group";
import type { IssueRow } from "./issue";
import { fits, type ListAction, MUTE_DAY } from "./list-actions";
import { useMedia } from "../media";
import { Seg } from "../ui";
import { MAX_REASON, reasonOf } from "./reason";
import { WatchPanel } from "./watch";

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
        class="input"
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

// Why, at one tap: kept with the action beside any words. The last two say
// the alert was right and is being dealt with, which Panoptes then does not
// count as noise.
export const WHYS: [string, string][] = [
  ["expected", "Expected"],
  ["noise", "Noise"],
  ["will_fix", "I know, will fix"],
  ["not_mine", "Not mine to fix"],
];

// The same, as the history says them back.
export const WHY_SAID: Record<string, string> = {
  expected: "You said it was expected.",
  noise: "You said it is noise.",
  will_fix: "You said you know, and will fix it.",
  not_mine: "You said it is not yours to fix.",
};

export function WhyField(props: {
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div class="iss-reason">
      <span>Why (optional)</span>
      <Seg
        label="Why"
        value={props.value}
        options={WHYS}
        again
        onChange={(value) => {
          // A second press takes the choice back.
          props.onChange(value === props.value ? "" : value);
        }}
      />
    </div>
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
  onConfirm: (reason: string | undefined, why?: string) => void;
  onCancel: () => void;
  // An ignore keeps the owner's reason with its rule.
  reason?: boolean;
  // What Panoptes knows that bears on the answer.
  more?: ComponentChildren;
  id?: string;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [reason, setReason] = useState("");
  const [why, setWhy] = useState("");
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
      {props.more}
      {props.reason === true && (
        <>
          <WhyField value={why} onChange={setWhy} />
          <ReasonField value={reason} onInput={setReason} />
        </>
      )}
      <div class="iss-acts">
        <Act
          primary
          onClick={() => {
            props.onConfirm(reasonOf(reason), why === "" ? undefined : why);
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

// Whom the buttons act on: one issue alone, one issue of a group, which they
// call "this one", or the open issues of a group, which they count.
export type ActScope = { kind: "alone" } | { kind: "one" } | GroupScope;

// A phone, where the buttons used less often would push the assessment down.
const PHONE = "(max-width: 600px)";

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
  // One issue alone unless said.
  scope?: ActScope;
  // Told once a watch is made from the issue, which may have raised it.
  onWatched?: () => void;
  // Asks the hub to read every host now, where the page can say what it
  // finds of the issue.
  onCheck?: () => void;
  checking?: boolean;
  // Told once the model was asked about the issue from here.
  onAsked?: () => void;
  children?: ComponentChildren;
}) {
  const { issue, busy } = props;
  const scope = props.scope ?? { kind: "alone" };
  const group = scope.kind === "group" ? scope : null;
  const one = scope.kind === "one";
  const [open, setOpen] = useState<"mute" | "ignore" | "watch" | null>(null);
  const [reason, setReason] = useState("");
  const [why, setWhy] = useState("");
  const more = useRef<HTMLButtonElement>(null);
  const ignore = useRef<HTMLButtonElement>(null);
  const watchButton = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  // Whichever of Mute and Unmute is shown: the focus rests on it when the
  // button that was pressed has gone.
  const rest = useRef<HTMLButtonElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const sent = useRef<"idle" | "sent" | "running">("idle");
  // The issue as it was drawn when a button was pressed: an action is drawn
  // at once, so a new one is the press's outcome.
  const pressedOn = useRef(issue);
  const menuId = useId();
  const askId = useId();
  const watchId = useId();
  const resolved = group === null && issue.status === "resolved";
  const ignorable =
    group === null ? fits(issue, { kind: "ignore" }) : group.ignorable > 0;
  const muted = group === null ? issue.muted : group.muted;
  const suggested = props.suggested ?? null;
  // Ignore and Watch behind one button until it is pressed. Only where there
  // are both, since one button behind another saves nothing, and never where
  // the model suggests the ignore.
  const phone = useMedia(PHONE);
  const [unfolded, setUnfolded] = useState(false);
  const folded =
    phone &&
    !unfolded &&
    group === null &&
    ignorable &&
    suggested !== "ignore_pattern";

  // The button that was pressed has gone.
  useEffect(() => {
    if (unfolded) ignore.current?.focus();
  }, [unfolded]);

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
  }, [open]);

  useEffect(() => {
    if ((props.askIgnore ?? 0) > 0 && !busy && ignorable) setOpen("ignore");
  }, [props.askIgnore]);

  // A request closes whatever was open. Once the issue is drawn as the
  // action left it, or work under the page's lock has ended, the button that
  // was pressed may have gone, as Mute does once muted. Work counts as ended
  // only after a render that showed it running, since an effect still
  // pending from before the press would otherwise see the page not busy and
  // look for the focus too soon.
  useEffect(() => {
    if (busy) {
      if (sent.current === "sent") sent.current = "running";
      setOpen(null);
      return;
    }
    if (sent.current === "idle") return;
    if (sent.current === "sent" && issue === pressedOn.current) return;
    sent.current = "idle";
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      (rest.current ?? root.current?.querySelector("button"))?.focus();
    }
  }, [busy, issue]);

  function close() {
    const trigger =
      open === "ignore"
        ? ignore.current
        : open === "watch"
          ? watchButton.current
          : more.current;
    setOpen(null);
    trigger?.focus();
  }

  function act(action: ListAction) {
    if (busy) return;
    // Only a press from among these buttons has a focus to look after.
    if (root.current?.contains(document.activeElement) === true) {
      sent.current = "sent";
      pressedOn.current = issue;
    }
    setOpen(null);
    setReason("");
    setWhy("");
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
          {group !== null
            ? resolveWords(group)
            : one
              ? "Resolve this one"
              : "Resolve"}
          <Key shown={props.keys}>E</Key>
        </Act>
      )}
      {!resolved && muted && (
        <Act
          button={rest}
          busy={busy}
          onClick={() => {
            act({ kind: "unmute" });
          }}
        >
          {group === null ? "Unmute" : "Unmute all"}
        </Act>
      )}
      {!resolved && !muted && (
        <span class="iss-pair">
          <Act
            button={rest}
            busy={busy}
            primary={suggested === "mute_day"}
            onClick={() => {
              act(MUTE_DAY);
            }}
          >
            {group !== null
              ? muteWords(group)
              : one
                ? "Mute this one for a day"
                : "Mute for a day"}
            <Key shown={props.keys}>M</Key>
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
                  const said = reasonOf(reason);
                  act({
                    kind: "mute",
                    minutes,
                    label: words,
                    ...(said === undefined ? {} : { reason: said }),
                    ...(why === "" ? {} : { why }),
                  });
                }}
              >
                {label}
              </Act>
            ))}
          </div>
          <WhyField value={why} onChange={setWhy} />
          <ReasonField value={reason} onInput={setReason} />
        </div>
      )}
      {props.onCheck !== undefined && (
        <Act busy={props.checking === true} onClick={props.onCheck}>
          {props.checking === true ? "Checking…" : "Check now"}
        </Act>
      )}
      {folded && (
        <Act
          busy={busy}
          onClick={() => {
            setUnfolded(true);
          }}
        >
          More…
        </Act>
      )}
      {ignorable && !folded && (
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
          {group === null ? "Ignore this pattern…" : ignoreWords(group)}
        </Act>
      )}
      {open === "ignore" && (
        <Ask
          id={askId}
          title={
            group !== null && group.ignorable > 1
              ? "Ignore these patterns?"
              : "Ignore this pattern?"
          }
          confirm={
            group !== null && group.ignorable > 1
              ? "Ignore the patterns"
              : "Ignore the pattern"
          }
          reason
          more={
            <MoreToIt
              issues={group === null ? [issue.id] : group.ignores}
              {...(props.onAsked === undefined
                ? {}
                : { onAsked: props.onAsked })}
            />
          }
          onConfirm={(said, tapped) => {
            act({
              kind: "ignore",
              ...(said === undefined ? {} : { reason: said }),
              ...(tapped === undefined ? {} : { why: tapped }),
            });
          }}
          onCancel={close}
        >
          {group !== null
            ? group.ignorable > 1
              ? "Panoptes stops raising each pattern on its service and resolves its issue. "
              : "Panoptes stops raising the group's one log pattern on its service and resolves its issue. "
            : `Panoptes stops raising this pattern on ${issue.stream?.name ?? ""} and resolves this issue. `}
          <RulesWhere many={false} />
        </Ask>
      )}
      {group === null && !folded && (
        <Act
          button={watchButton}
          busy={busy}
          expanded={open === "watch"}
          controls={watchId}
          onClick={() => {
            if (open === "watch") close();
            else setOpen("watch");
          }}
        >
          Watch this…
        </Act>
      )}
      {open === "watch" && (
        <WatchPanel
          id={watchId}
          issue={issue}
          onCancel={close}
          onDone={() => {
            close();
            props.onWatched?.();
          }}
        />
      )}
      {props.children}
    </div>
  );
}
