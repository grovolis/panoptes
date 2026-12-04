import { StoryPart } from "../issues/story-part";
import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, plural } from "../format";
import type { IssueDetail } from "../issues/issue";
import { maintenanceHref, type MaintenanceWindow } from "../maintenance";
import { Link } from "../router";
import { useToast } from "../toast";
import { Button, CopyButton, messageOf } from "../ui";
import {
  issueName,
  issueTail,
  issueType,
  recurring,
  stateWord,
  TYPE_NAMES,
  type TimelineBody,
  type TimelineIssue,
} from "./timeline-model";

const DAY = 86_400_000;
const MUTE_MINUTES = 1440;

export function time(ms: number): string {
  const at = new Date(ms);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
}

export type Step = [string, string];

// What the hub knows of how the issue went, as a few figures.
export function trail(
  issue: TimelineIssue,
  first: number,
  now: number,
): Step[] {
  const steps: Step[] = [];
  if (issue.kind === "observation") {
    steps.push([clock(issue.first_seen_ms, now), "first found"]);
    steps.push([
      count(issue.count),
      issue.count === 1 ? "read found it" : "reads found it",
    ]);
  } else {
    steps.push([count(issue.count), issue.count === 1 ? "line" : "lines"]);
    const days = Math.round((now - issue.first_seen_ms) / DAY);
    steps.push([
      "1",
      issue.first_seen_ms >= first
        ? `pattern, new at ${clock(issue.first_seen_ms, now)}`
        : `pattern, known for ${plural(Math.max(1, days), "day")}`,
    ]);
  }
  if (issue.alert_sent_ms === null) steps.push(["0", "alerts"]);
  else steps.push([clock(issue.alert_sent_ms, now), "alert sent"]);
  if (issue.status === "resolved") {
    steps.push([
      clock(issue.resolved_ms ?? issue.last_seen_ms, now),
      "resolved",
    ]);
  }
  return steps;
}

function Trail(props: { steps: Step[] }) {
  return (
    <ol class="chosen-trail">
      {props.steps.map(([figure, words]) => (
        <li key={words}>
          <b>{figure}</b>
          {words}
        </li>
      ))}
    </ol>
  );
}

export type Read =
  | { state: "reading" }
  | { state: "failed"; message: string }
  | { state: "read"; issue: IssueDetail };

export function useDetail(id: number, refresh: number): Read {
  const [read, setRead] = useState<Read>({ state: "reading" });
  useEffect(() => {
    const controller = new AbortController();
    let left = false;
    api<IssueDetail>(
      "GET",
      `/api/issues/${String(id)}`,
      undefined,
      controller.signal,
    ).then(
      (issue) => {
        if (!left) setRead({ state: "read", issue });
      },
      (caught: unknown) => {
        if (!left) setRead({ state: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      left = true;
      controller.abort();
    };
  }, [id, refresh]);
  return read;
}

function ChosenIssue(props: {
  issue: TimelineIssue;
  first: number;
  now: number;
  onChanged: () => void;
}) {
  const { issue, first, now } = props;
  const [refresh, setRefresh] = useState(0);
  const read = useDetail(issue.id, refresh);
  const toast = useToast();
  const busy = useRef(false);
  const type = issueType(issue);
  const need = issue.bucket === "needs";
  const where =
    issue.stream === null
      ? issue.source.name
      : `${issue.source.name}, ${issue.stream.name}`;
  const when =
    need || recurring(issue, first)
      ? issueTail(issue, first, now)
      : `Since ${clock(issue.first_seen_ms, now)}`;
  const path = `/api/issues/${String(issue.id)}`;
  const detail = read.state === "read" ? read.issue : null;
  const said = detail?.assessment ?? null;
  const say = [said?.summary, said?.cause].filter(
    (part): part is string => typeof part === "string" && part !== "",
  );
  const samples = [...(detail?.samples ?? [])].sort(
    (a, b) => b.at_ms - a.at_ms,
  );

  function act(
    what: string,
    body: unknown,
    done: string,
    undo: string,
    back: string,
  ) {
    if (busy.current) return;
    busy.current = true;
    api("POST", `${path}/${what}`, body)
      .then(
        () => {
          toast(done, () => {
            void api("POST", `${path}/${undo}`).then(props.onChanged, () => {
              toast("That could not be undone.");
            });
            toast(back);
          });
          setRefresh((n) => n + 1);
          props.onChanged();
        },
        (caught: unknown) => {
          toast(messageOf(caught));
        },
      )
      .finally(() => {
        busy.current = false;
      });
  }

  return (
    <>
      <div class="chosen-top">
        <span class={`chosen-type t-${type}`}>{TYPE_NAMES[type]}</span>
        <span>{where}</span>
        <span>{when}</span>
        <span class={need ? "chosen-pill need" : "chosen-pill"}>
          {stateWord(issue)}
        </span>
      </div>
      <h2>{issueName(issue)}</h2>
      {read.state === "failed" ? (
        <p class="chosen-say muted">{read.message}</p>
      ) : (
        <p class="chosen-say">
          {detail === null
            ? "Reading what Panoptes made of it."
            : say.length > 0
              ? say.join(" ")
              : "Not assessed yet."}
        </p>
      )}
      <Trail steps={trail(issue, first, now)} />
      {samples.length > 0 && (
        <div class="chosen-lines">
          {samples.map((sample) => (
            <div key={`${String(sample.at_ms)}-${sample.slot}`}>
              <span>{time(sample.at_ms)}</span>
              {issue.stream !== null && <span>{issue.stream.name}</span>}
              {sample.text}
            </div>
          ))}
        </div>
      )}
      <StoryPart story={issue.story} />
      <div class="chosen-acts">
        {need && (
          <>
            <Button
              primary
              onClick={() => {
                act("resolve", undefined, "Resolved.", "reopen", "Reopened.");
              }}
            >
              Resolve
            </Button>
            <Button
              onClick={() => {
                act(
                  "mute",
                  { for_minutes: MUTE_MINUTES },
                  "Muted for a day.",
                  "unmute",
                  "Unmuted.",
                );
              }}
            >
              Mute
            </Button>
          </>
        )}
        <Link class="btn" href={`/issues/${String(issue.id)}`}>
          Open the issue
        </Link>
        {issue.stream !== null && (
          <Link class="btn" href={`/logs?stream=${String(issue.stream.id)}`}>
            See these lines in Logs
          </Link>
        )}
        {typeof detail?.agent_details === "string" && (
          <CopyButton
            text={detail.agent_details}
            label="Copy details for your agent"
            copied="Copied the details for your agent."
          />
        )}
      </div>
    </>
  );
}

export function beganAt(window: MaintenanceWindow): number {
  if (window.events.length === 0) return window.start_ms;
  return Math.min(...window.events.map((e) => e.at_ms));
}

// What became of what began with a window of maintenance.
export function windowSay(w: MaintenanceWindow, now: number): string {
  if (!w.settled) {
    return `Alerts are held back until ${clock(w.holds_until_ms, now)}, while what began with it settles.`;
  }
  if (w.still === 0) {
    return `${plural(w.began, "issue")} began with it and every one stopped, which is what maintenance looks like, so no alert was sent.`;
  }
  return `${plural(w.began, "issue")} began with it; ${count(w.stopped)} stopped and ${count(w.still)} are still open.`;
}

export function windowSteps(w: MaintenanceWindow): Step[] {
  const steps: Step[] = [
    [count(w.began), w.began === 1 ? "issue began" : "issues began"],
    [count(w.stopped), "stopped"],
  ];
  if (w.still > 0) steps.push([count(w.still), "still open"]);
  return steps;
}

function ChosenWindow(props: { window: MaintenanceWindow; now: number }) {
  const { window: w, now } = props;
  const host = w.events[0]?.host ?? "";
  const say = windowSay(w, now);
  const steps = windowSteps(w);
  return (
    <>
      <div class="chosen-top">
        <span class="chosen-type t-mnt">Maintenance</span>
        <span>{host}</span>
        <span>{clock(beganAt(w), now)}</span>
        <span class="chosen-pill">
          {w.settled ? "Explained" : "Holding alerts"}
        </span>
      </div>
      <h2>{w.words}</h2>
      <p class="chosen-say">{say}</p>
      <Trail steps={steps} />
      {w.events.length > 0 && (
        <div class="chosen-lines">
          {w.events.map((e) => (
            <div key={`${String(e.at_ms)}-${e.words}`}>
              <span>{time(e.at_ms)}</span>
              <span>{e.host}</span>
              {e.words}
            </div>
          ))}
        </div>
      )}
      <div class="chosen-acts">
        <Link class="btn" href={maintenanceHref(w.id)}>
          {`Show the ${plural(w.began, "issue")}`}
        </Link>
      </div>
    </>
  );
}

// The panel under the timeline: the chosen bar's assessment, how it went and
// its log lines, or the chosen band's maintenance.
export function Chosen(props: {
  chosen: string | null;
  timeline: TimelineBody | null;
  windows: MaintenanceWindow[];
  now: number;
  onChanged: () => void;
}) {
  const [kind, raw] = props.chosen?.split(":") ?? [];
  const id = Number(raw);
  const first = props.timeline?.first_hour_ms ?? props.now;
  const issue =
    kind === "issue"
      ? props.timeline?.issues.find((i) => i.id === id)
      : undefined;
  const window =
    kind === "window" ? props.windows.find((w) => w.id === id) : undefined;
  return (
    <section class="ov-panel chosen" aria-live="polite">
      {issue !== undefined ? (
        <ChosenIssue
          key={issue.id}
          issue={issue}
          first={first}
          now={props.now}
          onChanged={props.onChanged}
        />
      ) : window !== undefined ? (
        <ChosenWindow window={window} now={props.now} />
      ) : (
        <div class="chosen-empty">
          <b>Nothing is selected.</b>
          Choose a bar on the timeline to read what Panoptes made of it, and the
          log lines behind it.
        </div>
      )}
    </section>
  );
}
