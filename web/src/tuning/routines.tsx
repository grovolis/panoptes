import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { plural } from "../format";
import { reachFrame } from "../hosts/model";
import {
  cadence,
  line,
  marks,
  marksLabel,
  type Offered,
  type Routine,
} from "../hosts/routines";
import { Link } from "../router";
import { useToast } from "../toast";
import { Select } from "../fields";
import { ErrorAlert, messageOf, State } from "../ui";
import { Empty, Failed, on, Head, Panel, Reading, Table } from "./parts";
import { useRead } from "./read";

type Host = {
  id: number;
  name: string;
  routines: Routine[];
  offered: Offered[];
};

type Body = { from_ms: number; now_ms: number; hosts: Host[] };

const MISS_CHOICES: [Routine["on_miss"], string][] = [
  ["digest", "Tell me in the digest"],
  ["alert", "Tell me at once"],
];

const STALE =
  "The routines could not be read again, so this list may be out of date.";

function capital(words: string): string {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

// A dot for each of the last seven days: filled for a day it ran or is
// running, a ring in ink for a miss and in amber for one that needs the
// owner, amber for a late run or one that has overrun, faint on a day it was
// not due or could not be judged.
function Week(props: { routine: Routine; now: number }) {
  const week = marks(props.routine, props.now);
  return (
    <span class="tu-dots" role="img" aria-label={marksLabel(week)}>
      {week.map((day) => (
        <i
          key={day.label}
          class={
            day.mark === "ok" || day.mark === "going"
              ? undefined
              : day.mark === "miss" || day.mark === "owed"
                ? day.mark
                : day.mark === "late" || day.mark === "run"
                  ? "hot"
                  : "off"
          }
        />
      ))}
    </span>
  );
}

function Latest(props: { routine: Routine; now: number }) {
  const { routine } = props;
  const words = line(routine, props.now);
  if (routine.issue === null) return <>{words}</>;
  return (
    <Link href={`/issues/${String(routine.issue.id)}`}>
      {routine.issue.needs_you ? <State kind="needs">{words}</State> : words}
    </Link>
  );
}

// Every host's routines in one table: the jobs that log on a schedule, how
// each has run this week, and what a run that does not come is told as.
export function Routines() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const now = Date.now();
  const { shown, stale, load, change } = useRead<Body>(
    `/api/tuning/routines?from_ms=${String(reachFrame(now).from)}`,
    busy,
  );
  const toast = useToast();
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  async function choose(routine: Routine, onMiss: Routine["on_miss"]) {
    if (busy || onMiss === routine.on_miss) return;
    setBusy(true);
    setError(null);
    try {
      await api("PATCH", `/api/routines/${String(routine.id)}`, {
        on_miss: onMiss,
      });
      if (!live.current) return;
      change((was) => ({
        ...was,
        hosts: was.hosts.map((host) => ({
          ...host,
          routines: host.routines.map((r) =>
            r.id === routine.id ? { ...r, on_miss: onMiss } : r,
          ),
        })),
      }));
      toast(
        onMiss === "alert"
          ? `A missed run of ${routine.name} is told at once.`
          : `A missed run of ${routine.name} is told in the digest.`,
      );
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

  const hosts = shown.kind === "shown" ? shown.data.hosts : null;
  const kept = (hosts ?? []).flatMap((host) =>
    host.routines.map((routine) => ({ host, routine })),
  );
  const offered = (hosts ?? []).flatMap((host) =>
    host.offered.map((offer) => ({ host, offer })),
  );

  return (
    <section class="tuning" aria-label="Routines">
      <Head
        title="Routines"
        note={
          <>
            Jobs that log on a schedule. A run that does not come is told in the
            digest or at once, as you choose. A routine is renamed or forgotten
            from its host.
          </>
        }
      />
      <Panel>
        {shown.kind === "loading" && <Reading>Reading the routines.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {hosts !== null && kept.length === 0 && offered.length === 0 && (
          <Empty title="No routines yet.">
            A job that logs on a schedule is offered under Suggestions once it
            has run for two weeks.
          </Empty>
        )}
        {kept.length > 0 && (
          <Table label="Routines">
            <thead>
              <tr>
                <th scope="col">Routine</th>
                <th scope="col">Schedule</th>
                <th scope="col">Usually takes</th>
                <th scope="col">Last 7 days</th>
                <th scope="col">Latest</th>
                <th scope="col">If a run is missed</th>
              </tr>
            </thead>
            <tbody>
              {kept.map(({ host, routine }) => (
                <tr key={routine.id}>
                  <th scope="row">
                    {routine.name}
                    <Link class="tu-under" href={`/hosts/${String(host.id)}`}>
                      {on(routine.stream.name, host.name)}
                    </Link>
                  </th>
                  <td>{capital(cadence(routine.schedule))}</td>
                  <td class="tu-nowrap">
                    {plural(routine.usual_minutes, "minute")}
                  </td>
                  <td>
                    <Week routine={routine} now={now} />
                  </td>
                  <td>
                    <Latest routine={routine} now={now} />
                  </td>
                  <td class="tu-pick">
                    <Select
                      aria-label={`If a run of ${routine.name} is missed`}
                      value={routine.on_miss}
                      onChange={(event) => {
                        // Left enabled while another change is on its way, so
                        // that the focus stays; a choice made meanwhile is put
                        // back.
                        if (busy) {
                          event.currentTarget.value = routine.on_miss;
                          return;
                        }
                        void choose(
                          routine,
                          event.currentTarget.value as Routine["on_miss"],
                        );
                      }}
                    >
                      {MISS_CHOICES.map(([value, words]) => (
                        <option key={value} value={value}>
                          {words}
                        </option>
                      ))}
                    </Select>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {offered.length > 0 && (
          <>
            <h3 class="tu-sub">Offered, not yet accepted</h3>
            <ul class="tu-offered">
              {offered.map(({ host, offer }) => (
                <li key={offer.suggestion_id}>
                  <b>{offer.name}</b>
                  <span>{capital(cadence(offer.schedule))}</span>
                  <Link href={`/hosts/${String(host.id)}`}>
                    {on(offer.stream.name, host.name)}
                  </Link>
                  <Link href="/tuning">Decide it under Suggestions</Link>
                </li>
              ))}
            </ul>
          </>
        )}
        <ErrorAlert message={error} />
        {stale && hosts !== null && (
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
