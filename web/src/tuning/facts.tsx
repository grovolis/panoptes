import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { clock, count } from "../format";
import { useSources } from "../streams";
import { useToast } from "../toast";
import { SelectField } from "../fields";
import { Button, Chip, ErrorAlert, messageOf } from "../ui";
import {
  Act,
  Empty,
  Failed,
  on,
  originWords,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";
import { useRead } from "./read";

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

// The most the hub keeps, which it says again when one more is sent.
const MAX_FACTS = 100;

const INTRO =
  "Short notes about your setup that triage is given with the problems they concern. They are background for the model, never instructions, and they never quieten a container that keeps restarting, running out of memory, a failing health check or losing contact.";

const FULL = "There are already 100 facts. Remove one before adding another.";

const STALE =
  "The facts could not be read again, so this list may be out of date.";

const HUB = "hub";

function about(fact: Fact): string {
  if (fact.scope === "hub") return "Whole hub";
  if (fact.scope === "source") return fact.name ?? "";
  return on(fact.name ?? "", fact.host);
}

// The About select's value names a host as `s1` and a stream as `t11`, so that
// no one id can be taken for the other.
function scopeBody(about: string): Record<string, number> {
  if (about === HUB) return {};
  const id = Number(about.slice(1));
  return about.startsWith("t") ? { stream_id: id } : { source_id: id };
}

function AddForm(props: {
  busy: boolean;
  onAdded: () => void;
  onCancel: () => void;
}) {
  const sources = useSources();
  const [text, setText] = useState("");
  const [where, setWhere] = useState(HUB);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const toast = useToast();
  const live = useRef(true);
  const area = useRef<HTMLTextAreaElement>(null);
  const field = useId();

  useEffect(() => {
    live.current = true;
    area.current?.focus();
    return () => {
      live.current = false;
    };
  }, []);

  const options: [string, string][] = [[HUB, "Whole hub"]];
  for (const source of sources ?? []) {
    options.push([`s${String(source.id)}`, source.name]);
    for (const stream of source.streams) {
      // A note about a stream whose container is gone would never be sent.
      if (stream.gone) continue;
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
      class="inset tu-form"
      aria-label="Add a fact"
      onSubmit={(event) => {
        event.preventDefault();
        void add();
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <div class="field">
        <label for={field}>Fact</label>
        <textarea
          id={field}
          ref={area}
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
      <div class="tu-acts">
        <Button
          type="submit"
          primary
          disabled={working || props.busy || text.trim() === ""}
        >
          Add the fact
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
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
      class="inset tu-edit"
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
      <label class="sr" for={id}>
        Fact
      </label>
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
      <div class="tu-acts">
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

// What triage is told about the setup: every fact with what it is about,
// where it came from and when it was last sent, to add to, edit and remove.
export function Facts(props: { onChanged?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(
    null,
  );
  const { shown, stale, load, change } = useRead<{ facts: Fact[] }>(
    "/api/facts",
    busy || adding || editing !== null,
  );
  const toast = useToast();
  const live = useRef(true);
  const removes = useRef(new Map<number, HTMLButtonElement>());
  const edits = useRef(new Map<number, HTMLButtonElement>());
  const editor = useRef<HTMLTextAreaElement>(null);
  const empty = useRef<HTMLParagraphElement>(null);
  const addButton = useRef<HTMLButtonElement | null>(null);
  const focusAfter = useRef<
    { id: number; on: "remove" | "edit" } | "empty" | "add" | null
  >(null);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else if (target === "add") addButton.current?.focus();
    else if (target.on === "edit") edits.current.get(target.id)?.focus();
    else removes.current.get(target.id)?.focus();
  });

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    editor.current?.focus();
  }, [editing?.id]);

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
      void load("after");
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
      if (!live.current) return;
      focusAfter.current =
        next === undefined ? "empty" : { id: next.id, on: "remove" };
      if (editing?.id === fact.id) setEditing(null);
      change((was) => ({ facts: was.facts.filter((f) => f.id !== fact.id) }));
      toast("Fact removed.");
      props.onChanged?.();
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        // A refusal means the list has moved on since it was read.
        void load("after");
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const rows = shown.kind === "shown" ? shown.data.facts : null;
  const full = rows !== null && rows.length >= MAX_FACTS;

  return (
    <section class="tuning" aria-label="Facts">
      <Head
        title="Facts"
        count={
          rows === null
            ? undefined
            : `${count(rows.length)} of ${count(MAX_FACTS)}`
        }
        note={
          <>
            {INTRO}
            {full && ` ${FULL}`}
          </>
        }
      >
        {rows !== null && (
          <Act
            primary
            busy={full}
            expanded={adding}
            at={(el) => {
              addButton.current = el;
            }}
            onClick={() => {
              setAdding(!adding);
            }}
          >
            Add a fact
          </Act>
        )}
      </Head>
      <Panel>
        {adding && (
          <AddForm
            busy={busy}
            onAdded={() => {
              focusAfter.current = "add";
              setAdding(false);
              void load("after");
              props.onChanged?.();
            }}
            onCancel={() => {
              focusAfter.current = "add";
              setAdding(false);
            }}
          />
        )}
        {shown.kind === "loading" && <Reading>Reading the facts.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {rows !== null && rows.length === 0 && (
          <Empty title="No facts yet." at={empty}>
            Add one, or accept one that Panoptes suggests from the reasons you
            give.
          </Empty>
        )}
        {rows !== null && rows.length > 0 && (
          <Table label="Facts">
            <thead>
              <tr>
                <th scope="col">About</th>
                <th scope="col">Fact</th>
                <th scope="col">From</th>
                <th scope="col">Last given to triage</th>
                <th scope="col">
                  <span class="sr">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((fact) => (
                <tr key={fact.id}>
                  <th scope="row">{about(fact)}</th>
                  {editing?.id === fact.id ? (
                    <td colSpan={4}>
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
                    </td>
                  ) : (
                    <>
                      <td class="tu-wide">{fact.text}</td>
                      <td>
                        <Chip>{originWords(fact.origin)}</Chip>
                      </td>
                      <td class="tu-quiet tu-nowrap">
                        {fact.last_used_ms === null
                          ? "Not yet"
                          : clock(fact.last_used_ms)}
                      </td>
                      <td class="tu-do">
                        <Act
                          small
                          label={`Edit the fact about ${about(fact)}`}
                          busy={busy}
                          at={(el) => {
                            if (el === null) edits.current.delete(fact.id);
                            else edits.current.set(fact.id, el);
                          }}
                          onClick={() => {
                            setError(null);
                            setEditing({ id: fact.id, text: fact.text });
                          }}
                        >
                          Edit
                        </Act>
                        <Act
                          small
                          label={`Remove the fact about ${about(fact)}`}
                          busy={busy}
                          at={(el) => {
                            if (el === null) removes.current.delete(fact.id);
                            else removes.current.set(fact.id, el);
                          }}
                          onClick={() => {
                            void remove(fact, rows);
                          }}
                        >
                          Remove
                        </Act>
                      </td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        <ErrorAlert message={error} />
        {stale && rows !== null && (
          <Failed
            message={STALE}
            onRetry={() => {
              void load("after");
            }}
          />
        )}
      </Panel>
    </section>
  );
}
