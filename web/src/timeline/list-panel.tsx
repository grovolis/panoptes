import type { ComponentChildren } from "preact";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { longDate } from "../format";
import { PreviousIcon } from "../icons";
import { kept, readKept } from "../kept";
import { Link } from "../router";
import {
  Button,
  ErrorAlert,
  Held,
  messageOf,
  RoundButton,
  Seg,
  State,
} from "../ui";
import { clockOf } from "./lanes-model";
import {
  type Choice,
  type EventRow,
  eventRow,
  type EventsBody,
  eventsPath,
  groupOf,
  ledeOf,
  type Range,
  RANGES,
  type TimelineEvent,
} from "./model";

type Read = {
  events: TimelineEvent[];
  next: string | null;
  keptSince: number;
  now: number;
};

function readOf(body: EventsBody): Read {
  return {
    events: body.events,
    next: body.next,
    keptSince: body.kept_since_ms,
    now: body.now_ms,
  };
}

// The list's own read, a page at a time.
export function useEvents(choice: Choice) {
  const { range, kind, host, service } = choice;
  // The time it reads back to stays while the choice does: taken anew at every
  // redraw it would be another read each minute, without the earlier pages.
  const path = useMemo(
    () => eventsPath(choice, Date.now()),
    [range, kind, host, service],
  );
  const [read, setRead] = useState<Read | null>(() => {
    const had = kept<EventsBody>(path);
    return had === undefined ? null : readOf(had);
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The path that was last answered by the hub, not from what was kept.
  const [answered, setAnswered] = useState<string | null>(null);
  const live = useRef(0);

  async function take(
    mine: number,
    asked: Promise<EventsBody>,
    above: Read | null,
  ) {
    setBusy(true);
    try {
      const found = readOf(await asked);
      if (mine !== live.current) return;
      // Rows added below leave those above as old as they were, and a later
      // time would let them stand for newer facts than the lanes have told.
      setRead(
        above === null
          ? found
          : {
              ...found,
              now: above.now,
              events: [...above.events, ...found.events],
            },
      );
      setAnswered(path);
      setError(null);
    } catch (failed) {
      if (mine === live.current) setError(messageOf(failed));
    } finally {
      if (mine === live.current) setBusy(false);
    }
  }

  function first() {
    live.current += 1;
    void take(live.current, readKept<EventsBody>(path), null);
  }

  function earlier() {
    if (read === null || read.next === null) return;
    // Only the first page is kept: an earlier one is read on the owner's ask.
    void take(
      live.current,
      api<EventsBody>("GET", eventsPath(choice, Date.now(), read.next)),
      read,
    );
  }

  useEffect(() => {
    const fresh = kept<EventsBody>(path);
    setRead(fresh === undefined ? null : readOf(fresh));
    first();
    return () => {
      live.current += 1;
    };
  }, [path]);

  return { read, error, busy, first, earlier, fresh: answered === path };
}

// A row and which of the list's events it tells.
export type Listed = { row: EventRow; index: number };

export function listedOf(events: TimelineEvent[]): Listed[] {
  return events.flatMap((event, index) => {
    const row = eventRow(event, index);
    return row === null ? [] : [{ row, index }];
  });
}

function lowered(words: string): string {
  return words.charAt(0).toLowerCase() + words.slice(1);
}

function Row(props: {
  row: EventRow;
  index: number;
  together: boolean;
  chosen: boolean;
  onChoose: () => void;
}) {
  const { row } = props;
  const under = [
    row.where,
    // Said by the chip.
    row.nowNeeds ? null : row.now,
    props.together ? "Began together" : null,
  ]
    .filter((words) => words !== null)
    .map((words, at) => (at === 0 ? words : lowered(words)))
    .join(", ");
  // A service's name and a host's are in the sentence that is its name; an
  // issue has a name of its own, which does not say what became of it.
  const said = row.where !== null && row.word !== "New";
  return (
    <li>
      <button
        type="button"
        class="tl-event"
        aria-current={props.chosen ? "true" : undefined}
        data-row={String(props.index)}
        onClick={props.onChoose}
      >
        <span class="tl-time">{clockOf(row.atMs)}</span>
        <State kind={row.kind} />
        <span class="tl-event-words">
          <span class="tl-event-name">
            <span class={said ? undefined : "sr"}>{`${row.word}:`}</span>{" "}
            {row.name}
          </span>
          {under !== "" && <span class="tl-event-where">{under}</span>}
        </span>
        {row.nowNeeds && <span class="chip amber">Needs you</span>}
      </button>
    </li>
  );
}

function Groups(props: {
  rows: Listed[];
  now: number;
  chosen: number | null;
  onChoose: (index: number) => void;
}) {
  // A story's members that began in one millisecond say so in place.
  const storyKey = (row: EventRow) =>
    `${String(row.storyId)}:${String(row.atMs)}`;
  const counted = new Map<string, number>();
  for (const { row } of props.rows) {
    if (row.storyId === null) continue;
    counted.set(storyKey(row), (counted.get(storyKey(row)) ?? 0) + 1);
  }
  const groups: { name: string; rows: Listed[] }[] = [];
  for (const listed of props.rows) {
    const name = groupOf(listed.row.atMs, props.now);
    const last = groups.at(-1);
    if (last?.name === name) last.rows.push(listed);
    else groups.push({ name, rows: [listed] });
  }
  return (
    <>
      {groups.map((group) => (
        <section key={group.name} class="tl-part" aria-label={group.name}>
          <h2 class="label">{group.name}</h2>
          <ol class="inset">
            {group.rows.map(({ row, index }) => (
              <Row
                key={row.key}
                row={row}
                index={index}
                chosen={index === props.chosen}
                together={
                  row.storyId !== null && (counted.get(storyKey(row)) ?? 0) > 1
                }
                onChoose={() => {
                  props.onChoose(index);
                }}
              />
            ))}
          </ol>
        </section>
      ))}
    </>
  );
}

export type ListProps = {
  choice: Choice;
  list: ReturnType<typeof useEvents>;
  rows: Listed[];
  now: number;
  // The index of the event whose row is marked.
  chosen: number | null;
  // The one service the page is narrowed to, and the way back to its host.
  serviceName: string | null;
  serviceless: string;
  onRange: (range: Range) => void;
  onChoose: (index: number) => void;
  // At the foot, beside Earlier.
  children?: ComponentChildren;
};

// What happened: the range, the rows by part of the day, and at the foot what
// they come to and the way further back.
export function EventList(props: ListProps) {
  const { choice, list, rows } = props;
  const { read, error } = list;
  const filtered = choice.host !== null || choice.kind !== "all";
  const whole =
    read !== null &&
    read.next === null &&
    (choice.range === "30d" || choice.range === "all");
  return (
    <>
      <div class="tl-range">
        <Seg<Range>
          label="Range"
          value={choice.range}
          options={RANGES}
          onChange={props.onRange}
        />
        {props.serviceName !== null && (
          <p class="tl-only">
            {`Only ${props.serviceName}. `}
            <Link href={props.serviceless}>Show the whole host</Link>
          </p>
        )}
      </div>
      <div class="tl-rows-box">
        {read === null ? (
          error === null ? (
            <Held words="Reading what happened." count={8} shape="row" />
          ) : (
            <div class="tl-failed">
              <ErrorAlert message={error} />
              <Button onClick={list.first}>Try again</Button>
            </div>
          )
        ) : rows.length === 0 ? (
          <p class="tl-none">
            {filtered
              ? "Nothing of that kind happened there in this time."
              : "Nothing happened in this time."}
          </p>
        ) : (
          <Groups
            rows={rows}
            now={props.now}
            chosen={props.chosen}
            onChoose={props.onChoose}
          />
        )}
      </div>
      {read !== null && (
        <div class="tl-foot">
          <ErrorAlert message={error} />
          <p>
            {ledeOf(
              rows.map(({ row }) => row),
              read.next !== null,
              choice.range,
            )}
            {whole &&
              ` Panoptes keeps what happened since ${longDate(read.keptSince, props.now)}.`}
          </p>
          {props.children}
          {read.next !== null && (
            <Button disabled={list.busy} onClick={list.earlier}>
              Earlier
            </Button>
          )}
        </div>
      )}
    </>
  );
}

// The list as a panel floating at the left of the lanes.
export function ListPanel(props: ListProps & { onFold: () => void }) {
  return (
    <section class="tl-list glass" aria-label="What happened" tabIndex={-1}>
      <header class="tl-list-head">
        <h1>Every host on one clock</h1>
        <RoundButton label="Fold the list" onClick={props.onFold}>
          <PreviousIcon />
        </RoundButton>
      </header>
      <EventList {...props} />
    </section>
  );
}
