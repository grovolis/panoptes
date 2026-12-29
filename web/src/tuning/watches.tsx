import { Fragment } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { choiceBody, WatchChoices } from "../issues/watch";
import { useToast } from "../toast";
import { Button, Chip, ErrorAlert, messageOf } from "../ui";
import {
  addsWords,
  type Choice,
  choiceOf,
  oftenWords,
  type Watch,
  watchedWords,
} from "../watch";
import { Act, Empty, Failed, Head, Panel, Reading, Table } from "./parts";
import { useRead } from "./read";

type Listing = { watches: Watch[] };

const STALE =
  "The watches could not be read again, so this list may be out of date.";

// A watch's own changes, under its row: how loud, how often and why.
function Change(props: {
  watch: Watch;
  busy: boolean;
  error: string | null;
  onSave: (choice: Choice) => void;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  const [choice, setChoice] = useState<Choice>(() => choiceOf(props.watch));
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="inset tu-confirm iss-watch"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        Change the watch on {watchedWords(props.watch)}
      </h3>
      <WatchChoices choice={choice} onChange={setChoice} />
      <ErrorAlert message={props.error} />
      <div class="tu-acts">
        <Button
          primary
          disabled={props.busy}
          onClick={() => {
            props.onSave(choice);
          }}
        >
          Save
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

// What the owner asked to hear about beyond what Panoptes would tell them by
// itself: each watch with how loud, how often and why, to change or remove.
export function Watches(props: { onChanged?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [changing, setChanging] = useState<number | null>(null);
  const { shown, stale, load, change } = useRead<Listing>("/api/watches", busy);
  const toast = useToast();
  const live = useRef(true);
  const removes = useRef(new Map<number, HTMLButtonElement>());
  const changes = useRef(new Map<number, HTMLButtonElement>());
  const empty = useRef<HTMLParagraphElement>(null);
  const focusAfter = useRef<
    { on: "remove" | "change"; id: number } | "empty" | null
  >(null);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else
      (target.on === "remove" ? removes : changes).current
        .get(target.id)
        ?.focus();
  });

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  async function remove(watch: Watch, rows: Watch[]) {
    if (busy) return;
    const index = rows.indexOf(watch);
    const next = rows[index + 1] ?? rows[index - 1];
    setBusy(true);
    setError(null);
    try {
      await api<undefined>("DELETE", `/api/watches/${String(watch.id)}`);
      if (!live.current) return;
      focusAfter.current =
        next === undefined ? "empty" : { on: "remove", id: next.id };
      change((was) => ({
        watches: was.watches.filter((w) => w.id !== watch.id),
      }));
      toast("Watch removed.");
      props.onChanged?.();
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        void load("after");
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  async function save(watch: Watch, choice: Choice) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const saved = await api<Watch>(
        "PATCH",
        `/api/watches/${String(watch.id)}`,
        choiceBody(choice),
      );
      if (!live.current) return;
      change((was) => ({
        watches: was.watches.map((w) => (w.id === saved.id ? saved : w)),
      }));
      setChanging(null);
      focusAfter.current = { on: "change", id: watch.id };
      toast("Watch changed.");
      props.onChanged?.();
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const listing = shown.kind === "shown" ? shown.data : null;
  const rows = listing?.watches ?? [];

  return (
    <section class="tuning" aria-label="Watches">
      <Head
        title="Watches"
        note={
          <>
            What you asked to hear about beyond what Panoptes would tell you by
            itself. A watch only ever tells you more: your own pin on an issue,
            a mute and the alerts an hour still hold.
          </>
        }
      />
      <Panel>
        {shown.kind === "loading" && <Reading>Reading the watches.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {listing !== null && rows.length === 0 && (
          <Empty title="No watches yet." at={empty}>
            On an issue Panoptes kept quiet, choose Watch this… to say how it
            should tell you from now on.
          </Empty>
        )}
        {rows.length > 0 && (
          <Table label="Watches">
            <thead>
              <tr>
                <th scope="col">What</th>
                <th scope="col">How loud</th>
                <th scope="col">How often</th>
                <th scope="col">Why</th>
                <th scope="col">
                  <span class="sr">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((watch) => (
                <Fragment key={watch.id}>
                  <tr>
                    <th scope="row">
                      {watchedWords(watch)}
                      {addsWords(watch) !== null && (
                        <span class="tu-under">{addsWords(watch)}</span>
                      )}
                    </th>
                    <td>
                      <Chip>{watch.loud === "alert" ? "Alert" : "Digest"}</Chip>
                    </td>
                    <td>{oftenWords(watch)}</td>
                    <td class="tu-quiet">
                      {watch.reason ?? "No reason given"}
                    </td>
                    <td class="tu-do">
                      <Act
                        small
                        label={`Change the watch on ${watch.title}`}
                        busy={busy}
                        expanded={changing === watch.id}
                        at={(el) => {
                          if (el === null) changes.current.delete(watch.id);
                          else changes.current.set(watch.id, el);
                        }}
                        onClick={() => {
                          setError(null);
                          setChanging(changing === watch.id ? null : watch.id);
                        }}
                      >
                        Change
                      </Act>{" "}
                      <Act
                        small
                        label={`Remove the watch on ${watch.title}`}
                        busy={busy}
                        at={(el) => {
                          if (el === null) removes.current.delete(watch.id);
                          else removes.current.set(watch.id, el);
                        }}
                        onClick={() => {
                          void remove(watch, rows);
                        }}
                      >
                        Remove
                      </Act>
                    </td>
                  </tr>
                  {changing === watch.id && (
                    <tr>
                      <td colSpan={5}>
                        <Change
                          watch={watch}
                          busy={busy}
                          error={error}
                          onSave={(choice) => {
                            void save(watch, choice);
                          }}
                          onCancel={() => {
                            setChanging(null);
                            focusAfter.current = { on: "change", id: watch.id };
                          }}
                        />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </Table>
        )}
        {changing === null && <ErrorAlert message={error} />}
        {stale && listing !== null && (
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
