import type { ComponentChildren } from "preact";
import { useId } from "preact/hooks";

import { beganAt } from "../dashboard/chosen";
import {
  issueName,
  issueType,
  share,
  ticks,
} from "../dashboard/timeline-model";
import { clock, count } from "../format";
import type { MaintenanceWindow } from "../maintenance";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import {
  asTimeline,
  firstHour,
  onAxis,
  quietWords,
  tailOf,
  whenWords,
} from "./words";

const H = 3_600_000;
// A tick this close to now would run into the time at the axis's end.
const NEAR_NOW = 2.5 * H;
const NEAR_START = 0.4 * H;

export type Unit =
  | { key: string; kind: "issue"; issue: IssueRow }
  | { key: string; kind: "window"; window: MaintenanceWindow };

export type ListGroup = {
  id: string;
  title: string;
  note: string;
  need: boolean;
  units: Unit[];
  // What the group holds beyond its rows, and the way to show it.
  more: { words: string; button: string; onMore: () => void } | null;
  // Done to the whole group, at the right of its heading.
  action?: ComponentChildren;
  // Said under the rows, such as streams not read.
  under?: ComponentChildren;
};

function pct(n: number): string {
  return `${String(Math.round(n * 1000) / 1000)}%`;
}

const CHEVRON = (
  <svg
    class="il-chev"
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    stroke-width="1.5"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path d="m6 4 4 4-4 4" />
  </svg>
);

function IssueTrack(props: { issue: IssueRow; first: number; now: number }) {
  const { issue, first, now } = props;
  const { bars, recurring } = onAxis(issue, now);
  if (bars.length === 0) {
    return <span class="il-earlier">{quietWords(issue, now)}</span>;
  }
  const classes = ["il-span", `t-${issueType(asTimeline(issue))}`];
  if (recurring) classes.push("rec");
  if (issue.bucket === "needs") classes.push("need");
  const alert = issue.alert_sent_ms;
  return (
    <>
      {bars.map(([a, b]) => {
        const left = share(first + a * H, first, now);
        const right = share(Math.min(first + b * H, now), first, now);
        return (
          <i
            key={a}
            class={classes.join(" ")}
            style={{ left: pct(left), width: pct(right - left) }}
          />
        );
      })}
      {alert !== null && alert >= first && (
        <i
          class="il-pin"
          title="Alert sent"
          style={{ left: pct(share(alert, first, now)) }}
        />
      )}
    </>
  );
}

function burstWords(w: MaintenanceWindow): string {
  return w.stopped === w.began
    ? `${count(w.began)} issues began and stopped`
    : `${count(w.began)} issues began, ${count(w.stopped)} stopped`;
}

function UnitRow(props: {
  unit: Unit;
  first: number;
  now: number;
  open: boolean;
  onToggle: (key: string) => void;
  panel: ComponentChildren;
}) {
  const { unit, first, now } = props;
  const inside = useId();
  let name: string;
  let under: ComponentChildren;
  let track: ComponentChildren;
  let tail: ComponentChildren;
  if (unit.kind === "issue") {
    const { issue } = unit;
    const t = tailOf(issue, now);
    name = issueName(issue);
    under = (
      <>
        <span class={`il-type t-${issueType(asTimeline(issue))}`}>
          {kindText(issue)}
        </span>
        {issue.stream === null
          ? issue.source.name
          : `${issue.source.name}, ${issue.stream.name}`}
      </>
    );
    track = <IssueTrack issue={issue} first={first} now={now} />;
    tail = (
      <>
        <b class={t.need ? "need" : undefined}>{t.lead}</b>
        {t.under}
      </>
    );
  } else {
    const w = unit.window;
    const left = share(w.start_ms, first, now);
    const width = share(w.end_ms, first, now) - left;
    name = w.words;
    under = `${w.events[0]?.host ?? ""}. ${burstWords(w)}`;
    track = (
      <i
        class="il-mnt"
        style={{ left: pct(left), width: `max(8px, ${pct(width)})` }}
      />
    );
    tail = <b>{whenWords(beganAt(w), now)}</b>;
  }
  return (
    <li class={props.open ? "il-unit open" : "il-unit"}>
      <button
        type="button"
        class="il-grid3"
        data-row={unit.key}
        aria-expanded={props.open}
        aria-controls={props.open ? inside : undefined}
        onClick={() => {
          props.onToggle(unit.key);
        }}
      >
        <span class="il-words">
          {CHEVRON}
          <b>
            <span class="il-t">{name}</span>
          </b>
          <span>{under}</span>
        </span>
        <span class="il-track">{track}</span>
        <span class="il-tail">{tail}</span>
      </button>
      {props.open && (
        <div class="il-inside" id={inside}>
          {props.panel}
        </div>
      )}
    </li>
  );
}

function Axis(props: { first: number; now: number }) {
  const { first, now } = props;
  const shown = ticks(first, now, 3).filter(
    (t) => t.at > first + NEAR_START && t.at < now - NEAR_NOW,
  );
  return (
    <div class="il-axis il-grid3" aria-hidden="true">
      <div class="il-lab">The last 24 hours</div>
      <div class="il-track">
        {shown.map((t) => (
          <span
            key={t.at}
            class="il-tick"
            style={{ left: pct(share(t.at, first, now)) }}
          >
            {t.label}
          </span>
        ))}
        <span class="il-now">{clock(now, now)}</span>
      </div>
      <div class="il-tail" />
    </div>
  );
}

function Group(props: {
  group: ListGroup;
  first: number;
  now: number;
  open: string | null;
  onToggle: (key: string) => void;
  panel: (unit: Unit) => ComponentChildren;
}) {
  const { group } = props;
  const heading = useId();
  return (
    <section
      class={group.need ? "il-group need" : "il-group"}
      aria-labelledby={heading}
      data-group={group.id}
    >
      <div class="il-group-head">
        <h2 id={heading} tabIndex={-1}>
          {group.title}
        </h2>
        <p>{group.note}</p>
        {group.action}
      </div>
      {group.units.length === 0 ? (
        <p class="il-none">Nothing here matches.</p>
      ) : (
        <ul class="il-units">
          {group.units.map((unit) => (
            <UnitRow
              key={unit.key}
              unit={unit}
              first={props.first}
              now={props.now}
              open={props.open === unit.key}
              onToggle={props.onToggle}
              panel={props.open === unit.key ? props.panel(unit) : null}
            />
          ))}
        </ul>
      )}
      {group.under}
      {group.more !== null && (
        <div class="il-more">
          <span>{group.more.words}</span>
          <button type="button" class="btn" onClick={group.more.onMore}>
            {group.more.button}
          </button>
        </div>
      )}
    </section>
  );
}

// The open issues one to a row under their groups, every row on one time
// axis over the last 24 clock hours.
export function TimeList(props: {
  label: string;
  groups: ListGroup[];
  now: number;
  open: string | null;
  onToggle: (key: string) => void;
  panel: (unit: Unit) => ComponentChildren;
  foot: ComponentChildren;
}) {
  const first = firstHour(props.now);
  return (
    <section class="il-ledger" aria-label={props.label}>
      <Axis first={first} now={props.now} />
      {props.groups.map((group) => (
        <Group
          key={group.id}
          group={group}
          first={first}
          now={props.now}
          open={props.open}
          onToggle={props.onToggle}
          panel={props.panel}
        />
      ))}
      {props.foot}
    </section>
  );
}
