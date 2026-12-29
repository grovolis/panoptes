import type { ComponentChildren } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "preact/hooks";

import { api, ApiError } from "../api";
import { type BarMark, Strip, type StripCell } from "../charts";
import { clock, count, dateOf, lasting, plural, rate, times } from "../format";
import {
  AskIcon,
  BellIcon,
  ClockIcon,
  ContainerIcon,
  LogsIcon,
  PreviousIcon,
} from "../icons";
import { afterWords, maintenanceHref } from "../maintenance";
import { ModelLine } from "../model-status";
import { Pane } from "../pane";
import { useTogether } from "../together";
import { Link } from "../router";
import { statusWord } from "../states";
import { useToast } from "../toast";
import { Select } from "../fields";
import { Chip, messageOf, State } from "../ui";
import { Act, IssueActs, Key, WHY_SAID } from "./acts";
import { useCheck } from "./check";
import { conversationPath, type Subject } from "./conversation";
import { ConversationPart, type DrawOffer } from "./conversation-part";
import { PinQuestion, quieter } from "./evidence";
import { FixPart, LastFix } from "./fix";
import { doneWords, type Group } from "./group";
import { HoldLine } from "./hold";
import { hoursByDay, hoursSince } from "./hours";
import {
  type Assessment,
  type Before,
  canAssess,
  type Change,
  type EarlierTime,
  type Happening,
  type IssueDetail,
  type IssueRow,
  LEVELS,
  linesOf,
  type Pin,
  Redacted,
  type Episodes,
  type KeptWindow,
  type LinkedChange,
  type Sample,
  severityWord,
} from "./issue";
import { KeptWindows } from "./kept-lines";
import { IssueLink } from "./issue-link";
import { kindText } from "./kinds";
import { drawnOver } from "./pending";
import { landed, share, useShared } from "./shared";
import { type ListAction, MUTE_DAY, suggestionOf } from "./list-actions";
import { CAUSE_WORDS, shownMembers, type Story, storyWhy } from "./stories";
import {
  dayCells,
  dayClock,
  dayWords,
  hhmm,
  issueName,
  placeOf,
  stateOf,
  tabOf,
} from "./words";

const H = 3_600_000;
// Five minutes either side of the newest sample.
const AROUND_MS = 5 * 60_000;
// Lines are logged a little before a pass sees them; only a longer gap is
// worth saying, as when the first pass reads a backlog.
const LOGGED_EARLIER_MS = 5 * 60_000;
// How many related issues are listed before the link to the rest.
const RELATED_SHOWN = 5;
// As many marks as the chart has room to name.
const MAX_MARKS = 4;
const MONTH = 30;

const PINS: [string, string][] = [
  ["", "As assessed"],
  ["alert", "Always alert"],
  ["digest", "Digest only"],
  ["ignore", "Noise"],
];

// A pin by the name its severity choice gives it.
export function pinName(pin: string): string {
  return (PINS.find(([value]) => value === pin) ?? ["", pin])[1];
}

const SUGGESTED_PIN_NOTE =
  "Set from a suggestion you accepted. It applies to log issues only: container and host problems keep their own severity.";

const TRIAL_PIN_NOTE =
  "Set by Panoptes on trial: it applies to log issues only, lets go of one that gets worse, and is taken back if the service does. You can keep or undo it under Tuning.";

const AGENT_NOTE =
  "Holds this issue's host and container names and sample log lines. It leaves Panoptes only when you paste it somewhere.";

const CANNOT_COPY =
  "This page cannot copy. Select the text and copy it yourself.";

function pinned(pin: Pin | null): string {
  return pin === null ? "Pin removed." : `Pinned to ${pinName(pin)}.`;
}

function mutedWord(issue: IssueRow): string {
  return issue.muted_until_ms === null
    ? "Muted until you unmute"
    : `Muted until ${clock(issue.muted_until_ms)}`;
}

// The name the owner gave the token an assistant used, kept with the event,
// since the token itself may since have been deleted.
function grantName(event: Happening): string {
  const { name } = event.detail;
  return typeof name === "string" && name !== "" ? name : "an assistant";
}

function happened(event: Happening): string {
  switch (event.type) {
    case "created":
      return "First seen";
    case "escalated":
      return "Got worse";
    case "resolved":
      return event.detail.by === "owner" ? "Marked resolved" : "Resolved";
    case "returned":
      return "Came back";
    case "flapping":
      return "Keeps coming back";
    case "pinned":
      return typeof event.detail.pin === "string"
        ? `Pinned to ${pinName(event.detail.pin)}`
        : "Unpinned";
    case "ignored":
      return "Pattern ignored";
    case "muted":
      return typeof event.detail.until_ms !== "number" ||
        event.detail.until_ms >= Number.MAX_SAFE_INTEGER
        ? "Muted until you unmute"
        : `Muted until ${clock(event.detail.until_ms)}`;
    case "unmuted":
      return "Unmuted";
    case "noted":
      return `Noted through ${grantName(event)}`;
    case "acknowledged":
      return `Acknowledged through ${grantName(event)}`;
    default: {
      const words = event.type.replace(/_/g, " ");
      return words.charAt(0).toUpperCase() + words.slice(1);
    }
  }
}

const CHANGES: Record<string, string> = {
  created: "Started as a new container",
  image_changed: "Image changed",
  checkpoint_reset: "Log read again from its last event",
  updated: "Updated",
};

// What a change says of itself: an update names the versions it moved
// between, which are the source's own text and shown as text.
function changeWords(change: Change): string {
  const { from, to } = change.detail;
  if (
    change.kind === "updated" &&
    typeof from === "string" &&
    typeof to === "string" &&
    from !== "" &&
    to !== ""
  ) {
    return `Updated from ${from} to ${to}`;
  }
  return CHANGES[change.kind] ?? change.kind;
}

// The same in the word or two a mark on the chart has room for.
const CHANGE_MARKS: Record<string, string> = {
  created: "New container",
  image_changed: "Image changed",
  checkpoint_reset: "Log read again",
  updated: "Updated",
};

// What the owner did, as a mark names it.
const OWNER_MARKS: Record<string, string> = {
  muted: "Muted",
  unmuted: "Unmuted",
  pinned: "Severity set",
  ignored: "Ignored",
};

// What happened in the chart's hours: changes to the stream, the alert, and
// what the owner did, the latest few where there are many.
export function marksOf(issue: IssueDetail): BarMark[] {
  const first = issue.hours[0]?.hour_ms;
  if (first === undefined) return [];
  const found: { at_ms: number; words: string }[] = [];
  for (const change of issue.changes) {
    found.push({
      at_ms: change.at_ms,
      words: CHANGE_MARKS[change.kind] ?? "Changed",
    });
  }
  const alerts = issue.events.filter((event) => event.type === "alert_sent");
  for (const event of alerts) {
    found.push({ at_ms: event.at_ms, words: "Alert sent" });
  }
  if (alerts.length === 0 && issue.alert_sent_ms !== null) {
    found.push({ at_ms: issue.alert_sent_ms, words: "Alert sent" });
  }
  for (const event of issue.events) {
    const owner =
      event.type === "resolved" && event.detail.by === "owner"
        ? "Resolved"
        : OWNER_MARKS[event.type];
    if (owner !== undefined) found.push({ at_ms: event.at_ms, words: owner });
  }
  const end = first + issue.hours.length * H;
  return found
    .filter((mark) => mark.at_ms >= first && mark.at_ms < end)
    .sort((a, b) => a.at_ms - b.at_ms)
    .slice(-MAX_MARKS)
    .map((mark) => ({
      at: Math.floor((mark.at_ms - first) / H),
      words: mark.words,
    }));
}

// A part of a verdict the model left out or left blank says nothing.
function said(part: string | null): part is string {
  return part !== null && part.trim() !== "";
}

function when(at: number | null): string {
  return at === null ? "" : ` ${clock(at)}.`;
}

// What the model's request held beyond the problem itself, as it was then.
function givenWords(verdict: Assessment): string {
  const given = verdict.given ?? null;
  if (given === null) return "";
  return [
    given.episodes > 0 ? plural(given.episodes, "earlier time") : "",
    given.facts > 0 ? plural(given.facts, "fact") : "",
  ]
    .filter((words) => words !== "")
    .join(" and ");
}

// Who decided the verdict and when, then any note the hub kept with it.
function provenance(verdict: Assessment): string[] {
  const { note } = verdict;
  const lines: string[] = [];
  switch (verdict.by) {
    case "model": {
      const at = verdict.at_ms === null ? "" : ` ${clock(verdict.at_ms)}`;
      const given = givenWords(verdict);
      lines.push(
        `Assessed by ${verdict.model ?? "the model"}${at}${given === "" ? "" : `, with ${given} to go by`}.`,
      );
      break;
    }
    case "template":
      lines.push(
        `Written by Panoptes from a fixed template, since the model was not asked.${when(verdict.at_ms)}`,
      );
      break;
    case "rule":
      lines.push(
        note === null ? "Decided by a rule." : `Decided by a rule. ${note}`,
      );
      return lines;
    case "owner":
      lines.push(`Decided by your pin.${when(verdict.at_ms)}`);
      break;
    // The model said the same twice in a row, so its last verdict stood without asking; the
    // hub's note says what this line already does.
    case "reused":
      lines.push(
        `As ${verdict.model ?? "the model"} judged it the last two times.${when(verdict.at_ms)}`,
      );
      return lines;
    case "fallback":
      lines.push(
        note ?? "The assessment failed, so this was put in the digest.",
      );
      return lines;
  }
  if (note !== null) lines.push(note);
  return lines;
}

function Section(props: {
  title: string;
  // A fact about the section, beside its heading.
  aside?: ComponentChildren;
  children: ComponentChildren;
}) {
  const id = useId();
  return (
    <section aria-labelledby={id}>
      <div class="iss-h">
        <h3 id={id}>{props.title}</h3>
        {props.aside !== undefined && <span>{props.aside}</span>}
      </div>
      {props.children}
    </section>
  );
}

function Refusal(props: { message: string | null }) {
  if (props.message === null) return null;
  return (
    <p role="alert" class="iss-error">
      {props.message}
    </p>
  );
}

// Since when, and how often. A row has no first logged line, which its
// issue's read then adds. An observation's count is of the times it began,
// never of the passes that found it.
function seenFacts(
  issue: IssueRow & { first_logged_ms?: number | null },
): [string, string] {
  const logged = issue.first_logged_ms ?? null;
  const first =
    issue.kind !== "observation" &&
    logged !== null &&
    logged < issue.first_seen_ms - LOGGED_EARLIER_MS
      ? `First logged ${clock(logged)}`
      : `First seen ${clock(issue.first_seen_ms)}`;
  return [
    first,
    issue.kind === "observation"
      ? `${plural(issue.count, "episode")} in all`
      : issue.count === 1
        ? "Seen once"
        : `${count(issue.count)} times since`,
  ];
}

type Fact = { words: string; icon?: ComponentChildren };

// The issue's state and what else is true of it, each a short fact.
function Facts(props: { issue: IssueRow }) {
  const { issue } = props;
  const [kind, word] = stateOf(issue);
  const [first, often] = seenFacts(issue);
  const words = (
    said: string | false | null,
    icon?: ComponentChildren,
  ): Fact[] => (said === false || said === null ? [] : [{ words: said, icon }]);
  const facts = [
    ...words(kindText(issue)),
    ...words(first, <ClockIcon />),
    ...words(often),
    ...words(issue.hard_rule && kind !== "serious" && "Serious"),
    ...words(issue.muted && mutedWord(issue)),
    ...words(issue.pin !== null && `Pinned to ${pinName(issue.pin)}`),
    ...words(issue.flapping && "Keeps coming back"),
    ...words(
      issue.alert_sent_ms !== null &&
        `Alert sent ${clock(issue.alert_sent_ms)}`,
      <BellIcon />,
    ),
    ...words(issue.baseline && "There when Panoptes started"),
  ];
  return (
    <ul class="iss-facts">
      <li>
        <Chip
          tone={
            kind === "needs" ? "amber" : kind === "serious" ? "red" : undefined
          }
        >
          <State kind={kind}>{word}</State>
        </Chip>
      </li>
      {facts.map((fact) => (
        <li key={fact.words}>
          <Chip>
            {fact.icon}
            {fact.words}
          </Chip>
        </li>
      ))}
    </ul>
  );
}

// What the pane's emblem holds: the mark of what needs the owner, on its
// amber, or of what is serious, on its red, and otherwise what the issue is
// of, a log or the thing itself.
export function emblemOf(issue: IssueRow): {
  emblem: ComponentChildren;
  emblemTone?: "amber" | "red";
} {
  const [kind] = stateOf(issue);
  if (kind === "needs" || kind === "serious") {
    return {
      emblem: <State kind={kind} />,
      emblemTone: kind === "serious" ? "red" : "amber",
    };
  }
  return { emblem: issue.kind === "log" ? <LogsIcon /> : <ContainerIcon /> };
}

// How often an observation began in a period and how long it held, so that
// one that keeps coming back is told from one that stays.
function episodeWords(found: Episodes): string {
  if (found.times === 0 && found.held_ms === 0) return "None";
  const began =
    found.times === 0 ? "Began before" : plural(found.times, "time");
  const words = [
    began,
    `the longest ${lasting(0, found.longest_ms)}`,
    `${lasting(0, found.held_ms)} in all`,
  ];
  if (found.ongoing) words.push("going on now");
  return words.join(", ");
}

// The places of the sections the issue's read fills, as tall as they mostly
// are, so that the pane does not move as it lands.
function Waiting() {
  return (
    <>
      <p role="status" class="sr">
        Reading the issue.
      </p>
      <div class="iss-wait iss-wait-assessment" aria-hidden="true" />
      <div class="iss-wait iss-wait-activity" aria-hidden="true" />
      <div class="iss-wait iss-wait-lines" aria-hidden="true" />
    </>
  );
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

function Copy(props: {
  text: string;
  label: string;
  copied: string;
  quiet?: boolean;
}) {
  const toast = useToast();
  return (
    <Act
      small
      quiet={props.quiet}
      onClick={() => {
        // No clipboard on a page served over plain HTTP from another machine.
        navigator.clipboard.writeText(props.text).then(
          () => {
            toast(props.copied);
          },
          () => {
            toast(CANNOT_COPY);
          },
        );
      }}
    >
      {props.label}
    </Act>
  );
}

// The story an issue is part of: its words, why its issues belong together,
// and each of them, which opens that one.
function Together(props: {
  issue: IssueDetail;
  story: Story;
  now: number;
  busy: boolean;
  hrefOf: (id: number) => string;
  onAct: (issues: IssueRow[], action: ListAction) => void;
  onAsk: () => void;
}) {
  const { story, now } = props;
  const found = shownMembers(story).flatMap((member) =>
    member.issue === null ? [] : [member.issue],
  );
  // The member to look at first leads, with why.
  const lead = found.find((m) => m.id === story.cause_issue_id) ?? null;
  const members =
    lead === null ? found : [lead, ...found.filter((m) => m !== lead)];
  const names = Object.fromEntries(members.map((m) => [m.id, issueName(m)]));
  const why = storyWhy(story, names, now);
  return (
    <Section title="Began together">
      <p>
        <b>{story.title}.</b> {why !== "" && <span class="iss-w">{why}</span>}
      </p>
      <ul class="iss-members">
        {members.map((member) => {
          const [kind, word] = stateOf(member);
          const needs = tabOf(member) === "needs";
          return (
            <li
              key={member.id}
              class={
                kind === "serious" ? "serious" : needs ? "needs" : undefined
              }
            >
              <State kind={kind} />
              <IssueLink
                id={member.id}
                href={props.hrefOf(member.id)}
                current={member.id === props.issue.id}
              >
                <span class="iss-t">{issueName(member)}</span>
                <span class="iss-w">
                  {`${placeOf(member)}, since ${dayClock(member.first_seen_ms, now)}`}
                </span>
              </IssueLink>
              <Strip
                thin
                cells={dayCells(
                  {
                    last_day: member.last_day ?? [],
                    present: member.present ?? null,
                    baseline_per_hour: member.baseline_per_hour ?? null,
                  },
                  now,
                  // Amber for as long as it was seen, while it needs the
                  // owner.
                  needs ? 0 : null,
                ).slice(12)}
                label={`${issueName(member)}, last 12 hours`}
              />
              {kind === "serious" ? (
                <Chip tone="red">{word}</Chip>
              ) : (
                <Chip tone={needs ? "amber" : undefined}>
                  {needs ? "Needs you" : word}
                </Chip>
              )}
              {member === lead && story.cause_by && (
                <p class="iss-w">{CAUSE_WORDS[story.cause_by]}</p>
              )}
            </li>
          );
        })}
      </ul>
      {members.length > 1 && (
        <div class="iss-acts">
          <Act
            small
            busy={props.busy}
            onClick={() => {
              props.onAct(members, { kind: "resolve" });
            }}
          >
            {`Resolve all ${count(members.length)}`}
          </Act>
          <Act
            small
            busy={props.busy}
            onClick={() => {
              props.onAct(members, MUTE_DAY);
            }}
          >
            {`Mute all ${count(members.length)} for a day`}
          </Act>
          <Act small onClick={props.onAsk}>
            {`Ask about these ${count(members.length)}`}
          </Act>
        </div>
      )}
    </Section>
  );
}

function AssessLine(props: {
  issue: IssueDetail;
  again: boolean;
  busy: boolean;
  assessing: boolean;
  error: string | null;
  onAssess: () => void;
}) {
  const { model } = props.issue;
  const able = canAssess(model);
  const label = props.assessing
    ? "Assessing…"
    : props.again
      ? "Assess again"
      : "Assess now";
  return (
    <div class="iss-assess-now">
      <div class="iss-acts">
        <Act
          small
          busy={!able || props.busy || props.assessing}
          onClick={props.onAssess}
        >
          {label}
        </Act>
      </div>
      {!able && model?.state === "dry_run" && (
        <p class="iss-w">
          Dry run is on, so Assess now sends nothing to the model. See{" "}
          <Link href="/settings/dry-run">Dry run</Link>.
        </p>
      )}
      {!able && model !== undefined && model.state !== "dry_run" && (
        <ModelLine status={model} />
      )}
      <Refusal message={props.error} />
    </div>
  );
}

function AssessmentPart(props: {
  issue: IssueDetail;
  busy: boolean;
  keys: boolean;
  assessing: boolean;
  error: string | null;
  onAssess: () => void;
  onSuggested: () => void;
}) {
  const { issue } = props;
  const verdict = issue.assessment;
  const line = (
    <AssessLine
      issue={issue}
      again={verdict !== null}
      busy={props.busy}
      assessing={props.assessing}
      error={props.error}
      onAssess={props.onAssess}
    />
  );
  if (props.assessing) {
    // The model takes seconds: its place is held at the size it will fill,
    // and the result is drawn into it.
    return (
      <Section title="Assessment">
        <p role="status" class="sr">
          Assessing the issue.
        </p>
        <div class="iss-wait iss-wait-assessment" aria-hidden="true" />
        {line}
      </Section>
    );
  }
  if (verdict === null) {
    return (
      <Section title="Assessment">
        <p>
          {issue.baseline
            ? "Not assessed yet. It was there when Panoptes started watching, so it is told in the first look and never alerts unless it gets worse or comes back. It is assessed when a run uses the model. See "
            : "Not assessed yet. It is assessed when a run uses the model. See "}
          <Link href="/settings/model">Model providers</Link>.
        </p>
        {line}
      </Section>
    );
  }
  const { summary, cause, next_step: next, action } = verdict;
  const suggested = suggestionOf(action);
  const details = issue.agent_details ?? null;
  const reason = verdict.action_reason;
  return (
    <Section
      title="Assessment"
      aside={issue.severity === null ? undefined : severityWord(issue.severity)}
    >
      {issue.severity === null && (
        <p class="iss-note">
          It changed since this assessment, which the next run will make again.
        </p>
      )}
      <dl class="inset iss-assess">
        {said(summary) && (
          <div>
            <dt>What happened</dt>
            <dd>{summary}</dd>
          </div>
        )}
        {said(cause) && (
          <div>
            <dt>Likely cause</dt>
            <dd>{cause}</dd>
          </div>
        )}
        {said(next) && (
          <div class="well">
            <dt>Next step</dt>
            <dd>
              <strong>{next}</strong>
            </dd>
          </div>
        )}
      </dl>
      {suggested !== null && (
        <div class="inset iss-suggest">
          <p>
            <span class="iss-w">Panoptes suggests</span>{" "}
            {suggested.run === "copy" ? (
              <b>{suggested.label}</b>
            ) : (
              <Act small busy={props.busy} onClick={props.onSuggested}>
                {suggested.label}
                <Key shown={props.keys}>A</Key>
              </Act>
            )}
          </p>
          {reason !== null && reason !== "" && <p class="iss-w">{reason}</p>}
          {action === "fix" && details !== null && (
            <>
              <Copy
                text={details}
                label="Copy details for your agent"
                copied="Copied the details for your agent."
              />
              <p class="iss-w">{AGENT_NOTE}</p>
              <textarea
                class="input iss-details"
                aria-label="Details for your agent"
                readOnly
                rows={6}
                value={details}
              />
            </>
          )}
        </div>
      )}
      <div class="iss-who">
        {provenance(verdict).map((said) => (
          <p key={said}>{said}</p>
        ))}
      </div>
      {line}
    </Section>
  );
}

type MonthHours = { first_hour_ms: number; seen: number[] };

// The hours the issue was seen in over thirty days. Its address moves with
// the clock, so it is fixed when the pane opens or the page changed
// something, and read again only then.
function useMonth(
  id: number,
  now: number,
  refresh: number,
): { month: MonthHours | null; landed: boolean } {
  const at = useRef<{ id: number; refresh: number; path: string } | null>(null);
  if (
    at.current === null ||
    at.current.id !== id ||
    at.current.refresh !== refresh
  ) {
    at.current = {
      id,
      refresh,
      path: `/api/issues/hours?ids=${String(id)}&hours=${String(hoursSince(now, MONTH))}`,
    };
  }
  // Without its month the pane shows the rest.
  const shared = useShared<{
    first_hour_ms: number;
    issues: { id: number; seen: number[] }[];
  }>(at.current.path, refresh);
  const read = shared.answer;
  if (read === undefined) {
    return { month: null, landed: shared.failed !== null };
  }
  return {
    month: {
      first_hour_ms: read.first_hour_ms,
      seen: read.issues.find((issue) => issue.id === id)?.seen ?? [],
    },
    landed: true,
  };
}

// A day's cell by how many of its hours the issue was seen in.
function monthCells(month: MonthHours, now: number): StripCell[] {
  const days = hoursByDay(month.seen, month.first_hour_ms, now, MONTH);
  const today = new Date(now);
  return days.map((hours, at) => {
    if (hours === 0) return {};
    const day = new Date(
      today.getFullYear(),
      today.getMonth(),
      today.getDate() - (MONTH - 1 - at),
    ).getTime();
    return {
      level: hours <= 2 ? 1 : hours <= 6 ? 2 : hours <= 12 ? 3 : 4,
      tip: `${dateOf(day, now)}. Seen in ${plural(hours, "hour")}`,
    };
  });
}

// A count in the width of a column: whole to 999, then in thousands.
export function columnCount(n: number): string {
  if (n < 1_000) return String(n);
  const thousands = n / 1_000;
  return `${thousands < 9.95 ? thousands.toFixed(1).replace(/\.0$/, "") : count(Math.round(thousands))}k`;
}

// The day as twelve columns of two hours, each with its hour, its bar and
// its count, so that the figures are read without pointing at anything.
function Columns(props: {
  hours: { hour_ms: number; count: number }[];
  label: string;
  tone: "hot" | "red" | undefined;
}) {
  const pairs = Array.from(
    { length: Math.ceil(props.hours.length / 2) },
    (_, at) => props.hours.slice(at * 2, at * 2 + 2),
  ).map((pair) => ({
    from: pair[0]?.hour_ms ?? 0,
    seen: pair.reduce((sum, hour) => sum + hour.count, 0),
  }));
  const most = Math.max(...pairs.map((pair) => pair.seen));
  return (
    <div class="inset iss-hours" role="img" aria-label={props.label}>
      {pairs.map((pair) => (
        <span key={pair.from} class={pair.seen > 0 ? "seen" : undefined}>
          <span class="hour">{hhmm(pair.from).slice(0, 2)}</span>
          <i
            class={pair.seen > 0 ? props.tone : undefined}
            style={
              pair.seen > 0
                ? {
                    height: `${String(Math.max(4, Math.round((34 * pair.seen) / most)))}px`,
                  }
                : undefined
            }
          />
          <b>{columnCount(pair.seen)}</b>
        </span>
      ))}
    </div>
  );
}

function Activity(props: {
  issue: IssueDetail;
  now: number;
  month: MonthHours | null;
}) {
  const { issue, now, month } = props;
  const counts = issue.hours.map((hour) => hour.count);
  const usual = issue.baseline_per_hour;
  const last = counts.at(-1) ?? 0;
  const total = counts.reduce((sum, n) => sum + n, 0);
  const first = issue.hours[0]?.hour_ms ?? 0;
  const marks = marksOf(issue).map(
    (mark) => `${mark.words} in the hour from ${hhmm(first + mark.at * H)}.`,
  );
  const [kind] = stateOf(issue);
  // An observation is a condition that held or did not, hour by hour.
  const held =
    issue.kind !== "log" && issue.present != null
      ? { last_day: [], present: issue.present, baseline_per_hour: null }
      : null;
  const cells = month === null ? null : monthCells(month, now);
  const days = cells?.filter((cell) => cell.level !== undefined).length ?? 0;
  return (
    <Section title="Seen, last 24 hours">
      {issue.kind === "log" && counts.length > 0 && (
        <>
          <Columns
            hours={issue.hours}
            label={`Seen over the last 24 hours, by two hours: ${count(total)} in all, ${count(last)} in the last hour`}
            tone={
              kind === "serious" ? "red" : kind === "needs" ? "hot" : undefined
            }
          />
          <p class="iss-w iss-under">
            {usual === null
              ? `${count(last)} in the last hour. No usual rate is known yet.`
              : `${count(last)} in the last hour, against a usual ${rate(usual)}.`}
            {marks.length > 0 && ` ${marks.join(" ")}`}
          </p>
        </>
      )}
      {held !== null && (
        <div class="inset iss-held-day">
          <Strip cells={dayCells(held, now, null)} label={dayWords(held)} />
        </div>
      )}
      {cells !== null && (
        <div class="iss-month">
          <p class="iss-w">Last 30 days</p>
          <Strip
            thin
            cells={cells}
            label={
              days === 0
                ? "Last 30 days: not seen"
                : `Last 30 days: seen on ${count(days)} of them`
            }
          />
        </div>
      )}
    </Section>
  );
}

// The patterns one problem holds: the issues of its host that share its
// topic, each of which opens that one.
export type PatternRow = {
  id: number;
  title: string;
  count: number;
};

function Patterns(props: {
  issue: IssueDetail;
  patterns: PatternRow[];
  members: number;
  hrefOf: (id: number) => string;
}) {
  if (props.patterns.length < 2) return null;
  const more = props.members - props.patterns.length;
  return (
    <Section title="Patterns in this problem">
      <ul class="iss-patterns">
        {props.patterns.map((pattern) => (
          <li key={pattern.id}>
            <IssueLink
              class="iss-mono"
              id={pattern.id}
              href={props.hrefOf(pattern.id)}
              current={pattern.id === props.issue.id}
            >
              {pattern.title}
            </IssueLink>
            <span>{count(pattern.count)}</span>
          </li>
        ))}
      </ul>
      {more > 0 && <p class="iss-w">{`And ${count(more)} more.`}</p>}
    </Section>
  );
}

// The index of the newest of the recent samples, which alone says it is the
// most recent.
function newestRecent(samples: Sample[]): number {
  let newest = -1;
  samples.forEach((sample, index) => {
    if (sample.slot === "first") return;
    const best = samples[newest];
    if (best === undefined || sample.at_ms >= best.at_ms) newest = index;
  });
  return newest;
}

function Lines(props: { issue: IssueDetail }) {
  const { samples } = props.issue;
  const newest = newestRecent(samples);
  const why = (sample: Sample, index: number) =>
    sample.slot === "first"
      ? "First seen"
      : index === newest
        ? "Most recent"
        : "Recent";
  const lines = samples.map((sample) => linesOf(sample.text));
  const total = lines.reduce((n, own) => n + own.length, 0);
  const logs = surrounding(props.issue);
  return (
    <Section
      title="Lines, redacted on the hub"
      aside={
        props.issue.kind === "observation"
          ? `${count(samples.length)} kept`
          : `${count(samples.length)} of ${count(props.issue.count)} kept`
      }
    >
      {samples.length === 0 ? (
        <p class="iss-w">No lines were kept.</p>
      ) : (
        <>
          <div class="iss-lines">
            {samples.map((sample, index) => (
              <div key={`${String(sample.at_ms)}-${String(index)}`}>
                <p>
                  <time dateTime={new Date(sample.at_ms).toISOString()}>
                    {clock(sample.at_ms)}
                  </time>{" "}
                  <span>{why(sample, index)}</span>
                </p>
                <pre>
                  {(lines[index] ?? []).map((line, at) => (
                    <span key={at}>
                      <Redacted text={line} />
                      {"\n"}
                    </span>
                  ))}
                </pre>
              </div>
            ))}
          </div>
          <div class="iss-acts">
            <Copy
              quiet
              text={lines.flat().join("\n")}
              label="Copy"
              copied={`Copied ${count(total)} sample ${total === 1 ? "line" : "lines"}`}
            />
            {logs !== null && (
              <Link class="iss-more" href={logs}>
                Read around these lines in Logs
              </Link>
            )}
          </div>
        </>
      )}
    </Section>
  );
}

// What Panoptes kept of the stream as each beginning happened, which still
// reads once the service's own logs are gone. The newest opens by itself.
function Kept(props: { windows: KeptWindow[] }) {
  if (props.windows.length === 0) return null;
  return (
    <Section title="Lines kept as it began">
      <p class="iss-w">
        Redacted on the hub and kept with the issue, so they can be read after
        the service&rsquo;s own logs are gone.
      </p>
      <KeptWindows windows={props.windows} open />
    </Section>
  );
}

// A length of time, from its minutes.
function forMinutes(minutes: number): string {
  return lasting(0, minutes * 60_000);
}

function earlierWords(time: EarlierTime): string {
  const length = lasting(time.began_ms, time.ended_ms);
  const end = time.ignored
    ? `You ignored it after ${length}.`
    : time.by_owner
      ? `You resolved it after ${length}.`
      : `Stopped by itself after ${length}.`;
  return [
    time.alerted ? "Alerted." : "Not alerted.",
    time.muted ? "You muted it." : "",
    end,
  ]
    .filter((words) => words !== "")
    .join(" ");
}

// The earlier times the issue appeared, which triage is told as counts: what
// happened each time, and whether the model had them when it assessed this.
function SeenBefore(props: { before: Before; assessment: Assessment | null }) {
  const { before, assessment } = props;
  const told =
    assessment?.by === "model" ? (assessment.given?.episodes ?? 0) : null;
  return (
    <Section
      title="Seen before"
      aside={`${times(before.episodes)}, ${before.episodes === 1 ? "" : "usually "}for ${forMinutes(before.usual_minutes)}`}
    >
      <ol class="iss-hist">
        {before.latest.map((time) => (
          <li key={time.began_ms}>
            <time dateTime={new Date(time.began_ms).toISOString()}>
              {dateOf(time.began_ms)}
            </time>
            <div>
              {earlierWords(time)}
              {time.fix != null && (
                <p>
                  You wrote: <q>{time.fix}</q>
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>
      {before.episodes > before.latest.length && (
        <p class="iss-w">
          The latest {count(before.latest.length)} of {count(before.episodes)}{" "}
          are listed.
        </p>
      )}
      {told !== null && (
        <p class="iss-w">
          {told > 0
            ? `The model was given the counts of ${plural(told, "earlier time")} when it assessed this.`
            : "The model had no earlier time to go by when it assessed this. It is given them the next time."}
        </p>
      )}
    </Section>
  );
}

// Why the owner did it, where they said so at one tap.
function whyWords(event: Happening): string | null {
  const why = event.detail.why;
  return typeof why === "string" ? (WHY_SAID[why] ?? null) : null;
}

function History(props: { events: Happening[] }) {
  return (
    <Section title="History">
      {props.events.length === 0 ? (
        <p class="iss-w">Nothing has happened to this issue yet.</p>
      ) : (
        <ol class="iss-hist">
          {props.events.map((event, index) => (
            <li key={`${String(event.at_ms)}-${String(index)}`}>
              <time dateTime={new Date(event.at_ms).toISOString()}>
                {clock(event.at_ms)}
              </time>
              <div>
                {happened(event)}
                {event.detail.after === "conversation" &&
                  ", after a conversation"}
                {whyWords(event) !== null && <p>{whyWords(event)}</p>}
                {typeof event.detail.reason === "string" && (
                  <p>
                    <q>{event.detail.reason}</q>
                  </p>
                )}
                {event.type === "noted" &&
                  typeof event.detail.text === "string" && (
                    <p>
                      <q>{event.detail.text}</q>
                    </p>
                  )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}

function PinSelect(props: {
  label: string;
  value: Pin | null;
  busy: boolean;
  hint?: string;
  // The pin the model suggested, which the field says.
  suggested?: boolean;
  onChange: (pin: Pin | null) => void;
}) {
  const id = useId();
  const hintId = useId();
  const hint =
    props.suggested === true
      ? [props.hint, "Panoptes suggests a choice here."]
          .filter(Boolean)
          .join(" ")
      : props.hint;
  return (
    <>
      <dt>
        <label for={id}>{props.label}</label>
      </dt>
      <dd>
        <Select
          id={id}
          value={props.value ?? ""}
          aria-disabled={props.busy ? "true" : undefined}
          aria-describedby={hint === undefined ? undefined : hintId}
          onChange={(event) => {
            // Left enabled so that it keeps the focus; the change is not
            // taken, and the select goes back to the pin as it is.
            if (props.busy) {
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
        {hint !== undefined && (
          <p id={hintId} class="iss-w">
            {hint}
          </p>
        )}
      </dd>
    </>
  );
}

function Details(props: {
  issue: IssueDetail;
  busy: boolean;
  onPin: (pin: Pin | null) => void;
  onStreamPin: (pin: Pin | null) => void;
  onAsked: () => void;
}) {
  const { issue } = props;
  const stream = issue.stream;
  // A choice that tells the owner less, asked about before it is made.
  const [asking, setAsking] = useState<{
    what: "issue" | "stream";
    pin: Pin;
  } | null>(null);
  const own = issue.pin as Pin | null;
  function choose(what: "issue" | "stream", pin: Pin | null) {
    const now = what === "issue" ? own : issue.stream_pin;
    if (pin === now) {
      setAsking(null);
      return;
    }
    if (pin !== null && quieter(now, pin)) {
      setAsking({ what, pin });
      return;
    }
    setAsking(null);
    if (what === "issue") props.onPin(pin);
    else props.onStreamPin(pin);
  }
  return (
    <Section title="Details">
      <dl class="iss-kv">
        <dt>Host</dt>
        <dd>
          <Link href={`/hosts/${String(issue.source.id)}`}>
            {issue.source.name}
          </Link>
        </dd>
        {stream !== null && (
          <>
            <dt>Service</dt>
            <dd>
              <Link
                href={`/hosts/${String(issue.source.id)}/services/${String(stream.id)}`}
              >
                {stream.name}
              </Link>
            </dd>
          </>
        )}
        {issueName(issue) !== issue.title && (
          <>
            {/* The pane is named by the model's topic, so the pattern it
                names is said here. */}
            <dt>Pattern</dt>
            <dd class="iss-mono">{issue.title}</dd>
          </>
        )}
        <dt>Status</dt>
        <dd>{statusWord(issue.status)}</dd>
        <dt>Kind</dt>
        <dd>{issue.kind === "log" ? "Log pattern" : "Observation"}</dd>
        {issue.level !== null && (
          <>
            <dt>Level</dt>
            <dd>{LEVELS[issue.level] ?? String(issue.level)}</dd>
          </>
        )}
        {issue.kind === "observation" ? (
          <>
            <dt>Episodes</dt>
            <dd>{count(issue.count)}</dd>
            {issue.episodes && (
              <>
                <dt>Last 24 hours</dt>
                <dd>{episodeWords(issue.episodes.day)}</dd>
                <dt>Last 7 days</dt>
                <dd>{episodeWords(issue.episodes.week)}</dd>
              </>
            )}
          </>
        ) : (
          <>
            <dt>Occurrences</dt>
            <dd>{count(issue.count)}</dd>
          </>
        )}
        {issue.kind === "log" && (
          <>
            <dt>Usual rate</dt>
            <dd>{rate(issue.baseline_per_hour)}</dd>
          </>
        )}
        {issue.first_logged_ms !== null && (
          <>
            <dt>First logged</dt>
            <dd>{clock(issue.first_logged_ms)}</dd>
          </>
        )}
        {issue.last_logged_ms !== null && (
          <>
            <dt>Last logged</dt>
            <dd>{clock(issue.last_logged_ms)}</dd>
          </>
        )}
        <dt>First seen</dt>
        <dd>{clock(issue.first_seen_ms)}</dd>
        <dt>Last seen</dt>
        <dd>{clock(issue.last_seen_ms)}</dd>
        <PinSelect
          label="Severity for this issue"
          value={asking?.what === "issue" ? asking.pin : own}
          suggested={issue.assessment?.action?.startsWith("pin_") === true}
          busy={props.busy}
          onChange={(pin) => {
            choose("issue", pin);
          }}
        />
        {stream !== null && (
          <PinSelect
            label={`Severity for everything on ${stream.name}`}
            value={asking?.what === "stream" ? asking.pin : issue.stream_pin}
            busy={props.busy}
            hint={
              issue.stream_pin_origin === "suggestion"
                ? `The issue's own choice wins over the service's. ${SUGGESTED_PIN_NOTE}`
                : issue.stream_pin_origin === "trial"
                  ? `The issue's own choice wins over the service's. ${TRIAL_PIN_NOTE}`
                  : "The issue's own choice wins over the service's."
            }
            onChange={(pin) => {
              choose("stream", pin);
            }}
          />
        )}
      </dl>
      {asking !== null && (
        <PinQuestion
          key={`${asking.what}-${asking.pin}`}
          pin={asking.pin}
          subject={
            asking.what === "issue"
              ? "this issue"
              : `everything on ${stream?.name ?? "this service"}`
          }
          of={
            asking.what === "stream" && stream !== null
              ? { stream: stream.id }
              : { issue: issue.id }
          }
          onAsked={props.onAsked}
          onPin={() => {
            setAsking(null);
            if (asking.what === "issue") props.onPin(asking.pin);
            else props.onStreamPin(asking.pin);
          }}
          onCancel={() => {
            setAsking(null);
          }}
        />
      )}
    </Section>
  );
}

// Where the issues that share a topic are listed as a set.
export function relatedHref(issue: IssueRow): string {
  const query = new URLSearchParams({ topic: issue.topic ?? "" });
  return `/issues?${query.toString()}`;
}

// The other issues on the hub the model gave the same topic. Once this one
// is resolved, those still open are offered for resolving too, never done
// without the owner's word.
function Related(props: {
  issue: IssueDetail;
  busy: boolean;
  hrefOf: (id: number) => string;
  onAct: (issues: IssueRow[], action: ListAction) => void;
}) {
  const { issue } = props;
  const related = issue.related_issues ?? [];
  if (related.length === 0 || !issue.topic) return null;
  return (
    <Section title="Related issues" aside={issue.topic}>
      {issue.status === "resolved" && (
        <div
          class="iss-offer"
          role="group"
          aria-label="Related issues still open"
        >
          <p>
            {related.length === 1
              ? "1 related issue is still open."
              : `${count(related.length)} related issues are still open.`}
          </p>
          <div class="iss-acts">
            <Act
              small
              busy={props.busy}
              onClick={() => {
                props.onAct(related, { kind: "resolve" });
              }}
            >
              Resolve them too
            </Act>
            <Link class="iss-more" href={relatedHref(issue)}>
              Show them
            </Link>
          </div>
        </div>
      )}
      <ul class="iss-related">
        {related.slice(0, RELATED_SHOWN).map((other) => {
          const [kind, word] = stateOf(other);
          return (
            <li key={other.id}>
              {/* The assessment's one line reads better in a narrow column
                  than a masked log line; the title stands in without one. */}
              <IssueLink id={other.id} href={props.hrefOf(other.id)}>
                {other.summary ?? other.title}
              </IssueLink>
              <span class="iss-w">
                <State kind={kind}>{word}</State> {placeOf(other)}
              </span>
            </li>
          );
        })}
      </ul>
      {issue.related > RELATED_SHOWN && (
        <p>
          <Link class="iss-more" href={relatedHref(issue)}>
            Show all {count(issue.related)}
          </Link>
        </p>
      )}
    </Section>
  );
}

// A flood of lines from its stream when it began, which is shown and never
// alerted: the problem may be its cause or one of its effects.
function Spiking(props: { issue: IssueDetail }) {
  const spike = props.issue.spike;
  if (spike === undefined || spike === null) return null;
  const stream = props.issue.stream?.name ?? "The stream";
  const how =
    spike.usual > 0
      ? `${count(spike.times_usual)} times its usual hour: ${count(spike.lines)} lines against about ${count(spike.usual)}`
      : `${count(spike.lines)} lines in an hour, where it usually logs next to none`;
  const until =
    spike.end_ms === null ? "and still is" : `until ${clock(spike.end_ms)}`;
  return (
    <Section title="Began during a spike">
      <p class="iss-w">{`${stream} was logging ${how}, from ${clock(spike.start_ms)}, ${until}.`}</p>
      {spike.top.length > 0 && (
        <ul class="iss-hist">
          {spike.top.map((grew, index) => (
            <li key={String(index)}>
              <span>
                {`${count(grew.count)}, ${grew.times_usual === null ? "new" : `${count(grew.times_usual)} times its usual`}`}
              </span>
              <div>
                <p class="iss-mono">
                  <Redacted text={grew.example} />
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

// Where a linked change happened, as seen from the issue.
function linkedWhere(change: LinkedChange): string {
  if (change.relation === "stream") return "this service";
  const where =
    change.relation === "host"
      ? "this host"
      : `${change.host.name}, which its lines name`;
  if (change.stream === null) return where;
  return change.relation === "host"
    ? `${change.stream.name} on this host`
    : `${change.stream.name} on ${where}`;
}

function linkedWords(change: LinkedChange): string {
  if (change.kind === "host_back") {
    const out = Number(change.detail.minutes_out);
    return Number.isFinite(out)
      ? `Back after ${forMinutes(out)} out of reach`
      : "Back after being out of reach";
  }
  return changeWords({
    at_ms: change.at_ms,
    kind: change.kind,
    detail: change.detail,
  });
}

// What changed in the hours before the problem began, which is often its
// cause: Panoptes says only that it came first, never that it caused it.
function Linked(props: { issue: IssueDetail }) {
  const changes = props.issue.linked_changes ?? [];
  if (changes.length === 0) return null;
  return (
    <Section title="Changed before this began">
      <ul class="iss-hist">
        {changes.map((change, index) => (
          <li key={`${String(change.at_ms)}-${String(index)}`}>
            <span>
              {`${forMinutes(Math.round(change.before_ms / 60_000))} before, `}
              {linkedWhere(change)}
            </span>
            <div>
              {linkedWords(change)}
              {typeof change.detail.image === "string" && (
                <p class="iss-mono">{change.detail.image}</p>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Section>
  );
}

function Changes(props: { changes: Change[] }) {
  return (
    <Section title="Changes to this service">
      {props.changes.length === 0 ? (
        <p class="iss-w">
          No changes to this stream since a week before it was first seen.
        </p>
      ) : (
        <ul class="iss-hist">
          {props.changes.map((change, index) => (
            <li key={`${String(change.at_ms)}-${String(index)}`}>
              <time dateTime={new Date(change.at_ms).toISOString()}>
                {clock(change.at_ms)}
              </time>
              <div>
                {changeWords(change)}
                {typeof change.detail.image === "string" && (
                  <p class="iss-mono">{change.detail.image}</p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

// The patterns of the issue's problem where the list does not hold it: the
// related issues on its own host, with itself, the most seen first.
function patternsNear(issue: IssueDetail): PatternRow[] {
  if (!issue.topic) return [];
  const near = (issue.related_issues ?? []).filter(
    (other) => other.source.id === issue.source.id,
  );
  if (near.length === 0) return [];
  return [issue, ...near]
    .map(({ id, title, count: seen }) => ({ id, title, count: seen }))
    .sort((a, b) => b.count - a.count || a.id - b.id);
}

// One issue beside the list it was chosen in: everything known of it, and
// everything that can be done to it.
// What the owner can ask about from an issue: itself, its story while two or
// more of it are shown, and its host's issues of its topic while it has
// company there.
function subjectsOf(
  issue: IssueDetail,
  story: Story | null,
  group: Group | null,
): Subject[] {
  const subjects: Subject[] = [{ kind: "issue", id: issue.id }];
  const shown = story === null ? 0 : shownMembers(story).length;
  if (story !== null && shown > 1) {
    subjects.push({ kind: "story", id: story.id, members: shown });
  }
  if (group !== null && group.members.length > 1) {
    subjects.push({
      kind: "topic",
      source: group.source.id,
      topic: group.topic,
      members: group.members.length,
    });
  }
  return subjects;
}

// A severity chosen in the pane. Once the hub has answered, `after` is the
// read of the issue drawn then, which a read since replaces.
type Chosen = {
  id: number;
  pin: Pin | null;
  answered: boolean;
  after: IssueDetail | undefined;
};

function chosenFor(
  chosen: ReadonlyMap<string, Chosen>,
  which: string,
  id: number,
  read: IssueDetail | undefined,
): Pin | null | undefined {
  const one = chosen.get(which);
  if (one === undefined || one.id !== id) return undefined;
  // Answered and read again since: the read has it.
  if (one.answered && one.after !== read) return undefined;
  return one.pin;
}

export function IssuePane(props: {
  id: string;
  // The row the pane was opened by, where the page has it, whose head is
  // drawn while the issue is read.
  seed?: IssueRow | null;
  // The hub's clock.
  now: number;
  // The keys are named on the buttons only where they work.
  keys: boolean;
  // One request at a time across the page, so that no result is written
  // over another's.
  busy: boolean;
  // Counts up when the page has changed something, and the pane's story and
  // month are read again.
  refresh: number;
  // How the page asks the pane to read its issue again.
  reloader: { current: (() => Promise<void>) | null };
  // What the page has to ask beside the issue, such as the hub's offer after
  // an action.
  aside?: ComponentChildren;
  // The patterns of its problem, where the list holds it.
  problem: { patterns: PatternRow[]; members: number } | null;
  // The issues as the page's actions have left them, drawn over what was
  // read until the hub's answer is read again.
  drawn?: ReadonlyMap<number, IssueRow>;
  hrefOf: (id: number) => string;
  // Opens the pane of the issue's topic group, where the page has one, whose
  // address is `groupHrefOf`'s.
  onGroup?: (id: number) => void;
  groupHrefOf?: (id: number) => string;
  onClose: () => void;
  onAct: (issues: IssueRow[], action: ListAction) => void;
  // Work the page reads itself again after: the sentence it answers is
  // raised as a toast, and so is a refusal's.
  run: (work: () => Promise<string | null>) => void;
  // How an action offered in the conversation is drawn, as the page's own.
  onOffer: DrawOffer;
  // The issue once read, for the keys that act on it.
  onIssue: (issue: IssueDetail | null) => void;
}) {
  // Counts up with each Try again, which reads the issue afresh.
  const [retry, setRetry] = useState(0);
  const [, setReloaded] = useState(0);
  const [assessed, setAssessed] = useState<{
    from: IssueDetail | undefined;
    issue: IssueDetail;
  } | null>(null);
  // The issue being assessed, whose part holds the assessment's place.
  const [assessing, setAssessing] = useState<number | null>(null);
  // The severities chosen, drawn before the hub has them: each until the
  // issue is read again after its answer, or until the hub refuses it.
  const [chosen, setChosen] = useState<ReadonlyMap<string, Chosen>>(new Map());
  // One choice after another, so that the last one chosen is the one kept.
  const pinsSent = useRef<Promise<unknown>>(Promise.resolve());
  const [refusal, setRefusal] = useState<string | null>(null);
  const [askIgnore, setAskIgnore] = useState(0);
  // Counts up each time the owner asks to talk, which focuses the box.
  const [talk, setTalk] = useState(0);
  const [askedHere, setAskedHere] = useState(0);
  const [talkAbout, setTalkAbout] = useState<Subject["kind"]>("issue");
  const live = useRef(true);
  // The issue the pane is on now. A request for another, started before the
  // owner moved on, must not write over it.
  const current = useRef(props.id);
  current.current = props.id;
  const id = props.id;
  const here = () => live.current && current.current === id;
  const toast = useToast();
  const onIssue = useRef(props.onIssue);
  onIssue.current = props.onIssue;

  // Every read the pane needs starts as it opens, each named from what the
  // row or the last answer already says, so that none waits for another.
  const detailPath = `/api/issues/${encodeURIComponent(id)}`;
  const detail = useShared<IssueDetail>(detailPath, retry);
  const read = detail.answer;
  const readNow = useRef(read);
  readNow.current = read;
  const drawn = props.drawn?.get(Number(id));
  const base =
    assessed !== null &&
    assessed.from === read &&
    assessed.issue.id === Number(id)
      ? assessed.issue
      : (read ?? null);
  const issue = useMemo(() => {
    if (base === null) return null;
    const over = drawnOver(base, drawn);
    const own = chosenFor(chosen, "issue", over.id, read);
    const stream = chosenFor(chosen, "stream", over.id, read);
    if (own === undefined && stream === undefined) return over;
    return {
      ...over,
      ...(own === undefined ? {} : { pin: own }),
      ...(stream === undefined ? {} : { stream_pin: stream }),
    };
  }, [base, drawn, chosen, read]);
  const seed =
    props.seed !== undefined &&
    props.seed !== null &&
    String(props.seed.id) === id
      ? drawnOver(props.seed, drawn)
      : null;
  const known: IssueRow | null = issue ?? seed;
  // Its topic group, unless what is known of it says it has no topic.
  const groupPath =
    props.onGroup !== undefined && known?.topic !== null && known?.topic !== ""
      ? `/api/issues/${encodeURIComponent(id)}/group`
      : null;
  const groupRead = useShared<Group>(groupPath, props.refresh);
  // A 404 is an issue alone in its topic, and anything else leaves the issue
  // whole without the way back.
  const group = groupRead.failed === null ? (groupRead.answer ?? null) : null;
  const storyId = known?.story?.id ?? null;
  const storyPath = storyId === null ? null : `/api/stories/${String(storyId)}`;
  const storyRead = useShared<Story>(storyPath, props.refresh);
  const story = storyRead.answer ?? null;
  const { month, landed: monthLanded } = useMonth(
    Number(id),
    props.now,
    props.refresh,
  );
  // Read here so that it lands with the rest; the conversation's part, drawn
  // once the issue is, finds it read.
  const talkPath = conversationPath({ kind: "issue", id: Number(id) });
  const talked = useShared(talkPath);
  // The story's part is drawn above the assessment, the group's way back
  // above the title, and the month and the conversation in between: each
  // landing on its own would push down what was drawn under it.
  const shown = useTogether(
    id,
    issue !== null &&
      landed(groupPath, groupRead) &&
      landed(storyPath, storyRead) &&
      monthLanded &&
      landed(talkPath, talked),
  );

  const { checking, said, check } = useCheck(known, props.now, () =>
    props.reloader.current?.(),
  );
  // Always there, so that a screen reader hears it change.
  const checked = (
    <p aria-live="polite" class="iss-checked">
      {said}
    </p>
  );

  // Before the next issue is given to the page below, so that leaving this
  // one never clears what the next one, drawn at once, has said.
  useLayoutEffect(() => {
    live.current = true;
    setRefusal(null);
    return () => {
      live.current = false;
      onIssue.current(null);
    };
  }, [props.id]);

  const failure = issue === null ? detail.failed : null;
  // In the same render, so that the page's title and keys never lag the pane.
  useLayoutEffect(() => {
    if (issue !== null) onIssue.current(issue);
    else if (failure !== null) onIssue.current(null);
  }, [issue, failure]);

  // What the page changed is read again without the pane going blank, and
  // the page waits for it, so that it is busy until the pane is true again.
  props.reloader.current = () =>
    share<IssueDetail>(detailPath, { force: true }).then(
      () => {
        if (here()) setReloaded((n) => n + 1);
      },
      // The pane keeps what it showed.
      () => undefined,
    );
  useEffect(
    () => () => {
      props.reloader.current = null;
    },
    [],
  );

  if (issue === null && failure !== null && seed === null) {
    const missing = failure instanceof ApiError && failure.status === 404;
    return (
      <Pane
        key={id}
        label="The chosen issue"
        title={missing ? "No such issue" : "Issue"}
        onClose={props.onClose}
      >
        {missing ? (
          <p class="iss-w">There is no issue at this address.</p>
        ) : (
          <>
            <Refusal message={messageOf(failure)} />
            <div class="iss-acts">
              <Act
                onClick={() => {
                  setRetry((n) => n + 1);
                }}
              >
                Try again
              </Act>
            </div>
          </>
        )}
      </Pane>
    );
  }

  // The way back to the issue's topic group, over its title.
  function back(issueId: number) {
    if (group === null) return null;
    return (
      <Link
        class="grp-back"
        href={props.groupHrefOf?.(issueId) ?? props.hrefOf(issueId)}
        onClick={(event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey) {
            return;
          }
          event.preventDefault();
          props.onGroup?.(issueId);
        }}
      >
        <PreviousIcon /> {group.topic}{" "}
        <span class="iss-w">{doneWords(group)}</span>
      </Link>
    );
  }

  if (issue === null || !shown) {
    // The row's head, or its place, with the places of what the issue's
    // reads fill, so that nothing moves as they land.
    const head = seed ?? issue;
    // Until its group is read, whether the issue is one of a group is told
    // by others sharing its topic, so that the way back has its place, and
    // the title its words, before the group lands.
    const grouped =
      group !== null ||
      (head !== null &&
        groupPath !== null &&
        groupRead.failed === null &&
        (head.related > 0 || (props.problem?.members ?? 0) > 1));
    return (
      <Pane
        key={id}
        holds="waiting"
        label="The chosen issue"
        title={head === null ? "Issue" : grouped ? head.title : issueName(head)}
        above={
          group !== null ? (
            back(head?.id ?? Number(id))
          ) : grouped && head !== null ? (
            <span class="grp-back" aria-hidden="true">
              <PreviousIcon /> {head.topic}
            </span>
          ) : undefined
        }
        onClose={props.onClose}
        {...(head === null ? {} : emblemOf(head))}
        where={head === null ? undefined : <p class="iss-w">{placeOf(head)}</p>}
        lead={
          head === null ? (
            <div class="iss-wait iss-wait-head" aria-hidden="true" />
          ) : (
            <>
              <Facts issue={head} />
              <IssueActs
                issue={head}
                busy={props.busy}
                keys={props.keys}
                suggested={head.action ?? null}
                askIgnore={askIgnore}
                scope={grouped ? { kind: "one" } : { kind: "alone" }}
                onAct={(action) => {
                  props.onAct([head], action);
                }}
                onWatched={() => {
                  void props.reloader.current?.();
                }}
                onCheck={check}
                checking={checking}
                checked={said}
              />
              {checked}
            </>
          )
        }
      >
        {failure !== null ? (
          <>
            <Refusal message={messageOf(failure)} />
            <div class="iss-acts">
              <Act
                onClick={() => {
                  setRetry((n) => n + 1);
                }}
              >
                Try again
              </Act>
            </div>
          </>
        ) : (
          <Waiting />
        )}
      </Pane>
    );
  }

  const logs = surrounding(issue);
  const busy = props.busy;
  const suggested = suggestionOf(issue.assessment?.action ?? null);

  // Shown under way at once and outside the page's lock, so that the rest
  // of the pane can be used while the model takes its seconds.
  function assess() {
    if (issue === null || assessing === issue.id) return;
    const asked = issue.id;
    setRefusal(null);
    setAssessing(asked);
    props.run(async () => {
      try {
        const assessed = await api<IssueDetail>(
          "POST",
          `/api/issues/${String(asked)}/assess`,
        );
        if (here()) setAssessed({ from: read, issue: assessed });
        return "Assessed.";
      } catch (caught) {
        // The hub's sentence stays beside the button it answers.
        if (here()) setRefusal(messageOf(caught));
        return null;
      } finally {
        setAssessing((now) => (now === asked ? null : now));
      }
    });
  }

  // Drawn and said at once; a refusal puts the choice back and says why.
  function pin(which: "issue" | "stream", path: string, pinTo: Pin | null) {
    if (issue === null) return;
    const mine: Chosen = {
      id: issue.id,
      pin: pinTo,
      answered: false,
      after: undefined,
    };
    const forget = () => {
      setChosen((now) => {
        if (now.get(which) !== mine) return now;
        const next = new Map(now);
        next.delete(which);
        return next;
      });
    };
    setChosen((now) => new Map(now).set(which, mine));
    toast(pinned(pinTo));
    const sent = pinsSent.current.then(() => api("POST", path, { pin: pinTo }));
    pinsSent.current = sent.catch(() => undefined);
    props.run(async () => {
      try {
        await sent;
      } catch (caught) {
        forget();
        throw caught;
      }
      // Kept until the issue is read again with it in.
      setChosen((now) =>
        now.get(which) === mine
          ? new Map(now).set(which, {
              ...mine,
              answered: true,
              after: readNow.current,
            })
          : now,
      );
      return null;
    });
  }

  // The model was asked from a question on this page, so its conversation has
  // more in it.
  function asked() {
    setAskedHere((n) => n + 1);
  }

  function takeSuggestion() {
    if (suggested === null || issue === null) return;
    if (suggested.run === "ignore") {
      // The question is the Ignore button's own, asked where it is.
      setAskIgnore((n) => n + 1);
      return;
    }
    if (suggested.run !== "copy") props.onAct([issue], suggested.run);
  }

  return (
    <Pane
      key={id}
      label="The chosen issue"
      // One of a group shares its name, so it goes by its own pattern.
      title={group === null ? issueName(issue) : issue.title}
      onClose={props.onClose}
      {...emblemOf(issue)}
      above={back(issue.id)}
      where={<p class="iss-w">{placeOf(issue)}</p>}
      lead={
        <>
          <Facts issue={issue} />
          <IssueActs
            issue={issue}
            busy={busy}
            keys={props.keys}
            suggested={issue.assessment?.action ?? null}
            askIgnore={askIgnore}
            scope={group === null ? { kind: "alone" } : { kind: "one" }}
            onAct={(action) => {
              props.onAct([issue], action);
            }}
            onWatched={() => {
              void props.reloader.current?.();
            }}
            onCheck={check}
            checking={checking}
            checked={said}
            onAsked={asked}
          />
          {checked}
        </>
      }
    >
      {props.aside}
      {issue.last_fix != null && <LastFix fix={issue.last_fix} />}
      {issue.hold != null && (
        <Section title="Did it hold">
          <HoldLine hold={issue.hold} issue={issue} now={props.now} />
        </Section>
      )}
      {issue.can_say_fix === true && (
        <Section title="What fixed it">
          <FixPart
            key={issue.id}
            issue={issue}
            fix={issue.fix ?? null}
            busy={busy}
            run={props.run}
          />
        </Section>
      )}
      <AssessmentPart
        issue={issue}
        busy={busy}
        keys={props.keys}
        assessing={assessing === issue.id}
        error={refusal}
        onAssess={assess}
        onSuggested={takeSuggestion}
      />
      <Activity issue={issue} now={props.now} month={month} />
      {story !== null && shownMembers(story).length > 1 && (
        <Together
          issue={issue}
          story={story}
          now={props.now}
          busy={busy}
          hrefOf={props.hrefOf}
          onAct={props.onAct}
          onAsk={() => {
            setTalkAbout("story");
            setTalk((n) => n + 1);
          }}
        />
      )}
      <div class="iss-dashes">
        <button
          type="button"
          class="iss-dash"
          onClick={() => {
            setTalkAbout("issue");
            setTalk((n) => n + 1);
          }}
        >
          <AskIcon />
          Ask about this
        </button>
        {logs !== null && (
          <Link class="iss-dash" href={logs}>
            <LogsIcon />
            Surrounding logs
          </Link>
        )}
      </div>
      {issue.maintenance != null && (
        <p class="iss-note">
          {`${afterWords(issue.maintenance)}.`}{" "}
          <Link href={maintenanceHref(issue.maintenance.id)}>
            Show its issues
          </Link>
        </p>
      )}
      {issue.before != null && (
        <SeenBefore before={issue.before} assessment={issue.assessment} />
      )}
      <ConversationPart
        key={issue.id}
        subjects={subjectsOf(issue, story, group)}
        now={props.now}
        focus={talk}
        about={talkAbout}
        onOffer={props.onOffer}
        again={askedHere}
      />
      <Linked issue={issue} />
      <Spiking issue={issue} />
      {group === null && (
        <Patterns
          issue={issue}
          patterns={props.problem?.patterns ?? patternsNear(issue)}
          members={props.problem?.members ?? 0}
          hrefOf={props.hrefOf}
        />
      )}
      <Lines issue={issue} />
      <Kept windows={issue.windows ?? []} />
      <History events={issue.events} />
      <Details
        issue={issue}
        busy={busy}
        onAsked={asked}
        onPin={(pinTo) => {
          pin("issue", `/api/issues/${String(issue.id)}/pin`, pinTo);
        }}
        onStreamPin={(pinTo) => {
          if (issue.stream !== null) {
            pin("stream", `/api/streams/${String(issue.stream.id)}/pin`, pinTo);
          }
        }}
      />
      <Related
        issue={issue}
        busy={busy}
        hrefOf={props.hrefOf}
        onAct={props.onAct}
      />
      {issue.stream !== null && <Changes changes={issue.changes} />}
    </Pane>
  );
}
