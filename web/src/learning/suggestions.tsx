import type { ComponentChildren } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { ago, count } from "../format";
import { useToast } from "../toast";
import { Button, ErrorAlert, messageOf, Panel } from "../ui";

type Ref = { id: number; name: string };

type Status = "open" | "accepted" | "dismissed" | "expired" | "undone";

// An assistant's proposal: the name its grant had and the reason it gave,
// both its own text, shown only as text.
type ProposedBy = { name: string | null; reason: string | null };

type View = {
  id: number;
  kind: string;
  status: Status;
  title: string;
  why: string;
  created_ms: number;
  decided_ms: number | null;
  // Sent back with each decision, so that one made on a page that has
  // missed a later decision is refused rather than acting on that one.
  revision: number;
  // Whether Undo is offered: an assistant's proposal, once dismissed or
  // undone, is never opened again.
  undoable: boolean;
  proposed_by?: ProposedBy | null;
  // What the hub had to add to a decision, such as an Undo that found
  // nothing left to take back.
  said?: string;
  proposal?: {
    action?: unknown;
    text?: unknown;
    reason?: unknown;
    title?: unknown;
    pattern?: unknown;
  };
  source: Ref | null;
  stream: Ref | null;
};

type Listing = {
  open: View[];
  open_total: number;
  recent: View[];
  notes: string[];
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; listing: Listing };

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

const NOTHING_YET =
  "Nothing to suggest yet. Each night Panoptes looks over what it has seen and suggests changes here.";

function path(id: number, what: string): string {
  return `/api/suggestions/${String(id)}/${what}`;
}

// The open list leads the page and the decided ones close it, with the
// page's own content between them; one read serves both.
export function Suggestions(props: {
  onChanged?: () => void;
  onCount?: (open: number) => void;
  children?: ComponentChildren;
}) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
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

  async function load(quiet = false) {
    if (!quiet) setShown({ kind: "loading" });
    try {
      const listing = await api<Listing>("GET", "/api/suggestions");
      if (!live.current) return;
      setShown({ kind: "shown", listing });
    } catch (caught) {
      if (live.current && !quiet) {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  const openTotal = shown.kind === "shown" ? shown.listing.open_total : null;
  useEffect(() => {
    if (openTotal !== null) current.current.onCount?.(openTotal);
  }, [openTotal]);

  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, []);

  async function post(url: string, view: View): Promise<View | null> {
    if (live.current) {
      setBusy(true);
      setError(null);
    }
    try {
      return await api<View>("POST", url, { revision: view.revision });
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
    void load(true);
  }

  function undo(view: View) {
    void post(path(view.id, "undo"), view).then((undone) => {
      if (undone !== null) toast(undone.said ?? "Undone.");
      settle(undone !== null);
    });
  }

  function decide(view: View, decision: Decision) {
    if (busy || shown.kind !== "shown") return;
    const open = shown.listing.open;
    const index = open.indexOf(view);
    const next = open[index + 1] ?? open[index - 1];
    void post(path(view.id, decision), view).then((decided) => {
      const done = decided !== null;
      if (done && live.current) {
        focusAfter.current = next === undefined ? "empty" : next.id;
        setShown((was) =>
          was.kind === "shown"
            ? {
                kind: "shown",
                listing: {
                  ...was.listing,
                  open: was.listing.open.filter((v) => v.id !== view.id),
                  open_total: Math.max(0, was.listing.open_total - 1),
                },
              }
            : was,
        );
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
      settle(done);
    });
  }

  const listing = shown.kind === "shown" ? shown.listing : null;
  const title =
    listing !== null && listing.open_total > 0
      ? `Suggestions (${count(listing.open_total)})`
      : "Suggestions";
  const waiting =
    listing === null ? 0 : listing.open_total - listing.open.length;

  return (
    <>
      <Panel title={title}>
        {shown.kind === "loading" && (
          <p class="body muted">Reading the suggestions.</p>
        )}
        {shown.kind === "failed" && (
          <div class="body">
            <ErrorAlert message={shown.message} />
            <div class="actions">
              <Button
                onClick={() => {
                  void load();
                }}
              >
                Try again
              </Button>
            </div>
          </div>
        )}
        {listing !== null && listing.open.length === 0 && (
          <p ref={empty} class="body muted" tabIndex={-1}>
            {NOTHING_YET}
          </p>
        )}
        {listing !== null && listing.open.length > 0 && (
          <ul class="rows offers">
            {listing.open.map((view) => (
              <li key={view.id} class="offer">
                <h3>{view.title}</h3>
                {quoted(view) !== null && <p>“{quoted(view)}”</p>}
                <p>{view.why}</p>
                <ProposedLine by={view.proposed_by ?? null} />
                {view.kind === "reflection" &&
                  typeof view.proposal?.reason === "string" && (
                    <p>The model’s reason: “{view.proposal.reason}”</p>
                  )}
                <div class="actions">
                  <button
                    ref={(el) => {
                      if (el === null) accepts.current.delete(view.id);
                      else accepts.current.set(view.id, el);
                    }}
                    type="button"
                    class="btn"
                    aria-label={`Accept ${view.title}`}
                    aria-disabled={busy ? "true" : undefined}
                    onClick={() => {
                      decide(view, "accept");
                    }}
                  >
                    Accept
                  </button>
                  <button
                    type="button"
                    class="btn"
                    aria-label={`Dismiss ${view.title}`}
                    aria-disabled={busy ? "true" : undefined}
                    onClick={() => {
                      decide(view, "dismiss");
                    }}
                  >
                    Dismiss
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {error !== null && (
          <div class="body">
            <ErrorAlert message={error} />
          </div>
        )}
        {listing !== null && (waiting > 0 || listing.notes.length > 0) && (
          <div class="panel-foot">
            {waiting > 0 && (
              <p>
                and {count(waiting)} more waiting; they show as you decide
                these.
              </p>
            )}
            {listing.notes.map((note) => (
              <p key={note}>{note}</p>
            ))}
          </div>
        )}
      </Panel>
      {props.children}
      {listing !== null && listing.recent.length > 0 && (
        <Recent
          recent={listing.recent}
          busy={busy}
          onUndo={(view) => {
            if (!busy) undo(view);
          }}
        />
      )}
    </>
  );
}

function ProposedLine(props: { by: ProposedBy | null; short?: boolean }) {
  const by = props.by;
  if (by === null) return null;
  const name = by.name ?? "an assistant";
  if (props.short === true) return <p class="muted">Proposed by {name}</p>;
  return (
    <>
      <p>Proposed by {name}</p>
      {by.reason !== null && <p>Its reason: “{by.reason}”</p>}
    </>
  );
}

function quoted(view: View): string | null {
  // What an assistant's proposal is about, in the words it will apply: a
  // fact, a pattern, or the title of the issue it would settle or mute.
  if (view.kind.startsWith("mcp_")) {
    for (const said of [
      view.proposal?.text,
      view.proposal?.pattern,
      view.proposal?.title,
    ]) {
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

function Recent(props: {
  recent: View[];
  busy: boolean;
  onUndo: (view: View) => void;
}) {
  const now = Date.now();
  return (
    <details class="panel surface decided">
      <summary>Decided recently</summary>
      <ul class="rows offers">
        {props.recent.map((view) => (
          <li key={view.id} class="offer">
            <h3>{view.title}</h3>
            <p class="muted">
              {view.status === "open" ? "" : DECIDED[view.status]}
              {view.decided_ms !== null && ` ${ago(view.decided_ms, now)}`}
            </p>
            <ProposedLine by={view.proposed_by ?? null} short />
            {view.undoable && (
              <div class="actions">
                <button
                  type="button"
                  class="btn"
                  aria-label={`Undo ${view.title}`}
                  aria-disabled={props.busy ? "true" : undefined}
                  onClick={() => {
                    props.onUndo(view);
                  }}
                >
                  Undo
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}
