import { useEffect, useId, useState } from "preact/hooks";

import { api } from "../api";
import { clock, costText, count, plural } from "../format";
import type { MaintenanceWindow } from "../maintenance";
import { ModelLine } from "../model-status";
import { Link } from "../router";
import type { DashboardBody } from "./dashboard";
import { issueName, resolvedWhen } from "./timeline-model";

const DAY = 86_400_000;

type Named = { id: number; name: string };

export type AlertedIssue = {
  id: number;
  title: string;
  // Written by a model, so shown only as text.
  topic: string | null;
  kind: string;
  status: string;
  resolved_ms: number | null;
  role: "sent" | "cool_down";
  source: Named;
  stream: Named | null;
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

// Read beside the dashboard and again with each of its reads; a failed read
// keeps what was shown, and the list is left out until one succeeds.
export function useHandled(refresh: unknown): HandledBody | null {
  const [body, setBody] = useState<HandledBody | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<HandledBody>("GET", "/api/handled", undefined, controller.signal).then(
      (found) => {
        if (!controller.signal.aborted) setBody(found);
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [refresh]);
  return body;
}

type Row = {
  key: string;
  at: number;
  time: string;
  title: string;
  note: string;
  chosen: string;
};

function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1);
}

function windowNote(w: MaintenanceWindow, now: number): string {
  if (!w.settled)
    return `Holding alerts until ${clock(w.holds_until_ms, now)}.`;
  const began = plural(w.began, "issue");
  if (w.still === 0) return `${began} began and stopped with it. No alert.`;
  return `${began} began with it, ${count(w.still)} still going.`;
}

// What was dealt with without the owner: each window of maintenance, and each
// alert whose issues have all resolved since, newest first.
export function handledRows(body: HandledBody, now: number): Row[] {
  const rows: Row[] = body.windows.map((w) => {
    const at =
      w.events.length === 0
        ? w.start_ms
        : Math.min(...w.events.map((e) => e.at_ms));
    return {
      key: `window:${String(w.id)}`,
      at: w.start_ms,
      time: clock(at, now),
      title: w.words,
      note: windowNote(w, now),
      chosen: `window:${String(w.id)}`,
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
      at,
      time: clock(at, now),
      // No sent delivery means every one failed or was only logged.
      title: `${alert.sent_ms === null ? "Alert not delivered" : "Alert sent"}: ${lowerFirst(issueName(first))}${more}`,
      note:
        rest.length > 0
          ? `All resolved by ${resolvedWhen(resolved, now)}.`
          : `Resolved ${resolvedWhen(resolved, now)}.`,
      chosen: `issue:${String(first.id)}`,
    });
  }
  return rows.sort((a, b) => b.at - a.at);
}

// Which digest takes what can wait: by its time alone within a day, else
// with its date.
function digestWords(ms: number | null, now: number): string {
  if (ms === null) return "The next digest covers them";
  const when = ms - now < DAY ? clock(ms, ms) : clock(ms, now);
  return `The digest at ${when} covers them`;
}

// The day's figures: what can wait for the digest, the lines read, what was
// sent to the model and the alerts sent, over the timeline's 24 hours.
export function Day(props: {
  body: DashboardBody;
  handled: HandledBody | null;
  now: number;
  onChoose: (chosen: string) => void;
}) {
  const id = useId();
  const rows =
    props.handled === null ? [] : handledRows(props.handled, props.now);
  const { pipeline, model } = props.body;
  const waiting = props.body.can_wait.length + props.body.can_wait_more;
  const unused = model.state !== "on" && model.sentence !== null;
  const cost = costText(pipeline.model_cost_usd, pipeline.model_cost_known);
  return (
    <section class="ov-panel ov-day" aria-labelledby={id}>
      <h2 id={id}>
        Handled today <small>without you</small>
      </h2>
      {rows.length > 0 && (
        <ul class="ov-handled">
          {rows.map((row) => (
            <li key={row.key}>
              <button
                type="button"
                onClick={() => {
                  props.onChoose(row.chosen);
                }}
              >
                <time>{row.time}</time>
                <span>
                  {row.title}
                  <small>{row.note}</small>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <div class="ov-waits">
        {waiting > 0 ? (
          <>
            <b>{count(waiting)} can wait</b>
            <Link href="/issues?severity=digest">
              {digestWords(props.body.next_digest_ms, props.now)}
            </Link>
          </>
        ) : (
          <span>Nothing is waiting for the digest.</span>
        )}
      </div>
      <div class="ov-figs">
        <span>
          <b>{count(pipeline.events_read)}</b>lines read
        </span>
        <span>
          <b>{count(pipeline.triaged)}</b>sent to the model
        </span>
        <span>
          <b>{count(pipeline.alerts)}</b>
          {pipeline.alerts === 1 ? "alert sent" : "alerts sent"}
        </span>
      </div>
      {unused ? (
        <div class="ov-offnet">
          <ModelLine status={model} />
        </div>
      ) : (
        <p class="ov-offnet">
          {pipeline.triaged > 0
            ? `Only the ${count(pipeline.triaged)} new patterns left your network, at a cost of ${cost}.`
            : "Nothing left your network."}
        </p>
      )}
    </section>
  );
}
