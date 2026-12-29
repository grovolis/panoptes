import type { BarMark, BarTick, Level, StripCell } from "../charts";
import { shade } from "../charts";
import { clock, count, dayAt, plural } from "../format";
import type { MaintenanceWindow } from "../maintenance";
import type { ModelStatus } from "../model-status";
import type { Kind } from "../ui";
import type { Assurance } from "./assurance";

export const H = 3_600_000;
const DAY = 24 * H;

export type Ref = { id: number; name: string };

export type Pin = "alert" | "digest" | "ignore";
// `trial` is a pin Panoptes set by itself and has not yet kept.
export type PinOrigin = "owner" | "suggestion" | "trial";

export type VerdictState = "quiet" | "attention" | "reading" | "empty";

export type Verdict = {
  state: VerdictState;
  needs: number;
  // The needs as the owner is told them: a story or a problem counted once.
  things?: number;
  streams: number;
  sources: number;
  last_run_ms: number | null;
  next_run_ms: number | null;
};

export type Need = {
  reason: string;
  title: string;
  issue_id: number | null;
  source: Ref;
  stream: Ref | null;
  since_ms: number;
  count: number;
  level: number | null;
  error: string | null;
  muted: boolean;
  alert_sent_ms: number | null;
  // Written by a model: shown only as text.
  summary: string | null;
  // The key of the group this row stands for, and how many issues it holds.
  fold: string | null;
  folded: number;
  // The model's name for the problem, where it gave one.
  topic?: string | null;
};

export type StreamView = {
  id: number;
  name: string;
  key: string;
  state: string;
  // Its container is no longer listed.
  gone: boolean;
  events_per_hour: number;
  last_event_ms: number | null;
  open_issues: number;
  no_logs: string | null;
  error: string | null;
  pin: Pin | null;
  pin_origin: PinOrigin | null;
  // What runs: a container's image, or the label of a Home Assistant part.
  image?: string;
  // Home Assistant's own version of the part; null for a container.
  version?: string | null;
  first_seen_ms?: number;
  last_listed_ms?: number;
};

export type SourceView = {
  id: number;
  name: string;
  network: string | null;
  kind: string;
  enabled: boolean;
  state: string;
  error: string | null;
  events_per_hour: number;
  last_read_ms: number | null;
  open_issues: number;
  // When Panoptes first read the host, null until it has.
  first_read_ms: number | null;
  created_ms?: number;
  // Docker's and the kernel's, as the host last said them.
  versions?: Record<string, string>;
  streams: StreamView[];
};

export type Pipeline = {
  events_read: number;
  candidates: number;
  patterns: number;
  known_or_ignored: number;
  new_issues: number;
  runs: number;
  triaged: number;
  model_cost_usd: string;
  model_cost_known: boolean;
  digest_items: number;
  alerts: number;
  // Candidate lines an ignore rule took, and those of patterns with nothing
  // new; a hub from before it counted them leaves them out.
  ignored_events?: number;
  known_events?: number;
};

export type Heartbeat = {
  configured: boolean;
  last_ms: number | null;
  ok: boolean | null;
  failing_since_ms: number | null;
};

export type DashboardBody = {
  verdict: Verdict;
  needs: Need[];
  needs_more: number;
  can_wait: Need[];
  can_wait_more: number;
  pipeline: Pipeline;
  model: ModelStatus;
  assurance: Assurance;
  heartbeat: Heartbeat;
  sources: SourceView[];
  interval_seconds: number;
  next_digest_ms: number | null;
};

// What Today reads of an issue's row.
export type IssueRow = {
  id: number;
  // From a log line, and the model's name for its problem: shown as text.
  title: string;
  topic: string | null;
  kind: string;
  status: string;
  hard_rule: boolean;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Ref;
  stream: Ref | null;
  alert_sent_ms: number | null;
  // Written by a model, so shown only as text.
  summary: string | null;
  // For an observation, whether its condition held in each of the last 24
  // clock hours.
  present?: boolean[] | null;
  action?: string | null;
  story?: { id: number; shown: number; title: string } | null;
};

export type Problem = {
  lead: IssueRow;
  // Its issues, the lead first.
  ids: number[];
  members: number;
  count: number;
  // The last 24 clock hours, oldest first, summed over its issues.
  last_day: number[];
  baseline_per_hour: number | null;
  first_seen_ms: number;
  last_seen_ms: number;
};

export type ProblemsBody = {
  problems: Problem[];
  total: number;
  tabs: Record<string, number>;
  now_ms: number;
};

export type StoryMember = {
  issue_id: number;
  // The issue's name as the story tells it, shown as text.
  title: string;
  source: Ref;
  stream: Ref | null;
  bucket: string | null;
  // Open and not set aside.
  shown: boolean;
};

export type Story = {
  id: number;
  title: string;
  members: StoryMember[];
  // The member it most likely began with, and whether the hub found evidence
  // tying that one to another ("caused") or only that they began together.
  cause_issue_id?: number | null;
  link?: "caused" | "related";
  began_ms?: number;
  hosts?: string[];
  // For several hosts lost at once, what was seen and where to look, in the
  // hub's own sentences; null for any other story.
  drop?: string[] | null;
};

export type StoriesBody = { stories: Story[] };

type Happening = {
  at_ms: number;
  kind: string;
  detail: Record<string, unknown>;
};

// What a block reads of its lead issue beyond the row.
export type IssueDetail = {
  id: number;
  assessment: { summary: string | null; next_step: string | null } | null;
  agent_details?: string | null;
  // What changed in the stream it is on.
  changes: Happening[];
};

export type LaneMark = "down" | "now" | "maintenance" | "earlier" | "alerted";

export type Lane = {
  source_id: number;
  // Lines read in each hour; null before the host was watched.
  events: (number | null)[];
  marks: (LaneMark | null)[];
};

export type LanesBody = { first_hour_ms: number; hours: number; lanes: Lane[] };

export type TimelineBody = {
  first_hour_ms: number;
  hours: number;
  // What each hour's passes sent to the model.
  sent: number[];
};

export type TroubleIssue = {
  id: number;
  title: string;
  topic: string | null;
  source: Ref;
  stream: Ref | null;
  // The hours it was seen in, as offsets from the first, and how often in
  // each of them.
  seen: number[];
  counts?: number[];
  baseline_per_hour?: number | null;
  needs_from_ms?: number | null;
};

export type TroubleBody = {
  first_hour_ms: number;
  hours: number;
  issues: TroubleIssue[];
  maintenance: {
    id: number;
    words: string;
    source: Ref;
    seen: number[];
  }[];
};

export type Change = {
  kind: string;
  at_ms: number;
  source: Ref;
  stream: Ref | null;
  issue_id: number | null;
  title: string | null;
  topic: string | null;
  bucket: string | null;
  reason: string | null;
  image: string | null;
  from: string | null;
  to: string | null;
  since_ms: number | null;
};

export type ChangesBody = {
  since_ms: number;
  now_ms: number;
  more: boolean;
  changes: Change[];
};

export type AlertedIssue = {
  id: number;
  title: string;
  // Written by a model, so shown only as text.
  topic: string | null;
  status: string;
  resolved_ms: number | null;
  source: Ref;
  stream: Ref | null;
};

export type HandledAlert = {
  id: number;
  at_ms: number;
  sent_ms: number | null;
  issues: AlertedIssue[];
};

export type HandledBody = {
  first_hour_ms: number;
  hours: number;
  alerts: HandledAlert[];
  windows: MaintenanceWindow[];
};

export type SpendBody = {
  cap_usd: string | null;
  token_cap: number | null;
  spent_usd: string;
  spent_known: boolean;
  tokens: number;
};

export type Suggestion = {
  id: number;
  // The hub's own words, around names the hosts gave: shown as text.
  title: string;
  why: string;
  // Sent back with a decision, so that one made on a stale page is refused.
  revision: number;
  undoable: boolean;
  said?: string;
};

export type SuggestionsBody = { open: Suggestion[]; open_total: number };

// The start of the first of the 24 clock hours the page draws.
export function firstHour(now: number): number {
  return now - (now % H) - 23 * H;
}

// What a problem is called: the model's name for it when it gave one, else
// the pattern's own title.
export function issueName(issue: {
  title: string;
  topic?: string | null;
}): string {
  const topic = issue.topic ?? "";
  return topic !== "" ? topic : issue.title;
}

export function whereOf(source: Ref, stream: Ref | null): string {
  return stream === null ? source.name : `${stream.name} on ${source.name}`;
}

const WORDS = [
  "Nothing",
  "One",
  "Two",
  "Three",
  "Four",
  "Five",
  "Six",
  "Seven",
  "Eight",
  "Nine",
];

// How many things need the owner, as the hub tells them; a hub from before
// it counted things gives its needs.
export function thingsOf(verdict: Verdict): number {
  return verdict.things ?? verdict.needs;
}

// `doubt` is that something keeps Panoptes from being sure that nothing does.
export function sentence(verdict: Verdict, doubt = false): string {
  switch (verdict.state) {
    case "quiet":
      return doubt
        ? "Nothing needs you, as far as Panoptes can tell."
        : "Nothing needs you.";
    case "attention": {
      const things = Math.max(1, thingsOf(verdict));
      if (things === 1) return "One thing needs you.";
      return `${WORDS[things] ?? count(things)} things need you.`;
    }
    case "reading":
      return "Reading your hosts.";
    case "empty":
      return "Not watching anything yet.";
  }
}

const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

// "Thursday 3 December", for the day the page is of.
export function dayName(now: number): string {
  const at = new Date(now);
  return `${WEEKDAYS[at.getDay()] ?? ""} ${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
}

// Which digest takes what can wait: by its time alone within a day, else
// with its date.
export function digestWords(ms: number | null, now: number): string {
  if (ms === null) return "the next digest";
  const when = ms - now < DAY ? clock(ms, ms) : clock(ms, now);
  return `the digest at ${when}`;
}

const REASONS: Record<string, [Kind, string]> = {
  unreachable: ["serious", "Out of reach"],
  hard_rule: ["serious", "Serious"],
  worse: ["needs", "Worse"],
  urgent: ["needs", "Urgent"],
  returned: ["needs", "Came back"],
  new: ["needs", "New"],
  untriaged: ["needs", "Not assessed yet"],
  unread: ["needs", "Not read"],
  silent: ["needs", "Silent"],
};

// A reason the hub added after this page was built still needs the owner.
function reasonState(reason: string): [Kind, string] {
  return Object.hasOwn(REASONS, reason)
    ? (REASONS[reason] as [Kind, string])
    : ["needs", "Needs you"];
}

// The reason of an issue the needs list did not reach, from its own row.
function rowReason(issue: IssueRow): string {
  if (issue.hard_rule) return "hard_rule";
  return Object.hasOwn(REASONS, issue.status) ? issue.status : "";
}

export type NeedBlock = {
  key: string;
  kind: "issue" | "host" | "stream" | "fold";
  state: [Kind, string];
  serious: boolean;
  source: Ref;
  where: string;
  sinceMs: number;
  alertSentMs: number | null;
  name: string;
  href: string;
  // The issue whose assessment the block reads, where it has one.
  issueId: number | null;
  lead: IssueRow | null;
  summary: string | null;
  // Every issue the block's Resolve and Mute act on.
  ids: number[];
  // The other issues told with it: they began with it.
  others: { id: number; name: string; where: string }[];
  // Evidence ties the block's own problem to the others, so that they may stop
  // with it; without it they are only said to have begun together.
  tied: boolean;
  // Its last 24 clock hours and its usual rate, where the hub gave them.
  values: number[] | null;
  usual: number | null;
};

function hostBlock(need: Need): NeedBlock {
  const stream = need.reason === "unread" ? need.stream : null;
  return {
    key: `${need.reason}:${String(need.source.id)}:${String(stream?.id ?? 0)}`,
    kind: stream === null ? "host" : "stream",
    state: reasonState(need.reason),
    serious: need.reason === "unreachable",
    source: need.source,
    where: whereOf(need.source, stream),
    sinceMs: need.since_ms,
    alertSentMs: need.alert_sent_ms,
    name:
      stream === null
        ? `${need.source.name} cannot be reached`
        : `${stream.name} on ${need.source.name} could not be read`,
    href: `/hosts/${String(need.source.id)}`,
    issueId: need.issue_id,
    lead: null,
    // The source's own words for why, shown as text.
    summary: need.error,
    ids: [],
    others: [],
    tied: false,
    values: null,
    usual: null,
  };
}

// The needs as the dashboard lists them, for while the problems are not read:
// each is a block with what the list knows of it.
function listedBlock(need: Need): NeedBlock {
  const [kind, word] = reasonState(need.reason);
  const one = need.issue_id;
  return {
    key:
      one === null ? `fold:${need.fold ?? need.title}` : `issue:${String(one)}`,
    kind: one === null ? "fold" : "issue",
    state: [kind, word],
    serious: kind === "serious",
    source: need.source,
    where: whereOf(need.source, need.stream),
    sinceMs: need.since_ms,
    alertSentMs: need.alert_sent_ms,
    name: issueName(need),
    href: one === null ? "/issues" : `/issues/${String(one)}`,
    issueId: one,
    lead: null,
    summary: need.summary,
    ids: one === null ? [] : [one],
    others: [],
    tied: false,
    values: null,
    usual: null,
  };
}

function isHostNeed(need: Need): boolean {
  return need.reason === "unreachable" || need.reason === "unread";
}

// What needs the owner, one block for each thing, in the hub's order with
// what is serious first: a host out of reach, a stream not read, and the
// problems, those whose issues began together told as one.
export function needBlocks(
  needs: Need[],
  problems: Problem[] | null,
  stories: Story[],
): NeedBlock[] {
  const hosts = needs.filter(isHostNeed).map(hostBlock);
  if (problems === null) {
    return serialFirst([
      ...hosts,
      ...needs.filter((need) => !isHostNeed(need)).map(listedBlock),
    ]);
  }
  // A host's own issue for being out of reach is told by the host's block.
  const told = new Set(hosts.map((block) => block.issueId));
  const own = problems.filter((p) => !p.ids.some((id) => told.has(id)));
  const storyOf = new Map<number, Story>();
  for (const story of stories) {
    for (const member of story.members) storyOf.set(member.issue_id, story);
  }
  const reasons = new Map<number, Need>();
  for (const need of needs) {
    if (need.issue_id !== null) reasons.set(need.issue_id, need);
  }
  // Problems that share a story are one thing, as the hub counts them.
  const groups: { problems: Problem[]; stories: Set<Story> }[] = [];
  for (const problem of own) {
    const mine = new Set<Story>();
    const reason = reasons.get(problem.lead.id)?.reason;
    // A crash is news of its own, whatever else a drop of the network set off.
    const [kind] = reasonState(reason ?? rowReason(problem.lead));
    for (const id of problem.ids) {
      const story = storyOf.get(id);
      if (story === undefined || (story.drop && kind === "serious")) continue;
      mine.add(story);
    }
    const joined = groups.filter((group) =>
      [...mine].some((story) => group.stories.has(story)),
    );
    const [first, ...rest] = joined;
    if (first === undefined) {
      groups.push({ problems: [problem], stories: mine });
      continue;
    }
    first.problems.push(problem);
    for (const story of mine) first.stories.add(story);
    for (const other of rest) {
      first.problems.push(...other.problems);
      for (const story of other.stories) first.stories.add(story);
      groups.splice(groups.indexOf(other), 1);
    }
  }
  const blocks = groups.map((group): NeedBlock => {
    const [head, ...more] = group.problems;
    // A group is made with its first problem.
    const lead = (head as Problem).lead;
    const need = reasons.get(lead.id);
    const state = reasonState(need?.reason ?? rowReason(lead));
    const ids = group.problems.flatMap((p) => p.ids);
    const others = more.map((p) => ({
      id: p.lead.id,
      name: issueName(p.lead),
      where: whereOf(p.lead.source, p.lead.stream),
    }));
    const held = new Set(ids);
    // Hosts lost together are the news while several things need the owner for
    // it; one thing left is told as itself, since the network is back and it is
    // not. What else began then can be a hundred issues, so only those that
    // need the owner are listed and acted on.
    const drop = [...group.stories].find((story) => story.drop) ?? null;
    if (drop !== null && more.length > 0) {
      return {
        key: `story:${String(drop.id)}`,
        kind: "issue",
        state: ["needs", "Hosts lost together"],
        serious: false,
        source: lead.source,
        where: (drop.hosts ?? []).join(", "),
        sinceMs: drop.began_ms ?? need?.since_ms ?? lead.first_seen_ms,
        alertSentMs: need?.alert_sent_ms ?? lead.alert_sent_ms,
        name: drop.title,
        href: `/issues/${String(lead.id)}`,
        issueId: null,
        lead: null,
        summary: drop.drop?.join(" ") ?? null,
        ids,
        others: group.problems.map((p) => ({
          id: p.lead.id,
          name: issueName(p.lead),
          where: whereOf(p.lead.source, p.lead.stream),
        })),
        tied: false,
        values: null,
        usual: null,
      };
    }
    for (const story of group.stories) {
      if (story.drop) continue;
      for (const member of story.members) {
        if (!member.shown || held.has(member.issue_id)) continue;
        held.add(member.issue_id);
        ids.push(member.issue_id);
        others.push({
          id: member.issue_id,
          name: member.title,
          where: whereOf(member.source, member.stream),
        });
      }
    }
    return {
      key: `issue:${String(lead.id)}`,
      kind: "issue",
      state,
      serious: state[0] === "serious",
      source: lead.source,
      where: whereOf(lead.source, lead.stream),
      sinceMs: need?.since_ms ?? lead.first_seen_ms,
      alertSentMs: lead.alert_sent_ms,
      name: issueName(lead),
      href: `/issues/${String(lead.id)}`,
      issueId: lead.id,
      lead,
      summary: lead.summary,
      ids,
      others,
      tied:
        group.stories.size > 0 &&
        [...group.stories].every(
          (story) =>
            story.link === "caused" &&
            story.cause_issue_id != null &&
            (head as Problem).ids.includes(story.cause_issue_id),
        ),
      values: (head as Problem).last_day,
      usual: (head as Problem).baseline_per_hour,
    };
  });
  return serialFirst([...hosts, ...blocks]);
}

function serialFirst(blocks: NeedBlock[]): NeedBlock[] {
  return [
    ...blocks.filter((block) => block.serious),
    ...blocks.filter((block) => !block.serious),
  ];
}

// The clock hours under a day's bars: every sixth, and the current one.
export function dayTicks(first: number): BarTick[] {
  return [0, 6, 12, 18, 23].map((at) => ({
    at,
    words: at === 23 ? "now" : clock(first + at * H, first + at * H),
  }));
}

function hourOf(ms: number, first: number): number | null {
  const at = Math.floor((ms - first) / H);
  return at >= 0 && at < 24 ? at : null;
}

// The most marks a block's bars carry, so that their words stay apart.
const MAX_MARKS = 3;

function changeWords(change: Happening): string | null {
  switch (change.kind) {
    case "updated":
      return "Update";
    case "image_changed":
      return "Image changed";
    case "created":
      return "Started again";
    default:
      return null;
  }
}

// The first hour of the 24 in which the block needed the owner.
export function neededFrom(block: NeedBlock, first: number): number {
  return Math.min(23, Math.max(0, Math.floor((block.sinceMs - first) / H)));
}

// What happened in the block's 24 hours, on the hour it happened and with its
// time: a change to the stream, the alert, and the run a routine missed.
export function needMarks(
  block: NeedBlock,
  detail: IssueDetail | null,
  first: number,
): BarMark[] {
  const found: (BarMark & { ms: number })[] = [];
  const add = (ms: number | null, words: string | null) => {
    if (ms === null || words === null) return;
    const at = hourOf(ms, first);
    if (at === null) return;
    found.push({ at, words: `${words}, ${clock(ms, ms)}`, ms });
  };
  for (const change of detail?.changes ?? []) {
    add(change.at_ms, changeWords(change));
  }
  // The row does not say which check an observation is of, so a missed run is
  // told by the title the hub itself writes for one.
  const lead = block.lead;
  if (lead?.kind === "observation" && lead.title.endsWith(" was missed")) {
    add(block.sinceMs, "Run missed");
  }
  add(block.alertSentMs, "Alert");
  return found
    .sort((a, b) => b.ms - a.ms)
    .slice(0, MAX_MARKS)
    .map(({ at, words }) => ({ at, words }));
}

// How often it is seen now: the last whole hour, or the current one once it
// has seen more.
export function rateNow(lastDay: number[]): number {
  const current = lastDay[lastDay.length - 1] ?? 0;
  const before = lastDay[lastDay.length - 2] ?? 0;
  return Math.max(current, before);
}

// How a known problem is going, beside its place: against its usual rate
// where it has one, else how often or when it was last seen.
export function trendWords(problem: Problem, now: number): string {
  if (problem.lead.kind === "observation") {
    return `Since ${clock(problem.first_seen_ms, now)}`;
  }
  const seen = rateNow(problem.last_day);
  if (seen === 0) return `Last seen ${clock(problem.last_seen_ms, now)}`;
  const usual = problem.baseline_per_hour ?? 0;
  if (usual <= 0) return `${count(seen)} an hour, with no usual rate yet`;
  const ratio = seen / usual;
  if (ratio <= 1.6) return "As usual";
  const times = ratio >= 10 ? count(Math.round(ratio)) : ratio.toFixed(1);
  return `${times} times its usual rate`;
}

// When the owner last looked, as a heading's aside says it.
export function lookedWords(ms: number, now: number): string {
  const at = new Date(ms);
  const time = clock(ms, ms);
  const today = new Date(now);
  const yesterday = new Date(
    today.getFullYear(),
    today.getMonth(),
    today.getDate() - 1,
  );
  if (at.toDateString() === today.toDateString()) return `Today at ${time}`;
  if (at.toDateString() === yesterday.toDateString()) {
    return `Yesterday at ${time}`;
  }
  return dayAt(ms, now);
}

export type Stage = {
  key: string;
  n: number;
  name: string;
  // What fell away after it, in words.
  fell: string;
  href: string;
};

function were(n: number): string {
  return n === 1 ? "1 was" : `${count(n)} were`;
}

// The day's lines as six stages, each no wider than the one before where the
// hub's counts allow. `alerts` names what the day's alerts were about.
export function stagesOf(
  pipeline: Pipeline,
  digest: string,
  alerts: string[],
): Stage[] {
  const read = pipeline.events_read;
  const look = pipeline.candidates;
  const ignored = pipeline.ignored_events ?? 0;
  const known = pipeline.known_events ?? 0;
  const fresh = Math.max(0, look - ignored - known);
  const sent = pipeline.triaged;
  // What a verdict put in the digest or alerted on.
  const told = pipeline.digest_items + pipeline.alerts;
  const routine = Math.max(0, read - look);
  const [first, ...rest] = alerts;
  return [
    {
      key: "read",
      n: read,
      name: "Lines read",
      fell:
        read === 0
          ? "No line has been read yet today."
          : `${were(routine)} routine: below the level Panoptes watches, and nothing that reads badly.`,
      href: "/logs",
    },
    {
      key: "look",
      n: look,
      name: "Worth a look",
      fell: `${count(ignored)} matched one of your ignore rules. ${were(known)} of patterns seen before with nothing new.`,
      href: "/tuning/rules",
    },
    {
      key: "new",
      n: fresh,
      name: "New or changed",
      fell: `Grouped by pattern into issues, ${count(pipeline.new_issues)} of them new today.`,
      href: "/logs",
    },
    {
      key: "sent",
      n: sent,
      name:
        sent === 1 ? "Pattern sent to the model" : "Patterns sent to the model",
      fell:
        sent === 0
          ? "Nothing left your network."
          : "What it judged harmless was set aside.",
      href: "/issues?tab=aside",
    },
    {
      key: "told",
      n: told,
      name: "Worth telling you",
      fell:
        pipeline.digest_items === 0
          ? "Nothing is waiting for the digest."
          : `${count(pipeline.digest_items)} can wait for ${digest}.`,
      href: "/issues?tab=ongoing",
    },
    {
      key: "alerts",
      n: pipeline.alerts,
      name: pipeline.alerts === 1 ? "Alert sent" : "Alerts sent",
      fell:
        pipeline.alerts === 0
          ? "Nothing needed an alert."
          : first === undefined
            ? "Each is on the issue it was about."
            : rest.length === 0
              ? `For ${first}.`
              : `For ${first} and ${count(rest.length)} more.`,
      href: "/issues",
    },
  ];
}

export const SIEVE_WIDTH = 600;
// A band across the page: the drawing's shape is the same most days, so it
// takes little of it.
export const SIEVE_HEIGHT = 34;

// How tall a stage is drawn: on a cube-root scale, so that the alerts still
// show beside a hundred thousand lines.
export function sieveHeight(n: number, first: number): number {
  if (n <= 0 || first <= 0) return 0;
  return Math.max(2.5, SIEVE_HEIGHT * Math.cbrt(Math.min(1, n / first)));
}

// What the day's alerts were about, the newest first, from the hours the
// handled list covers.
export function alertNames(
  handled: HandledBody | null,
  since: number,
): string[] {
  if (handled === null) return [];
  return handled.alerts
    .filter((alert) => (alert.sent_ms ?? alert.at_ms) >= since)
    .flatMap((alert) => {
      const [first] = alert.issues;
      if (first === undefined) return [];
      return [`${issueName(first)} on ${first.source.name}`];
    });
}

export type HandledRow = {
  key: string;
  about: "alert" | "container" | "change";
  at: number;
  time: string;
  title: string;
  note: string;
  href: string;
};

function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1);
}

function windowNote(w: MaintenanceWindow, now: number): string {
  if (!w.settled) {
    return `Holding alerts until ${clock(w.holds_until_ms, now)}.`;
  }
  const began = plural(w.began, "issue");
  if (w.still === 0) return `${began} began and stopped with it. No alert.`;
  return `${began} began with it, ${count(w.still)} still going.`;
}

const DAY_NAMES = WEEKDAYS;

// Today by its time, else this week by its day.
export function resolvedWhen(ms: number, nowMs: number): string {
  const at = new Date(ms);
  const now = new Date(nowMs);
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (ms >= today.getTime()) return clock(ms, nowMs);
  if (ms >= today.getTime() - 6 * DAY) return DAY_NAMES[at.getDay()] ?? "";
  return clock(ms, nowMs);
}

// What was dealt with without the owner: each window of maintenance, which
// opens the issues it explained, and each alert whose issues have all
// resolved since, which opens the first of them; newest first.
export function handledRows(body: HandledBody, now: number): HandledRow[] {
  const rows: HandledRow[] = body.windows.map((w) => {
    const at =
      w.events.length === 0
        ? w.start_ms
        : Math.min(...w.events.map((e) => e.at_ms));
    return {
      key: `window:${String(w.id)}`,
      about:
        w.events.length > 0 &&
        w.events.every((e) => e.kind.startsWith("container_"))
          ? "container"
          : "change",
      at: w.start_ms,
      time: clock(at, now),
      title: w.words,
      note: windowNote(w, now),
      href: `/issues?maintenance=${String(w.id)}`,
    };
  });
  for (const alert of body.alerts) {
    const [first, ...rest] = alert.issues;
    if (first === undefined) continue;
    if (alert.issues.some((i) => i.status !== "resolved")) continue;
    const at = alert.sent_ms ?? alert.at_ms;
    const resolved = Math.max(...alert.issues.map((i) => i.resolved_ms ?? at));
    const more = rest.length > 0 ? ` and ${count(rest.length)} more` : "";
    rows.push({
      key: `alert:${String(alert.id)}`,
      about: "alert",
      at,
      time: clock(at, now),
      // No sent delivery means every one failed or was only logged.
      title: `${alert.sent_ms === null ? "Alert not delivered" : "Alert sent"}: ${lowerFirst(issueName(first))}${more}`,
      note:
        rest.length > 0
          ? `All resolved by ${resolvedWhen(resolved, now)}.`
          : `Resolved ${resolvedWhen(resolved, now)}.`,
      href: `/issues/${String(first.id)}`,
    });
  }
  return rows.sort((a, b) => b.at - a.at);
}

export type ChangeRow = {
  key: string;
  kind: Kind;
  word: string;
  // Names from the hosts, the logs and the model: shown as text.
  text: string;
  href: string;
  atMs: number;
};

export const ISSUE_CHANGES: Record<string, [Kind, string]> = {
  issue_new: ["ongoing", "New"],
  issue_worse: ["ongoing", "Worse"],
  issue_returned: ["ongoing", "Came back"],
  issue_stopped: ["quiet", "Stopped"],
  issue_resolved: ["resolved", "Resolved"],
};

// One change as a row: its state, what it was and where it leads. A kind the
// hub added after this page was built is left out.
export function changeRow(change: Change, index: number): ChangeRow | null {
  const host = change.source.name;
  const hostHref = `/hosts/${String(change.source.id)}`;
  const base = { key: `${change.kind}:${String(index)}`, atMs: change.at_ms };
  if (Object.hasOwn(ISSUE_CHANGES, change.kind)) {
    const [kind, word] = ISSUE_CHANGES[change.kind] as [Kind, string];
    // Amber only while the issue still needs the owner.
    const needs = change.bucket === "needs" && kind === "ongoing";
    return {
      ...base,
      kind: needs ? "needs" : kind,
      word,
      text: `${issueName({ title: change.title ?? "", topic: change.topic })}, ${whereOf(change.source, change.stream)}`,
      href:
        change.issue_id === null
          ? "/issues"
          : `/issues/${String(change.issue_id)}`,
    };
  }
  const service = change.stream?.name ?? "A service";
  const serviceHref =
    change.stream === null
      ? hostHref
      : `${hostHref}/services/${String(change.stream.id)}`;
  switch (change.kind) {
    case "service_new":
      return {
        ...base,
        kind: "ongoing",
        word: "New service",
        text: `${service} appeared on ${host}`,
        href: serviceHref,
      };
    case "service_gone":
      return {
        ...base,
        kind: "aside",
        word: "Gone",
        text: `${service} is no longer on ${host}`,
        href: hostHref,
      };
    case "service_updated":
      return {
        ...base,
        kind: "ongoing",
        word: "Updated",
        text:
          change.to === null || change.to === ""
            ? `${service} on ${host} was updated`
            : `${service} on ${host} moved to ${change.to}`,
        href: serviceHref,
      };
    case "service_silent":
      return {
        ...base,
        kind: "ongoing",
        word: "Silent",
        text: `${service} on ${host} has gone silent`,
        href: serviceHref,
      };
    case "host_unreachable":
      return {
        ...base,
        kind: "serious",
        word: "Out of reach",
        text: `${host} stopped answering`,
        href: hostHref,
      };
    case "host_back":
      return {
        ...base,
        kind: "ok",
        word: "Back",
        text: `${host} answers again`,
        href: hostHref,
      };
    default:
      return null;
  }
}

// How far back the changes may be asked for: the hub refuses more than eight
// days, and the two clocks may differ by a little.
const MAX_BACK_MS = 8 * DAY - 10 * 60_000;

// The time the changes are asked from: when the owner last looked, or a day
// back where that is not known; never later than the first of the 24 hours,
// whose updates the hosts' cells mark.
export function changesSince(looked: number | null, now: number): number {
  const first = firstHour(now);
  return Math.max(now - MAX_BACK_MS, Math.min(looked ?? first, first));
}

export type HostHours = {
  trouble: TroubleBody | null;
  lane: Lane | undefined;
  changes: Change[];
  first: number;
};

function namesOf(names: string[]): string {
  const shown = names.slice(0, 2).join("; ");
  const more = names.length - 2;
  return more > 0 ? `${shown} and ${count(more)} more` : shown;
}

// A host's 24 hours as cells: each the darkest of its issues by how far they
// were above their usual rate, amber in the hours one needed the owner,
// striped while the host was out of reach, hatched under maintenance and
// marked where a service was updated.
export function hostCells(sourceId: number, day: HostHours): StripCell[] {
  const issues = (day.trouble?.issues ?? []).filter(
    (issue) => issue.source.id === sourceId,
  );
  const windows = (day.trouble?.maintenance ?? []).filter(
    (w) => w.source.id === sourceId,
  );
  const updates = day.changes.filter(
    (change) =>
      change.kind === "service_updated" && change.source.id === sourceId,
  );
  return Array.from({ length: 24 }, (_, at): StripCell => {
    const start = day.first + at * H;
    let level: Level = 0;
    let amber = false;
    const names: string[] = [];
    for (const issue of issues) {
      const index = issue.seen.indexOf(at);
      if (index < 0) continue;
      const seen = issue.counts?.[index] ?? 1;
      const own = shade(seen, issue.baseline_per_hour ?? null);
      if (own > level) level = own;
      names.push(issueName(issue));
      const from = issue.needs_from_ms ?? null;
      if (from !== null && start + H > from) amber = true;
    }
    const mark = day.lane?.marks[at] ?? null;
    const down = mark === "down";
    const window = windows.find((w) => w.seen.includes(at));
    const maint = mark === "maintenance" || window !== undefined;
    const updated = updates.filter(
      (change) => change.at_ms >= start && change.at_ms < start + H,
    );
    const bits = [clock(start, start)];
    if (down) bits.push("Out of reach");
    if (maint) {
      bits.push(
        window === undefined ? "Maintenance" : `Maintenance: ${window.words}`,
      );
    }
    for (const change of updated) {
      const service = change.stream?.name ?? "A service";
      bits.push(
        change.to === null || change.to === ""
          ? `${service} was updated`
          : `${service} moved to ${change.to}`,
      );
    }
    if (names.length > 0) bits.push(namesOf(names));
    const cell: StripCell = {
      // A cell that needed the owner is the full amber, whatever its rate.
      level: amber ? 4 : level,
      tip: bits.length > 1 ? bits.join(". ") : `${bits[0] ?? ""}. Nothing seen`,
    };
    if (amber) cell.amber = true;
    if (down) cell.down = true;
    if (maint) cell.maint = true;
    if (updated.length > 0) cell.changed = true;
    return cell;
  });
}

// The lines every watched host read in each of the 24 hours.
export function linesByHour(lanes: Lane[], shown: Set<number>): number[] {
  const total = Array.from({ length: 24 }, () => 0);
  for (const lane of lanes) {
    if (!shown.has(lane.source_id)) continue;
    lane.events.forEach((events, at) => {
      if (at < 24) total[at] = (total[at] ?? 0) + (events ?? 0);
    });
  }
  return total;
}

// How tall the part sent to the model is drawn within an hour's bar, in per
// cent: on the funnel's cube-root scale, since a true share of thousands of
// lines would not show.
export function sentShare(sent: number, lines: number): number {
  if (sent <= 0 || lines <= 0) return 0;
  return Math.round(Math.cbrt(Math.min(1, sent / lines)) * 100);
}
