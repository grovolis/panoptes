import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { Link } from "../router";
import { MoreToIt } from "./evidence";
import { type GroupScope, ignoreWords, muteWords, resolveWords } from "./group";
import type { IssueRow } from "./issue";
import { fits, type ListAction, MUTE_DAY } from "./list-actions";
import { MoreIcon } from "../icons";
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
  // Holds only an icon, which its label names.
  round?: boolean;
  label?: string;
  keys?: string;
  expanded?: boolean;
  controls?: string;
  title?: string | undefined;
  button?: { current: HTMLButtonElement | null };
}) {
  const names = [
    props.round === true ? "round" : "btn",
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

// A phone, where a pane covers the screen and its actions float at its foot.
const PHONE = "(max-width: 820px)";

// What can be done to one issue: Resolve or Reopen, Mute for a day at once or
// Unmute, and More, which holds what is used less often: a mute of another
// length with a reason, a check now, Ignore this pattern, which asks first,
// and Watch this. What one of those opens comes straight after them, so that
// it is next in the tab order.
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
  // Outside a pane, where the foot of a phone's screen is the navigation's.
  inPlace?: boolean;
  // One issue alone unless said.
  scope?: ActScope;
  // Told once a watch is made from the issue, which may have raised it.
  onWatched?: () => void;
  // Asks the hub to read every host now, where the page can say what it
  // finds of the issue, and what it found.
  onCheck?: () => void;
  checking?: boolean;
  checked?: string | null;
  // Told once the model was asked about the issue from here.
  onAsked?: () => void;
}) {
  const { issue, busy } = props;
  const scope = props.scope ?? { kind: "alone" };
  const group = scope.kind === "group" ? scope : null;
  const one = scope.kind === "one";
  const [more, setMore] = useState(false);
  const [open, setOpen] = useState<"mute" | "ignore" | "watch" | null>(null);
  const [reason, setReason] = useState("");
  const [why, setWhy] = useState("");
  const moreButton = useRef<HTMLButtonElement>(null);
  const lengths = useRef<HTMLButtonElement>(null);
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
  const moreId = useId();
  const menuId = useId();
  const askId = useId();
  const watchId = useId();
  const resolved = group === null && issue.status === "resolved";
  const ignorable =
    group === null ? fits(issue, { kind: "ignore" }) : group.ignorable > 0;
  const muted = group === null ? issue.muted : group.muted;
  const suggested = props.suggested ?? null;
  const phone = useMedia(PHONE) && props.inPlace !== true;
  // A muted group of observations has none of them.
  const hasRarer =
    group === null || !muted || ignorable || props.onCheck !== undefined;

  function shut() {
    setOpen(null);
    setMore(false);
  }

  useEffect(() => {
    if (open === "mute") menu.current?.querySelector("button")?.focus();
  }, [open]);

  useEffect(() => {
    if ((props.askIgnore ?? 0) > 0 && !busy && ignorable) {
      setMore(true);
      setOpen("ignore");
    }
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
      shut();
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

  // What is open closes first, and then what More holds.
  function close() {
    const trigger =
      open === "ignore"
        ? ignore.current
        : open === "watch"
          ? watchButton.current
          : open === "mute"
            ? lengths.current
            : moreButton.current;
    if (open === null) setMore(false);
    else setOpen(null);
    trigger?.focus();
  }

  function toggle(what: "mute" | "ignore" | "watch") {
    if (open === what) close();
    else setOpen(what);
  }

  function act(action: ListAction) {
    if (busy) return;
    // Only a press from among these buttons has a focus to look after.
    if (root.current?.contains(document.activeElement) === true) {
      sent.current = "sent";
      pressedOn.current = issue;
    }
    shut();
    setReason("");
    setWhy("");
    props.onAct(action);
  }

  const rarer = (
    <div class="iss-acts">
      {!resolved && !muted && (
        <Act
          button={lengths}
          busy={busy}
          expanded={open === "mute"}
          controls={menuId}
          onClick={() => {
            toggle("mute");
          }}
        >
          Mute for another length…
        </Act>
      )}
      {props.onCheck !== undefined && (
        <Act busy={props.checking === true} onClick={props.onCheck}>
          {props.checking === true ? "Checking…" : "Check now"}
        </Act>
      )}
      {ignorable && (
        <Act
          button={ignore}
          busy={busy}
          primary={suggested === "ignore_pattern"}
          expanded={open === "ignore"}
          controls={askId}
          onClick={() => {
            toggle("ignore");
          }}
        >
          {group === null ? "Ignore this pattern…" : ignoreWords(group)}
        </Act>
      )}
      {group === null && (
        <Act
          button={watchButton}
          busy={busy}
          expanded={open === "watch"}
          controls={watchId}
          onClick={() => {
            toggle("watch");
          }}
        >
          Watch this…
        </Act>
      )}
    </div>
  );

  return (
    <div
      ref={root}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !more) return;
        event.preventDefault();
        event.stopPropagation();
        close();
      }}
    >
      <div
        class={phone ? "actionbar glass" : "iss-acts"}
        role="group"
        aria-label="Actions"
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
        )}
        {hasRarer && (
          <Act
            round
            button={moreButton}
            label="More actions"
            expanded={more}
            controls={moreId}
            onClick={() => {
              if (more) shut();
              else setMore(true);
            }}
          >
            <MoreIcon />
          </Act>
        )}
      </div>
      {more && hasRarer && (
        <div
          id={moreId}
          class="iss-rarer"
          role="group"
          aria-label="More actions"
        >
          {rarer}
          {/* On a phone what a check found is said at the pane's top, which
              may be out of view from here. */}
          {phone && props.checked != null && props.checked !== "" && (
            <p class="iss-w" aria-hidden="true">
              {props.checked}
            </p>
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
          {open === "watch" && (
            <WatchPanel
              id={watchId}
              issue={issue}
              onCancel={close}
              onDone={() => {
                shut();
                moreButton.current?.focus();
                props.onWatched?.();
              }}
            />
          )}
        </div>
      )}
    </div>
  );
}
