import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, lasting, plural } from "../format";
import { Chip, messageOf } from "../ui";
import {
  Act,
  daysAgo,
  Failed,
  type Named,
  on,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";

export type Entry = {
  kind: string;
  at_ms: number;
  by: string;
  source: Named | null;
  stream: Named | null;
  // What the change is, in the hub's own values. A rule's value, a fact's
  // text and a routine's name are the owner's or from a log: shown as text.
  what: Record<string, unknown>;
  // What it has done since, by name; empty where nothing can be counted.
  since: Record<string, number | null>;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; entries: Entry[]; total: number };

const PAGE = 20;

const DAYS: Record<string, string> = {
  mon: "Mon",
  tue: "Tue",
  wed: "Wed",
  thu: "Thu",
  fri: "Fri",
  sat: "Sat",
  sun: "Sun",
};

const PINS: Record<string, string> = {
  alert: "alert",
  digest: "the digest",
  ignore: "noise",
};

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function whereOf(entry: Entry): string | null {
  if (entry.stream !== null) {
    return on(entry.stream.name, entry.source?.name ?? null);
  }
  return entry.source?.name ?? null;
}

function list(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words.at(-1) ?? ""}`;
}

function daysWords(days: unknown): string {
  const names = Array.isArray(days)
    ? days.flatMap((day) =>
        typeof day === "string" && day in DAYS ? [day] : [],
      )
    : [];
  if (names.length === 7) return "every day";
  return list(names.map((day) => DAYS[day] ?? ""));
}

// What a change is. A kind this page does not know, as a later hub may send,
// is not guessed at.
export function whatWords(entry: Entry): string {
  const where = whereOf(entry);
  const { what } = entry;
  switch (entry.kind) {
    case "rule": {
      const place = where ?? "every host";
      if (what.rule === "stream") return `Ignore everything from ${place}`;
      const lines = what.rule === "title" ? "the pattern" : "lines matching";
      return `Ignore ${lines} ${text(what.value)} on ${place}`;
    }
    case "fact":
      return `Fact about ${where ?? "the whole hub"}: “${text(what.text)}”`;
    case "quiet_hours": {
      const minutes = typeof what.minutes === "number" ? what.minutes : 0;
      return `Quiet hours for ${where ?? "a host"}: ${daysWords(what.days)} from ${text(what.start)}, for ${lasting(0, minutes * 60_000)}`;
    }
    case "pin":
      return `${where ?? "A service"} pinned to ${PINS[text(what.pin)] ?? "a severity"}`;
    case "routine":
      return `Routine ${text(what.name)} on ${where ?? "a service"}`;
    case "watch":
      return `Watch on ${watchTitle(what)}: ${text(what.loud) === "alert" ? "an alert" : "the digest"}`;
    case "rule_removed":
    case "fact_removed":
      return text(what.title);
    default:
      return "A change";
  }
}

// What a watch watches, from the ledger's own fields. Its title is an
// issue's, a topic or a service's name, shown only as text.
function watchTitle(what: Record<string, unknown>): string {
  const title = text(what.title);
  switch (text(what.scope)) {
    case "topic_host":
    case "topic":
      return `anything about “${title}”`;
    case "stream":
      return `everything ${title} logs`;
    default:
      return `“${title}”`;
  }
}

const BY: Record<string, string> = {
  owner: "You",
  accepted: "A suggestion you accepted",
  panoptes: "Panoptes",
  trial: "Panoptes, on trial",
};

export function byWords(by: string): string {
  return BY[by] ?? "";
}

function n(value: number | null | undefined): number {
  return typeof value === "number" ? value : 0;
}

function last(ms: number | null | undefined, now: number): string {
  return typeof ms === "number" ? `, the last ${daysAgo(ms, now)}` : "";
}

// What a change has done since it was made, counted by the hub from what it
// stores. Where nothing can be counted nothing is said, and nothing here
// says that alerts fell because of a change.
export function sinceWords(entry: Entry, now: number = Date.now()): string {
  const { since } = entry;
  switch (entry.kind) {
    case "rule":
      return n(since.matches) === 0
        ? "Has matched nothing yet"
        : `Taken ${plural(n(since.matches), "line")}${last(since.last_matched_ms, now)}`;
    case "fact":
      return n(since.uses) === 0
        ? "Not sent yet"
        : `Sent with ${plural(n(since.uses), "assessment")}${last(since.last_used_ms, now)}`;
    case "quiet_hours": {
      if (n(since.held) === 0) return "Has held nothing yet";
      const held = `Held ${plural(n(since.held), "alert")}`;
      return n(since.stopped) === 0
        ? held
        : `${held}, of which ${count(n(since.stopped))} stopped before the hours ended`;
    }
    case "pin": {
      if (!("held" in since)) return "";
      const worse =
        n(since.escalated) === 0
          ? ""
          : `; ${plural(n(since.escalated), "issue")} got worse since`;
      return n(since.held) === 0 && worse === ""
        ? "Holding nothing back now"
        : `Holding ${n(since.held) === 0 ? "nothing" : plural(n(since.held), "open issue")} back${worse}`;
    }
    case "routine":
      return n(since.missed) === 0
        ? "No run has been missed"
        : `${plural(n(since.missed), "run")} did not come`;
    default:
      return "";
  }
}

// Every standing change to how Panoptes judges, the owner's and its own,
// the newest first, a page at a time.
export function Ledger() {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [asked, setAsked] = useState(0);
  const [more, setMore] = useState(false);

  function read(offset: number) {
    return api<{ entries: Entry[]; total: number }>(
      "GET",
      `/api/tuning/ledger?offset=${String(offset)}&limit=${String(PAGE)}`,
    );
  }

  useEffect(() => {
    let current = true;
    setShown({ kind: "loading" });
    read(0).then(
      (body) => {
        if (current) setShown({ kind: "shown", ...body });
      },
      (caught: unknown) => {
        if (current) setShown({ kind: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      current = false;
    };
  }, [asked]);

  function showMore() {
    if (shown.kind !== "shown" || more) return;
    const had = shown.entries;
    setMore(true);
    read(had.length)
      .then(
        (body) => {
          setShown({
            kind: "shown",
            entries: [...had, ...body.entries],
            total: body.total,
          });
        },
        (caught: unknown) => {
          setShown({ kind: "failed", message: messageOf(caught) });
        },
      )
      .finally(() => {
        setMore(false);
      });
  }

  const now = Date.now();
  return (
    <>
      <Head
        title="What has been changed"
        note={
          <>
            Every rule, fact, pin, quiet hours and routine as it stands, yours
            and what Panoptes made by itself, the newest first, with what each
            has done since. They are changed on their own tabs.
          </>
        }
      />
      <Panel>
        {shown.kind === "loading" && <Reading>Reading the changes.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              setAsked((was) => was + 1);
            }}
          />
        )}
        {shown.kind === "shown" && shown.entries.length === 0 && (
          <p class="tu-note">
            Nothing has been changed yet: no rule, fact, pin, quiet hours,
            routine or watch.
          </p>
        )}
        {shown.kind === "shown" && shown.entries.length > 0 && (
          <>
            <Table label="Changes">
              <thead>
                <tr>
                  <th scope="col">When</th>
                  <th scope="col">What</th>
                  <th scope="col">By</th>
                  <th scope="col">Since then</th>
                </tr>
              </thead>
              <tbody>
                {shown.entries.map((entry, at) => (
                  <tr
                    key={`${entry.kind}:${String(entry.at_ms)}:${String(at)}`}
                  >
                    <td class="tu-quiet tu-nowrap">
                      {clock(entry.at_ms, now)}
                    </td>
                    <th scope="row" class="tu-wide">
                      {whatWords(entry)}
                    </th>
                    <td>
                      {byWords(entry.by) !== "" && (
                        <Chip>{byWords(entry.by)}</Chip>
                      )}
                    </td>
                    <td>{sinceWords(entry, now)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
            {shown.entries.length < shown.total && (
              <div class="tu-acts">
                <span class="tu-note">
                  {count(shown.entries.length)} of {count(shown.total)} shown.
                </span>
                <Act busy={more} onClick={showMore}>
                  Show more
                </Act>
              </div>
            )}
          </>
        )}
      </Panel>
    </>
  );
}
