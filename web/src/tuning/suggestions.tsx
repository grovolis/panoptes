import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { ago, clock, count } from "../format";
import { useToast } from "../toast";
import { ErrorAlert, messageOf } from "../ui";
import {
  evidenceOf,
  inTitle,
  type ProposedBy,
  scope,
  type Status,
  type Suggestion,
} from "./evidence";
import { Act, Empty, Failed, Reading } from "./parts";
import { useRead } from "./read";
import type { Rule } from "./rule";

type Listing = {
  open: Suggestion[];
  open_total: number;
  recent: Suggestion[];
  notes: string[];
};

type Decision = "accept" | "dismiss";

const DONE: Record<Decision, string> = {
  accept: "Accepted.",
  dismiss: "Dismissed.",
};

const DECIDED: Record<Exclude<Status, "open">, string> = {
  accepted: "Accepted",
  dismissed: "Dismissed",
  expired: "Expired",
  undone: "Undone",
};

// Where each kind of suggestion comes from.
const FROM: Record<string, string> = {
  quiet_hours: "From its rhythm",
  calibration: "From what you did with its alerts",
  routine: "From its schedule",
  fact: "From your reasons",
  upgrade: "From an upgrade",
  reflection: "From the week’s review",
  stale_rule: "From a rule gone quiet",
  stale_fact: "From a fact gone unused",
};

const STILL_ALERT =
  "Crashes, running out of memory, failing health checks and losing contact still alert at once.";

function path(id: number, what: string): string {
  return `/api/suggestions/${String(id)}/${what}`;
}

function from(view: Suggestion): string {
  const kind = view.kind.startsWith("mcp_")
    ? "From an assistant"
    : (FROM[view.kind] ?? "From Panoptes");
  const where = scope(view);
  const said = `suggested ${clock(view.created_ms)}`;
  return where === null ? `${kind}, ${said}` : `${kind}, ${where}, ${said}`;
}

function removes(view: Suggestion): boolean {
  const action = view.proposal?.action;
  return view.kind === "stale_fact" || action === "remove";
}

// What accepting does, for the kinds this page knows. The hub's own sentence
// says only why each was suggested, except for an assistant's proposal,
// whose sentence says what accepting does and is shown as it is.
function effect(view: Suggestion): string | null {
  const stream = view.stream?.name ?? "this stream";
  const pin = view.proposal?.pin;
  switch (view.kind) {
    case "quiet_hours":
      return `Alerts from ${stream} in these hours wait until they end, and a problem not seen in their last quarter of an hour is resolved without one if its logs can be read then. ${STILL_ALERT}`;
    case "routine":
      return "Panoptes expects each run. One that does not come is told in the digest, which you can change to an alert under Routines, and one that runs far longer than usual is looked at like any other issue.";
    case "stale_rule":
      return "The rule is removed. What it ignored can raise issues again from the next read.";
    case "stale_fact":
      return "The fact is removed, and triage is no longer given it.";
    case "calibration":
    case "reflection":
    case "fact":
    case "upgrade":
      break;
    default:
      return null;
  }
  if (pin === "digest") {
    return `Log issues from ${stream} go to the digest and no longer alert. ${STILL_ALERT} You can change it under Severity.`;
  }
  if (pin === "alert") {
    return `Every log issue from ${stream} alerts. You can change it under Severity.`;
  }
  if (removes(view)) {
    return "The fact is removed, and triage is no longer given it.";
  }
  if (typeof view.proposal?.text === "string") {
    return `Triage is given this fact with every problem it assesses on ${scope(view) ?? "the hub"}.`;
  }
  return null;
}

// The words a suggestion would apply, unless its title already says them
// whole. The issue an assistant would settle or mute is linked beside the
// card instead.
function quoted(view: Suggestion): string | null {
  const said = applied(view);
  return said === null || inTitle(view, said) ? null : said;
}

function applied(view: Suggestion): string | null {
  if (view.kind.startsWith("mcp_")) {
    for (const said of [view.proposal?.text, view.proposal?.pattern]) {
      if (typeof said === "string" && said !== "") return said;
    }
    return null;
  }
  const text = view.proposal?.text;
  if (typeof text !== "string") return null;
  if (view.kind === "fact" || view.kind === "upgrade") return text;
  const action = view.proposal?.action;
  if (view.kind === "reflection" && (action === "add" || action === "remove"))
    return text;
  return null;
}

function ProposedLine(props: { by: ProposedBy | null; short?: boolean }) {
  const by = props.by;
  if (by === null) return null;
  const name = by.name ?? "an assistant";
  if (props.short === true) return <span>Proposed by {name}</span>;
  return (
    <>
      <p>Proposed by {name}</p>
      {by.reason !== null && <p>Its reason: “{by.reason}”</p>}
    </>
  );
}

// The open suggestions, each with what it was made from beside it where that
// adds to what the card says, and under them the ones decided in the last
// week.
export function Suggestions(props: {
  onChanged?: () => void;
  onCount?: (open: number) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { shown, load, change } = useRead<Listing>("/api/suggestions", busy);
  const [rules, setRules] = useState<Rule[] | null>(null);
  const toast = useToast();
  const live = useRef(true);
  // The props as they are now, for an Undo pressed after the page has moved.
  const current = useRef(props);
  current.current = props;
  const accepts = useRef(new Map<number, HTMLButtonElement>());
  const empty = useRef<HTMLParagraphElement>(null);
  const focusAfter = useRef<number | "empty" | null>(null);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else accepts.current.get(target)?.focus();
  });

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const listing = shown.kind === "shown" ? shown.data : null;
  const openTotal = listing?.open_total ?? null;
  useEffect(() => {
    if (openTotal !== null) current.current.onCount?.(openTotal);
  }, [openTotal]);

  // A rule a suggestion would remove is drawn from the rules as they are.
  const ruled = listing?.open.some((v) => v.kind === "stale_rule") ?? false;
  useEffect(() => {
    if (!ruled) return;
    const controller = new AbortController();
    api<{ rules: Rule[] }>(
      "GET",
      "/api/ignore-rules",
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setRules(body.rules);
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [ruled]);

  async function post(url: string, view: Suggestion) {
    if (live.current) {
      setBusy(true);
      setError(null);
    }
    try {
      return await api<Suggestion>("POST", url, { revision: view.revision });
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
      return null;
    } finally {
      if (live.current) setBusy(false);
    }
  }

  // Whatever the hub said, the list is read again: a refusal means it has
  // moved on since this page read it, perhaps in another tab.
  function settle(done: boolean) {
    if (done) current.current.onChanged?.();
    if (live.current) void load("live");
  }

  function undo(view: Suggestion) {
    void post(path(view.id, "undo"), view).then((undone) => {
      if (undone !== null) toast(undone.said ?? "Undone.");
      settle(undone !== null);
    });
  }

  function decide(view: Suggestion, decision: Decision) {
    if (busy || listing === null) return;
    const index = listing.open.indexOf(view);
    const next = listing.open[index + 1] ?? listing.open[index - 1];
    void post(path(view.id, decision), view).then((decided) => {
      if (decided !== null && live.current) {
        focusAfter.current = next === undefined ? "empty" : next.id;
        change((was) => ({
          ...was,
          open: was.open.filter((v) => v.id !== view.id),
          open_total: Math.max(0, was.open_total - 1),
        }));
      }
      if (decided !== null) {
        // The decision as the hub committed it: the view from before it
        // names a revision that Undo would be refused for.
        toast(
          DONE[decision],
          decided.undoable
            ? () => {
                undo(decided);
              }
            : undefined,
        );
      }
      settle(decided !== null);
    });
  }

  const waiting =
    listing === null ? 0 : listing.open_total - listing.open.length;

  return (
    <section class="tuning" aria-label="Suggestions">
      {shown.kind === "loading" && <Reading>Reading the suggestions.</Reading>}
      {shown.kind === "failed" && (
        <Failed
          message={shown.message}
          onRetry={() => {
            void load();
          }}
        />
      )}
      {listing !== null && listing.open.length === 0 && (
        <Empty title="Nothing to decide." at={empty}>
          Each night Panoptes looks over what it saw and what you did, and
          suggests a change when the evidence is there.
        </Empty>
      )}
      {listing !== null && listing.open.length > 0 && (
        <ul class="tu-suggs">
          {listing.open.map((view) => {
            const evidence = evidenceOf(view, rules);
            return (
              <li
                key={view.id}
                class={evidence === null ? "tu-sugg tu-whole" : "tu-sugg"}
              >
                <div class="tu-txt">
                  <span class="tu-tag">{from(view)}</span>
                  <h2>{view.title}</h2>
                  {quoted(view) !== null && (
                    <blockquote>“{quoted(view)}”</blockquote>
                  )}
                  <p>{view.why}</p>
                  {view.kind === "reflection" &&
                    typeof view.proposal?.reason === "string" && (
                      <p>The model’s reason: “{view.proposal.reason}”</p>
                    )}
                  {effect(view) !== null && (
                    <p>
                      <strong>If you accept.</strong> {effect(view)}
                    </p>
                  )}
                  <ProposedLine by={view.proposed_by ?? null} />
                  <div class="tu-acts">
                    <Act
                      primary
                      label={`Accept ${view.title}`}
                      busy={busy}
                      at={(el) => {
                        if (el === null) accepts.current.delete(view.id);
                        else accepts.current.set(view.id, el);
                      }}
                      onClick={() => {
                        decide(view, "accept");
                      }}
                    >
                      Accept
                    </Act>
                    <Act
                      label={`Dismiss ${view.title}`}
                      busy={busy}
                      onClick={() => {
                        decide(view, "dismiss");
                      }}
                    >
                      Dismiss
                    </Act>
                  </div>
                </div>
                {evidence}
              </li>
            );
          })}
        </ul>
      )}
      <ErrorAlert message={error} />
      {listing !== null && (
        <div class="tu-foot">
          {waiting > 0 && (
            <p>
              and {count(waiting)} more waiting; they show as you decide these.
            </p>
          )}
          {listing.notes.map((note) => (
            <p key={note}>{note}</p>
          ))}
          <p>
            Nothing is applied until you accept it. What you decide is kept for
            a week under Decided recently, where an acceptance can be undone.
          </p>
        </div>
      )}
      {listing !== null && listing.recent.length > 0 && (
        <Recent
          recent={listing.recent}
          busy={busy}
          onUndo={(view) => {
            if (!busy) undo(view);
          }}
        />
      )}
    </section>
  );
}

function Recent(props: {
  recent: Suggestion[];
  busy: boolean;
  onUndo: (view: Suggestion) => void;
}) {
  const now = Date.now();
  return (
    <details class="tu-decided">
      <summary>Decided recently</summary>
      <ul>
        {props.recent.map((view) => (
          <li key={view.id}>
            <b>{view.title}</b>
            <span>
              {view.status === "open" ? "" : DECIDED[view.status]}
              {view.decided_ms !== null && ` ${ago(view.decided_ms, now)}`}
            </span>
            <ProposedLine by={view.proposed_by ?? null} short />
            {view.undoable && (
              <Act
                label={`Undo ${view.title}`}
                busy={props.busy}
                onClick={() => {
                  props.onUndo(view);
                }}
              >
                Undo
              </Act>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}
