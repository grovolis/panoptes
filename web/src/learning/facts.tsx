import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { clock } from "../format";
import { useSources } from "../streams";
import { useToast } from "../toast";
import { Button, ErrorAlert, messageOf, Panel, SelectField } from "../ui";

type Fact = {
  id: number;
  scope: "hub" | "source" | "stream";
  source_id: number | null;
  stream_id: number | null;
  name: string | null;
  host: string | null;
  text: string;
  origin: "owner" | "suggestion";
  created_ms: number;
  last_used_ms: number | null;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; facts: Fact[] };

const INTRO =
  "Short notes about your setup that triage is given with the problems they concern. They are background for the model, never instructions, and they never quieten a container that keeps restarting, running out of memory, a failing health check or losing contact.";

const NONE_YET =
  "No facts yet. Add one, or accept one that Panoptes suggests from the reasons you give.";

const STALE =
  "The facts could not be read again, so this list may be out of date.";

const HUB = "hub";

function about(fact: Fact): string {
  if (fact.scope === "hub") return "Whole hub";
  if (fact.scope === "source") return fact.name ?? "";
  return `${fact.name ?? ""} on ${fact.host ?? ""}`;
}

function used(fact: Fact): string {
  return fact.last_used_ms === null
    ? "Not sent to the model yet."
    : `Last sent to the model ${clock(fact.last_used_ms)}.`;
}

// The About select's value names a host as `s1` and a stream as `t11`, so that
// no one id can be taken for the other.
function scopeBody(about: string): Record<string, number> {
  if (about === HUB) return {};
  const id = Number(about.slice(1));
  return about.startsWith("t") ? { stream_id: id } : { source_id: id };
}

function AddForm(props: { onAdded: () => void; busy: boolean }) {
  const sources = useSources();
  const [text, setText] = useState("");
  const [where, setWhere] = useState(HUB);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const toast = useToast();
  const live = useRef(true);
  const field = useId();

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const options: [string, string][] = [[HUB, "Whole hub"]];
  for (const source of sources ?? []) {
    options.push([`s${String(source.id)}`, source.name]);
    for (const stream of source.streams) {
      // A gone stream is shown on the Hosts page for a while; a note about it
      // would never be sent.
      if (stream.state === "gone") continue;
      options.push([
        `t${String(stream.id)}`,
        `${stream.name} on ${source.name}`,
      ]);
    }
  }

  async function add() {
    if (working || props.busy) return;
    setWorking(true);
    setError(null);
    try {
      await api("POST", "/api/facts", { text, ...scopeBody(where) });
      if (!live.current) return;
      setText("");
      toast("Fact added.");
      props.onAdded();
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setWorking(false);
    }
  }

  return (
    <form
      class="body"
      onSubmit={(event) => {
        event.preventDefault();
        void add();
      }}
    >
      <div class="field">
        <label for={field}>Fact</label>
        <textarea
          id={field}
          class="input"
          rows={3}
          value={text}
          onInput={(event) => {
            setText(event.currentTarget.value);
          }}
        />
      </div>
      <SelectField
        label="About"
        value={where}
        options={options}
        onChange={setWhere}
      />
      <ErrorAlert message={error} />
      <div class="actions">
        <Button
          type="submit"
          primary
          disabled={working || props.busy || text.trim() === ""}
        >
          Add a fact
        </Button>
      </div>
    </form>
  );
}

// `version` changes when something else on the page may have added or removed
// facts, such as an accepted suggestion or its undoing.
export function Facts(props: { version: number }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(
    null,
  );
  const toast = useToast();
  const live = useRef(true);
  // Only the latest read may show its list: one that began before another, or
  // before a removal, holds what the page has since moved past.
  const latest = useRef(0);
  const removes = useRef(new Map<number, HTMLButtonElement>());
  const edits = useRef(new Map<number, HTMLButtonElement>());
  const editor = useRef<HTMLTextAreaElement>(null);
  const empty = useRef<HTMLParagraphElement>(null);
  const focusAfter = useRef<
    { id: number; on: "remove" | "edit" } | "empty" | null
  >(null);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else if (target.on === "edit") edits.current.get(target.id)?.focus();
    else removes.current.get(target.id)?.focus();
  });

  useEffect(() => {
    editor.current?.focus();
  }, [editing?.id]);

  async function load(quiet = false) {
    const call = ++latest.current;
    if (!quiet) setShown({ kind: "loading" });
    try {
      const body = await api<{ facts: Fact[] }>("GET", "/api/facts");
      if (!live.current || call !== latest.current) return;
      setShown({ kind: "shown", facts: body.facts });
      setStale(false);
    } catch (caught) {
      if (!live.current || call !== latest.current) return;
      if (quiet) setStale(true);
      else setShown({ kind: "failed", message: messageOf(caught) });
    }
  }

  useEffect(() => {
    live.current = true;
    // The first read shows that it is reading; a later one swaps the list in.
    void load(props.version > 0);
    return () => {
      live.current = false;
    };
  }, [props.version]);

  async function save(fact: Fact, text: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api("PUT", `/api/facts/${String(fact.id)}`, { text });
      if (!live.current) return;
      focusAfter.current = { id: fact.id, on: "edit" };
      setEditing(null);
      toast("Fact saved.");
      // The hub keeps the text as it cleaned it, and the fact is now the
      // owner's, so the list is read again rather than guessed at.
      void load(true);
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  async function remove(fact: Fact, rows: Fact[]) {
    if (busy) return;
    const index = rows.indexOf(fact);
    const next = rows[index + 1] ?? rows[index - 1];
    setBusy(true);
    setError(null);
    try {
      await api<undefined>("DELETE", `/api/facts/${String(fact.id)}`);
      latest.current++;
      if (!live.current) return;
      focusAfter.current =
        next === undefined ? "empty" : { id: next.id, on: "remove" };
      if (editing?.id === fact.id) setEditing(null);
      setShown((was) =>
        was.kind === "shown"
          ? { kind: "shown", facts: was.facts.filter((f) => f.id !== fact.id) }
          : was,
      );
      toast("Fact removed.");
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        // A refusal means the list has moved on since it was read.
        void load(true);
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const rows = shown.kind === "shown" ? shown.facts : null;

  return (
    <>
      <h2 class="section-head">What Panoptes has learned</h2>
      <Panel title="Facts">
        <p class="body muted">{INTRO}</p>
        {shown.kind === "loading" && (
          <p class="body muted">Reading the facts.</p>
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
        {rows !== null && rows.length === 0 && (
          <p ref={empty} class="body muted" tabIndex={-1}>
            {NONE_YET}
          </p>
        )}
        {rows !== null && rows.length > 0 && (
          <ul class="rows offers">
            {rows.map((fact) => (
              <li key={fact.id} class="offer">
                <h3>{about(fact)}</h3>
                {editing?.id === fact.id ? (
                  <EditForm
                    fact={fact}
                    text={editing.text}
                    busy={busy}
                    area={editor}
                    onInput={(text) => {
                      setEditing({ id: fact.id, text });
                    }}
                    onSave={() => {
                      void save(fact, editing.text);
                    }}
                    onCancel={() => {
                      focusAfter.current = { id: fact.id, on: "edit" };
                      setEditing(null);
                      setError(null);
                    }}
                  />
                ) : (
                  <>
                    <p>{fact.text}</p>
                    {fact.origin === "suggestion" && (
                      <p class="muted">From a suggestion you accepted.</p>
                    )}
                    <p class="muted">{used(fact)}</p>
                    <div class="actions">
                      <button
                        ref={(el) => {
                          if (el === null) edits.current.delete(fact.id);
                          else edits.current.set(fact.id, el);
                        }}
                        type="button"
                        class="btn"
                        aria-label={`Edit the fact about ${about(fact)}`}
                        aria-disabled={busy ? "true" : undefined}
                        onClick={() => {
                          if (busy) return;
                          setError(null);
                          setEditing({ id: fact.id, text: fact.text });
                        }}
                      >
                        Edit
                      </button>
                      <button
                        ref={(el) => {
                          if (el === null) removes.current.delete(fact.id);
                          else removes.current.set(fact.id, el);
                        }}
                        type="button"
                        class="btn"
                        aria-label={`Remove the fact about ${about(fact)}`}
                        aria-disabled={busy ? "true" : undefined}
                        onClick={() => {
                          void remove(fact, rows);
                        }}
                      >
                        Remove
                      </button>
                    </div>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        {error !== null && (
          <div class="body">
            <ErrorAlert message={error} />
          </div>
        )}
        {stale && rows !== null && (
          <div class="body">
            <ErrorAlert message={STALE} />
            <div class="actions">
              <Button
                onClick={() => {
                  void load(true);
                }}
              >
                Try again
              </Button>
            </div>
          </div>
        )}
        {rows !== null && (
          <AddForm
            busy={busy}
            onAdded={() => {
              void load(true);
            }}
          />
        )}
      </Panel>
    </>
  );
}

function EditForm(props: {
  fact: Fact;
  text: string;
  busy: boolean;
  area: { current: HTMLTextAreaElement | null };
  onInput: (text: string) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const id = useId();
  return (
    <form
      class="field"
      onSubmit={(event) => {
        event.preventDefault();
        props.onSave();
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <label for={id}>Fact</label>
      <textarea
        id={id}
        ref={props.area}
        class="input"
        rows={3}
        value={props.text}
        onInput={(event) => {
          props.onInput(event.currentTarget.value);
        }}
      />
      <div class="actions">
        <Button type="submit" primary disabled={props.busy}>
          Save
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
