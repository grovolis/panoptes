import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { ago, clock, count, dateOf } from "../format";
import { useToast } from "../toast";
import { Chip, ErrorAlert, messageOf, Seg } from "../ui";
import { Card } from "./card";
import {
  evidenceOf,
  inTitle,
  type ProposedBy,
  scope,
  type Status,
  type Suggestion,
} from "./evidence";
import { IGNORE_TOPIC, IgnoreTopicCard } from "./ignore-topic";
import { Act, Empty, Failed, Panel, Reading } from "./parts";
import { useRead } from "./read";
import type { Rule } from "./rule";

// Whether Panoptes makes changes by itself, since when, and whether the
// owner has put away the notice that says so.
type Acting = { on: boolean; since_ms: number | null; noticed: boolean };

type Listing = {
  open: Suggestion[];
  open_total: number;
  recent: Suggestion[];
  notes: string[];
  // What Panoptes changed by itself in the last week, and every trial still
  // going.
  alone?: Suggestion[];
  acting?: Acting;
};

// A hub that says nothing of it is one before its first night.
const NOT_BEGUN: Acting = { on: true, since_ms: null, noticed: false };

const RULE =
  "Panoptes makes a change by itself only when it makes it louder, or quieter in a way that ends by itself: a trial of 14 days, taken back at once if the service gets worse. Anything that could hide a problem for good, and anything a model wrote, waits for you above.";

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
  dependency: "From stories that keep pairing two hosts",
  watch: "From your spot checks",
  [IGNORE_TOPIC]: "From noise set aside",
};

const STILL_ALERT =
  "Crashes, running out of memory, failing health checks and losing contact still alert at once.";

function path(id: number, what: string): string {
  return `/api/suggestions/${String(id)}/${what}`;
}

function from(view: Suggestion): string {
  return view.kind.startsWith("mcp_")
    ? "From an assistant"
    : (FROM[view.kind] ?? "From Panoptes");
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
    case "dependency": {
      const host =
        typeof view.proposal?.host === "string"
          ? view.proposal.host
          : "This host";
      const on =
        typeof view.proposal?.on === "string"
          ? view.proposal.on
          : "the other host";
      return `Problems on ${host} and ${on} that begin within minutes of each other are told as one story, with ${on} as where to look first. Nothing alerts more or less. You can remove it under Dependencies.`;
    }
    case "watch":
      return `Issues from ${stream} still go to the digest, and one still open after 2 hours alerts. ${STILL_ALERT} You can change or remove it under Watches.`;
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
// card instead. A pattern is set as it is written, with no quotes that could
// be taken for a part of it.
function Quoted(props: { view: Suggestion }) {
  const said = applied(props.view);
  if (said === null || inTitle(props.view, said)) return null;
  return said === props.view.proposal?.pattern ? (
    <blockquote class="well mono">{said}</blockquote>
  ) : (
    <blockquote class="well">“{said}”</blockquote>
  );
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

function onTrial(view: Suggestion): boolean {
  return (
    view.status === "accepted" &&
    typeof view.trial_until_ms === "number" &&
    (view.trial_ended_ms ?? null) === null
  );
}

// What became of a change Panoptes made by itself: when it was made and, for
// a trial, how it ends or ended.
export function aloneWords(view: Suggestion, now: number = Date.now()): string {
  const where = scope(view) ?? "it";
  const ended = view.trial_ended_ms ?? view.decided_ms;
  const at = ended === null ? "" : ` ${clock(ended, now)}`;
  if (view.status === "dismissed") {
    return view.trial_end === "worse"
      ? `Taken back${at}: ${where} got worse during its trial.`
      : `You took it back${at}.`;
  }
  switch (view.trial_end ?? null) {
    case "kept":
      return `You kept it for good${at}.`;
    case "clean":
      return `Kept${at}: its trial ended with nothing against it.`;
    case "changed":
      return `You changed it yourself, so its trial ended${at} and what you set stands.`;
  }
  const made =
    view.decided_ms === null ? "" : `Made ${clock(view.decided_ms, now)}.`;
  if (!onTrial(view) || typeof view.trial_until_ms !== "number") return made;
  return `${made} It is taken back by itself if ${where} gets worse, and kept on ${dateOf(view.trial_until_ms, now)} if not.`.trim();
}

// The changes Panoptes made by itself: each with why, what became of it and
// what the owner can still do about it.
function Done(props: {
  alone: Suggestion[];
  busy: boolean;
  onKeep: (view: Suggestion) => void;
  onUndo: (view: Suggestion) => void;
}) {
  return (
    <ul class="tu-done" aria-label="Done without you">
      {props.alone.map((view) => (
        <li key={view.id}>
          <div>
            <h3>
              {view.title}
              {onTrial(view) && typeof view.trial_until_ms === "number" && (
                <Chip>On trial until {dateOf(view.trial_until_ms)}</Chip>
              )}
            </h3>
            <p>{view.why}</p>
            <p class="tu-quiet">{aloneWords(view)}</p>
          </div>
          <div class="tu-acts">
            {onTrial(view) && (
              <Act
                small
                label={`Keep ${view.title} for good`}
                busy={props.busy}
                onClick={() => {
                  props.onKeep(view);
                }}
              >
                Keep for good
              </Act>
            )}
            {view.undoable && view.trial_end !== "changed" && (
              <Act
                small
                label={`Undo ${view.title}`}
                busy={props.busy}
                onClick={() => {
                  props.onUndo(view);
                }}
              >
                Undo
              </Act>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

// A fact a model proposed from the owner's reasons, which several of at
// once share one card.
function foldable(view: Suggestion): boolean {
  return view.kind === "fact" && typeof view.proposal?.text === "string";
}

function ProposedLine(props: { by: ProposedBy | null; short?: boolean }) {
  const by = props.by;
  if (by === null) return null;
  const name = by.name ?? "an assistant";
  if (props.short === true) return <span>Proposed by {name}</span>;
  return (
    <p class="tu-quiet">
      <span>Proposed by {name}</span>.
      {by.reason !== null && (
        <>
          {" "}
          <span>Its reason: “{by.reason}”</span>
        </>
      )}
    </p>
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

  async function post(
    url: string,
    view: Suggestion,
    more: Record<string, unknown> = {},
  ) {
    if (live.current) {
      setBusy(true);
      setError(null);
    }
    try {
      return await api<Suggestion>("POST", url, {
        revision: view.revision,
        ...more,
      });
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
      if (undone !== null) {
        toast(
          undone.said ??
            (view.decided_by === "panoptes"
              ? "Taken back. Panoptes will not make this change again for 90 days."
              : "Undone."),
        );
      }
      settle(undone !== null);
    });
  }

  function keep(view: Suggestion) {
    void post(path(view.id, "keep"), view).then((kept) => {
      if (kept !== null) toast("Kept for good.");
      settle(kept !== null);
    });
  }

  // The switch and the notice are one setting on the hub, read back with
  // the list.
  function act(body: { on: boolean } | { noticed: true }) {
    if (live.current) {
      setBusy(true);
      setError(null);
    }
    api<Acting>("PUT", "/api/suggestions/alone", body)
      .then(
        (acting) => {
          if (live.current) change((was) => ({ ...was, acting }));
        },
        (caught: unknown) => {
          if (live.current) setError(messageOf(caught));
        },
      )
      .finally(() => {
        if (live.current) setBusy(false);
        settle(false);
      });
  }

  // `chosen` is the part of a suggestion the owner accepts, for a kind that
  // can be accepted in part.
  function decide(view: Suggestion, decision: Decision, chosen?: number[]) {
    if (busy || listing === null) return;
    const index = listing.open.indexOf(view);
    const next = listing.open[index + 1] ?? listing.open[index - 1];
    const more = chosen === undefined ? {} : { issue_ids: chosen };
    void post(path(view.id, decision), view, more).then((decided) => {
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
  const acting = listing?.acting ?? NOT_BEGUN;
  const alone = listing?.alone ?? [];
  // Several facts a model proposed share one card; one keeps its own.
  const facts = (listing?.open ?? []).filter(foldable);
  const folded = facts.length > 1 ? facts : [];
  const cards = (listing?.open ?? []).filter((v) => !folded.includes(v));

  return (
    <section class="tuning" aria-label="Suggestions">
      {listing !== null &&
        acting.on &&
        acting.since_ms !== null &&
        !acting.noticed && (
          <div class="panel tu-told" role="note">
            <p>
              <b>Panoptes now makes some changes by itself.</b> Those that are
              safe to make are made each night and listed under Done without
              you, where you can undo any of them or turn this off.
            </p>
            <Act
              busy={busy}
              onClick={() => {
                act({ noticed: true });
              }}
            >
              Got it
            </Act>
          </div>
        )}
      {listing !== null && (
        <div class="tu-head tu-beside">
          <h2>Needs you</h2>
          {acting.on && (
            <span>
              What could hide a problem for good, or what a model wrote.
            </span>
          )}
        </div>
      )}
      {shown.kind === "loading" && (
        <Panel>
          <Reading>Reading the suggestions.</Reading>
        </Panel>
      )}
      {shown.kind === "failed" && (
        <Panel>
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        </Panel>
      )}
      {listing !== null && listing.open.length === 0 && (
        <Panel>
          <Empty title="Nothing to decide." at={empty}>
            Each night Panoptes looks over what it saw and what you did, and
            suggests a change when the evidence is there.
          </Empty>
        </Panel>
      )}
      {listing !== null && listing.open.length > 0 && (
        <ul class="tu-suggs">
          {cards.map((view) => {
            if (view.kind === IGNORE_TOPIC) {
              return (
                <IgnoreTopicCard
                  key={view.id}
                  view={view}
                  from={from(view)}
                  busy={busy}
                  at={(el) => {
                    if (el === null) accepts.current.delete(view.id);
                    else accepts.current.set(view.id, el);
                  }}
                  onAccept={(chosen) => {
                    decide(view, "accept", chosen ?? undefined);
                  }}
                  onDismiss={() => {
                    decide(view, "dismiss");
                  }}
                />
              );
            }
            const does = effect(view);
            return (
              <Card
                key={view.id}
                title={view.title}
                from={from(view)}
                where={scope(view)}
                at={view.created_ms}
                evidence={evidenceOf(view, rules)}
                acts={
                  <>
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
                  </>
                }
              >
                <Quoted view={view} />
                <p>{view.why}</p>
                {view.kind === "reflection" &&
                  typeof view.proposal?.reason === "string" && (
                    <p class="tu-quiet">
                      The model’s reason: “{view.proposal.reason}”
                    </p>
                  )}
                {does !== null && (
                  <p>
                    <strong>If you accept.</strong> {does}
                  </p>
                )}
                <ProposedLine by={view.proposed_by ?? null} />
              </Card>
            );
          })}
          {folded.length > 0 && (
            <Card
              title={`Remember ${count(folded.length)} facts`}
              from="From your reasons"
            >
              <p>
                A model wrote these from the reasons you gave, so each waits for
                you. Triage is given a fact with every problem it assesses where
                the fact applies.
              </p>
              <ul class="tu-facts" aria-label="Proposed facts">
                {folded.map((view) => {
                  const said = String(view.proposal?.text);
                  return (
                    <li key={view.id}>
                      <div>
                        <q>{said}</q>
                        <span>About {scope(view) ?? "the whole hub"}</span>
                      </div>
                      <div class="tu-acts">
                        <Act
                          small
                          label={`Keep the fact: ${said}`}
                          busy={busy}
                          at={(el) => {
                            if (el === null) accepts.current.delete(view.id);
                            else accepts.current.set(view.id, el);
                          }}
                          onClick={() => {
                            decide(view, "accept");
                          }}
                        >
                          Keep
                        </Act>
                        <Act
                          small
                          label={`Drop the fact: ${said}`}
                          busy={busy}
                          onClick={() => {
                            decide(view, "dismiss");
                          }}
                        >
                          Drop
                        </Act>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </Card>
          )}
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
            Nothing in this list is applied until you accept it. What you decide
            is kept for a week under Decided recently, where an acceptance can
            be undone.
          </p>
        </div>
      )}
      {listing !== null && (
        <>
          <div class="tu-head tu-beside">
            <h2>Done without you</h2>
            {alone.length > 0 && (
              <span>The last week, and every trial still going.</span>
            )}
          </div>
          <Panel>
            <div class="tu-rule">
              <p>
                {acting.on
                  ? RULE
                  : "Panoptes asks before every change. A trial already going still runs to its end."}
              </p>
              <Seg
                label="Changes without asking"
                value={acting.on ? "on" : "off"}
                options={[
                  ["on", "On"],
                  ["off", "Off"],
                ]}
                onChange={(value) => {
                  if (!busy) act({ on: value === "on" });
                }}
              />
            </div>
            {acting.on && acting.since_ms === null && (
              <p class="tu-note">
                It begins with its next night, which only says so in the digest;
                the first changes come the night after.
              </p>
            )}
            {acting.on && acting.since_ms !== null && alone.length === 0 && (
              <p class="tu-note">It has changed nothing in the last week.</p>
            )}
            {alone.length > 0 && (
              <Done
                alone={alone}
                busy={busy}
                onKeep={(view) => {
                  if (!busy) keep(view);
                }}
                onUndo={(view) => {
                  if (!busy) undo(view);
                }}
              />
            )}
          </Panel>
        </>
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
    <details class="panel tu-decided">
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
                small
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
