import { useEffect, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { Link } from "../router";
import { UNDO_SHOWN_MS, useToast } from "../toast";
import { SelectField, TextField } from "../fields";
import { Button, ErrorAlert, messageOf } from "../ui";
import { useLanded } from "../together";
import { Part } from "./frame";
import { reachFrame } from "./model";
import {
  cadence,
  line,
  type Mark,
  marks,
  marksLabel,
  type Routine,
  type RoutinesBody,
  weekWords,
} from "./routines";

type Shown =
  | { kind: "loading" }
  | { kind: "failed" }
  | { kind: "shown"; body: RoutinesBody };

// How a day's mark is drawn: filled where it ran, a ring where it ran late or
// is running, a ring in ink for a miss, amber only for a miss or an overrun
// that needs the owner, and faint on a day it was not due or could not be
// told. None is red, which is for what is out of reach and for a hard rule.
const DOTS: Record<Mark, string> = {
  ok: "ok",
  late: "late",
  going: "late",
  miss: "miss",
  owed: "owed",
  run: "hot",
  unknown: "off",
  "": "off",
};

// Read again whenever `refresh` changes; what was shown stays meanwhile.
export function useRoutines(
  id: number,
  now: number,
  refresh: unknown = 0,
): [Shown, () => void] {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [asked, setAsked] = useState(0);
  const from = reachFrame(now).from;
  useEffect(() => {
    const controller = new AbortController();
    api<RoutinesBody>(
      "GET",
      `/api/sources/${String(id)}/routines?from_ms=${String(from)}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setShown({ kind: "shown", body });
      },
      () => {
        if (controller.signal.aborted) return;
        // A read that fails behind what is shown leaves it there.
        setShown((was) => (was.kind === "shown" ? was : { kind: "failed" }));
      },
    );
    return () => {
      controller.abort();
    };
  }, [id, from, asked, refresh]);
  return [
    shown,
    () => {
      setAsked((n) => n + 1);
    },
  ];
}

const MISS_CHOICES: [string, string][] = [
  ["digest", "Tell me in the daily digest"],
  ["alert", "Tell me at once"],
];

function Editor(props: {
  routine: Routine;
  onDone: (changed: boolean) => void;
  onForget: () => void;
}) {
  const { routine } = props;
  const [name, setName] = useState(routine.name);
  const [onMiss, setOnMiss] = useState<string>(routine.on_miss);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | undefined>();
  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    setNameError(undefined);
    try {
      await action();
      props.onDone(true);
    } catch (caught) {
      if (caught instanceof ApiError && caught.fields?.name !== undefined)
        setNameError(caught.fields.name);
      else setError(messageOf(caught));
    } finally {
      setBusy(false);
    }
  }
  const path = `/api/routines/${String(routine.id)}`;
  return (
    <form
      class="hs-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy)
          void act(() => api("PATCH", path, { name, on_miss: onMiss }));
      }}
    >
      <TextField
        label="Name"
        value={name}
        onInput={setName}
        hint={`Shown here only. Alerts and the digest name the service, ${routine.stream.name}.`}
        error={nameError}
      />
      <SelectField
        label="When a run does not come"
        value={onMiss}
        options={MISS_CHOICES}
        onChange={setOnMiss}
      />
      <ErrorAlert message={error} />
      <div class="hs-acts">
        <Button type="submit" primary disabled={busy}>
          Save
        </Button>
        <Button
          disabled={busy}
          onClick={() => {
            props.onDone(false);
          }}
        >
          Cancel
        </Button>
        <Button quiet disabled={busy} onClick={props.onForget}>
          Forget this routine
        </Button>
      </div>
    </form>
  );
}

function Row(props: {
  routine: Routine;
  now: number;
  editing: boolean;
  onEdit: (open: boolean) => void;
  onChanged: () => void;
  onForget: () => void;
}) {
  const { routine, now } = props;
  const days = marks(routine, now);
  return (
    <li>
      <div>
        <button
          type="button"
          class="hs-routine"
          aria-expanded={props.editing}
          onClick={() => {
            props.onEdit(!props.editing);
          }}
        >
          <b>
            {routine.name}, {cadence(routine.schedule)}
          </b>
        </button>
        <p>{line(routine, now)}</p>
      </div>
      <span class="hs-dots" role="img" aria-label={marksLabel(days)}>
        {days.map((d) => (
          <i key={d.label} class={DOTS[d.mark]} />
        ))}
      </span>
      {props.editing && (
        <Editor
          routine={routine}
          onDone={(changed) => {
            props.onEdit(false);
            if (changed) props.onChanged();
          }}
          onForget={props.onForget}
        />
      )}
    </li>
  );
}

// "Routines it has learned": each routine the owner accepted, with its
// cadence, a line on how it has run and a dot for each day of the week, and
// those found and offered in Tuning, not yet watched.
export function Routines(props: {
  source: number;
  now: number;
  refresh?: unknown;
}) {
  const [shown, reload] = useRoutines(props.source, props.now, props.refresh);
  useLanded(shown.kind !== "loading");
  const [editing, setEditing] = useState<number | null>(null);
  const [forgotten, setForgotten] = useState<readonly number[]>([]);
  const toast = useToast();
  const read = shown.kind === "shown" ? shown.body : null;
  const body =
    read === null
      ? null
      : {
          ...read,
          routines: read.routines.filter((r) => !forgotten.includes(r.id)),
        };
  const empty =
    body !== null && body.routines.length === 0 && body.offered.length === 0;

  // A forgotten routine leaves the list at once, and is deleted only once its
  // Undo has gone, since its runs cannot be had back.
  function forget(routine: Routine) {
    setEditing(null);
    setForgotten((was) => [...was, routine.id]);
    const keep = () => {
      setForgotten((was) => was.filter((n) => n !== routine.id));
    };
    const timer = setTimeout(() => {
      api("DELETE", `/api/routines/${String(routine.id)}`).then(
        reload,
        (caught: unknown) => {
          keep();
          toast(messageOf(caught));
        },
      );
    }, UNDO_SHOWN_MS);
    toast("Routine forgotten.", () => {
      clearTimeout(timer);
      keep();
    });
  }
  return (
    <Part
      title={
        <>
          Routines it has learned{" "}
          <span class="hs-aside">{weekWords(props.now)}</span>
        </>
      }
    >
      {shown.kind === "failed" && (
        <p class="hs-note">The routines could not be read.</p>
      )}
      {empty && (
        <p class="hs-note">
          None yet. A job that logs on a schedule is offered in{" "}
          <Link href="/tuning">Tuning</Link> once it has run for two weeks.
        </p>
      )}
      {body !== null && !empty && (
        <ul class="hs-routines">
          {body.routines.map((routine) => (
            <Row
              key={routine.id}
              routine={routine}
              now={props.now}
              editing={editing === routine.id}
              onEdit={(open) => {
                setEditing(open ? routine.id : null);
              }}
              onChanged={reload}
              onForget={() => {
                forget(routine);
              }}
            />
          ))}
          {body.offered.map((offered) => (
            <li key={`offered-${String(offered.suggestion_id)}`}>
              <div>
                <b>
                  {offered.name}, {cadence(offered.schedule)}
                </b>
                <p>
                  Offered in <Link href="/tuning">Tuning</Link>, not yet
                  accepted
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Part>
  );
}
