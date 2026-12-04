import type { ComponentChildren } from "preact";
import { useId } from "preact/hooks";

import { beganAt } from "../dashboard/chosen";
import {
  dayTicks,
  issueName,
  issueType,
  share,
  ticks,
  weekStart,
} from "../dashboard/timeline-model";
import { clock, count } from "../format";
import type { MaintenanceWindow } from "../maintenance";
import { dense, type IssueHours } from "./hours";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import { type Story, storyHosts } from "./stories";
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
  | { key: string; kind: "window"; window: MaintenanceWindow }
  // The members are those the story draws: open and not set aside.
  | { key: string; kind: "story"; story: Story; members: IssueRow[] };

// A story draws this many lanes and counts the rest.
const LANES = 8;
// Where a story's first lane sits, how tall each is and how far apart, as
// the reference draws them.
const LANE_TOP = 13;
const LANE_HEIGHT = 8;
const LANE_GAP = 12;
const ROW_HEIGHT = 58;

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

// The axis the rows share: the last 24 clock hours, or the week from
// midnight six days ago with each row's hours over it once read.
export type Axis = { first: number; now: number; week: IssueHours | null };

// The axis's own lane for a row of one issue, or one of a story's.
type Lane = { top: number; height: number };

export function IssueTrack(props: {
  issue: IssueRow;
  axis: Axis;
  lane?: Lane;
}) {
  const { first, now, week } = props.axis;
  // Over the week a row is drawn from its hours there, read apart from it.
  const issue =
    week === null
      ? props.issue
      : {
          ...props.issue,
          last_day: dense(week.seen.get(props.issue.id) ?? [], week.hours),
          present: null,
        };
  const { bars, recurring } = onAxis(issue, now, first);
  const lane = props.lane;
  if (bars.length === 0) {
    // A story's quiet member keeps its lane empty rather than speak over the
    // others'.
    if (lane !== undefined) return null;
    return (
      <span class="il-earlier">{quietWords(issue, now, week !== null)}</span>
    );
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
            style={{
              left: pct(left),
              width: pct(right - left),
              ...(lane === undefined
                ? {}
                : {
                    top: `${String(lane.top)}px`,
                    height: `${String(lane.height)}px`,
                  }),
            }}
          />
        );
      })}
      {alert !== null && alert >= first && (
        <i
          class="il-pin"
          title="Alert sent"
          style={{
            left: pct(share(alert, first, now)),
            ...(lane === undefined ? {} : { top: `${String(lane.top - 9)}px` }),
          }}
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
  axis: Axis;
  open: boolean;
  onToggle: (key: string) => void;
  panel: ComponentChildren;
}) {
  const { unit, axis } = props;
  const { first, now } = axis;
  const inside = useId();
  let name: string;
  let under: ComponentChildren;
  let track: ComponentChildren;
  let tail: ComponentChildren;
  let count_ = 0;
  let trackHeight: number | null = null;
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
    track = <IssueTrack issue={issue} axis={axis} />;
    tail = (
      <>
        <b class={t.need ? "need" : undefined}>{t.lead}</b>
        {t.under}
      </>
    );
  } else if (unit.kind === "story") {
    const { story, members } = unit;
    const drawn = members.slice(0, LANES);
    const need = members.find((m) => m.bucket === "needs");
    const leading = members[0];
    const stopped = members.every((m) => m.bucket === "stopped");
    name = story.title;
    count_ = members.length;
    under = `${storyHosts(story.hosts)}, began together`;
    const height = Math.max(
      ROW_HEIGHT,
      LANE_TOP + (drawn.length - 1) * LANE_GAP + LANE_HEIGHT + LANE_TOP,
    );
    track = (
      <>
        {drawn.map((member, i) => (
          <IssueTrack
            key={member.id}
            issue={member}
            axis={axis}
            lane={{ top: LANE_TOP + i * LANE_GAP, height: LANE_HEIGHT }}
          />
        ))}
        {members.length > LANES && (
          <span class="il-lanes-more">{`and ${String(members.length - LANES)} more`}</span>
        )}
      </>
    );
    trackHeight = height;
    tail =
      need !== undefined ? (
        <>
          <b class="need">Needs you</b>
          {tailOf(need, now).under}
        </>
      ) : (
        <>
          <b>{leading === undefined ? "" : tailOf(leading, now).lead}</b>
          {stopped ? "Recovered by themselves" : ""}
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
            {count_ > 0 && (
              <span class="il-n">{`${String(count_)} issues`}</span>
            )}
          </b>
          <span>{under}</span>
        </span>
        <span
          class="il-track"
          style={
            trackHeight === null
              ? undefined
              : { height: `${String(trackHeight)}px` }
          }
        >
          {track}
        </span>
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

function AxisHead(props: { axis: Axis; long: boolean }) {
  const { first, now } = props.axis;
  const shown = props.long
    ? dayTicks(first, now).filter((t) => t.at > first + NEAR_START)
    : ticks(first, now, 3).filter(
        (t) => t.at > first + NEAR_START && t.at < now - NEAR_NOW,
      );
  return (
    <div class="il-axis il-grid3" aria-hidden="true">
      <div class="il-lab">Told together when they began together</div>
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
  axis: Axis;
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
              axis={props.axis}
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
// axis over the last 24 clock hours, or over the week once its hours are read.
export function axisOf(now: number, week: IssueHours | null): Axis {
  return {
    first: week !== null ? weekStart(now) : firstHour(now),
    now,
    week,
  };
}

export function TimeList(props: {
  label: string;
  groups: ListGroup[];
  now: number;
  // The rows' hours over the week, when the week is asked for; null for the
  // day, and while the week is read the day is drawn.
  week: IssueHours | null;
  open: string | null;
  onToggle: (key: string) => void;
  panel: (unit: Unit) => ComponentChildren;
  foot: ComponentChildren;
}) {
  const long = props.week !== null;
  const axis = axisOf(props.now, props.week);
  return (
    <section class="il-ledger" aria-label={props.label}>
      <AxisHead axis={axis} long={long} />
      {props.groups.map((group) => (
        <Group
          key={group.id}
          group={group}
          axis={axis}
          open={props.open}
          onToggle={props.onToggle}
          panel={props.panel}
        />
      ))}
      {props.foot}
    </section>
  );
}
