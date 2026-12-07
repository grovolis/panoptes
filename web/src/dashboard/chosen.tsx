import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, plural } from "../format";
import type { IssueDetail } from "../issues/issue";
import type { MaintenanceWindow } from "../maintenance";
import { messageOf } from "../ui";
import type { TimelineIssue } from "./timeline-model";

// What the Issues pages still read of the overview's old panel, until their
// own step rebuilds them.

const DAY = 86_400_000;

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
