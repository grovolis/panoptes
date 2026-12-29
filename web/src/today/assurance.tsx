// What "Nothing needs you" rests on, in three chips that never change place:
// whether the hosts are being read, what is found is judged and a message
// would reach the owner. The hub decides how each stands; this writes the
// words. A line is ticked only on evidence, and never on evidence the page
// can no longer refresh.

import type { ComponentChildren } from "preact";
import { useId, useState } from "preact/hooks";

import { clock, count, midnight, plural } from "../format";
import type { ModelStatus } from "../model-status";
import { Link } from "../router";
import { Chip } from "../ui";

export type AssuranceState = "ok" | "trouble" | "chosen";

export type HostRead = {
  id: number;
  name: string;
  read_ms: number | null;
  why: "host" | "late" | "checks" | "new" | null;
};

export type Watching = {
  state: AssuranceState;
  why: "host" | "late" | "checks" | "new" | "service" | null;
  read_ms: number | null;
  hosts: HostRead[];
  services: { id: number; name: string; source: string }[];
  services_unread: number;
  ignored: number;
};

export type Judging = {
  state: AssuranceState;
  why: "off" | "failing" | "backlog" | "no_model" | "dry_run" | null;
  waiting: number;
  oldest_ms: number | null;
  answered_ms: number | null;
};

export type ChannelReach = {
  id: number;
  name: string;
  sent_ms: number | null;
  failing_since_ms: number | null;
  error: string | null;
};

export type Reaching = {
  state: AssuranceState;
  why: "failing" | "partly" | "no_channel" | "dry_run" | null;
  sent_ms: number | null;
  since_ms: number | null;
  channels: ChannelReach[];
};

export type Assurance = {
  watching: Watching;
  judging: Judging;
  reaching: Reaching;
};

const H = 3_600_000;
const DAY = 24 * H;

// "at 09:40", or with its day when that is not today.
const at = (ms: number, now: number) =>
  ms >= midnight(now) ? `at ${clock(ms, now)}` : clock(ms, now);

// Whether something keeps "Nothing needs you" from being relied on.
export function inDoubt(found: Assurance): boolean {
  return [found.watching, found.judging, found.reaching].some(
    (line) => line.state === "trouble",
  );
}

const since = (ms: number | null, now: number) =>
  ms === null ? "yet" : `since ${clock(ms, now)}`;

function named(hosts: HostRead[], one: string, many: string): string {
  const [first] = hosts;
  return first !== undefined && hosts.length === 1
    ? `${first.name}${one}`
    : `${count(hosts.length)} hosts${many}`;
}

export function watchingWords(found: Watching, now: number): string {
  const of = (why: HostRead["why"]) =>
    found.hosts.filter((host) => host.why === why);
  switch (found.why) {
    case "host": {
      const out = of("host");
      return out.length === 1
        ? named(
            out,
            ` has not been read ${since(out[0]?.read_ms ?? null, now)}`,
            "",
          )
        : `${count(out.length)} hosts are out of reach`;
    }
    case "late":
      return of("late").length === found.hosts.length
        ? `The last read was ${at(found.read_ms ?? now, now)}, more than two intervals ago`
        : named(
            of("late"),
            ` has not been read ${since(of("late")[0]?.read_ms ?? null, now)}`,
            " have not been read for more than two intervals",
          );
    case "service":
      return found.services_unread === 1 && found.services[0] !== undefined
        ? `${found.services[0].name} on ${found.services[0].source} could not be read`
        : `${count(found.services_unread)} services could not be read`;
    case "checks":
      return named(
        of("checks"),
        "’s health checks could not be read",
        "’ health checks could not be read",
      );
    default: {
      const fresh = of("new").length;
      const read = found.hosts.length - fresh;
      if (read === 0 || found.read_ms === null) return "No host read yet";
      const when = at(found.read_ms, now);
      const more = fresh === 0 ? "" : `, ${count(fresh)} not read yet`;
      return read === 1
        ? `1 host read ${when}${more}`
        : `${fresh === 0 ? "All " : ""}${count(read)} hosts read ${when}${more}`;
    }
  }
}

function waits(n: number): string {
  return `${plural(n, "problem")} ${n === 1 ? "is" : "are"} waiting`;
}

function age(ms: number): string {
  if (ms >= 2 * DAY) return plural(Math.floor(ms / DAY), "day");
  return plural(Math.max(1, Math.floor(ms / H)), "hour");
}

export function judgingWords(
  found: Judging,
  judged: number,
  model: Pick<ModelStatus, "sentence">,
  now: number,
): string {
  const then = found.waiting === 0 ? "" : ` ${waits(found.waiting)}.`;
  switch (found.why) {
    case "failing":
      return found.answered_ms === null
        ? `The model is not answering.${then}`
        : `The model has not answered since ${clock(found.answered_ms, now)}.${then}`;
    case "off":
      return `${model.sentence ?? "Panoptes runs without the model."}${then}`;
    case "backlog":
      return `${waits(found.waiting)}, the oldest for ${age(now - (found.oldest_ms ?? now))}`;
    case "no_model":
      return "No model is set up, so rules alone decide";
    case "dry_run":
      return "Dry run is on, so rules alone decide";
    default: {
      const left =
        found.waiting === 0
          ? "none waiting"
          : `${count(found.waiting)} waiting`;
      return judged === 0
        ? `Nothing new to judge today, ${left}`
        : `${plural(judged, "pattern")} judged today, ${left}`;
    }
  }
}

export function reachingWords(found: Reaching, now: number): string {
  switch (found.why) {
    case "failing":
      return `No message has got through ${since(found.since_ms, now)}`;
    case "partly": {
      const failing = found.channels.filter((c) => c.failing_since_ms !== null);
      const [first] = failing;
      const who =
        first !== undefined && failing.length === 1
          ? `${first.name} is failing`
          : `${count(failing.length)} channels are failing`;
      const rest = found.channels.length - failing.length;
      return `${who}. ${rest === 1 ? "One other still reaches" : `${count(rest)} others still reach`} you`;
    }
    case "no_channel":
      return "No channel takes alerts, so you would see problems only here";
    case "dry_run":
      return "Dry run is on, so messages are logged and not sent";
    default:
      return found.sent_ms === null
        ? "No message sent lately"
        : `Last message sent ${at(found.sent_ms, now)}`;
  }
}

// What a phone has room for while a line has nothing to report; null where
// only the whole sentence will do.
function watchingShort(found: Watching): string | null {
  return found.why === null &&
    found.read_ms !== null &&
    found.hosts.length > 0 &&
    found.hosts.every((host) => host.why === null)
    ? plural(found.hosts.length, "host")
    : null;
}

function judgingShort(found: Judging): string | null {
  if (found.why !== null) return null;
  return found.waiting === 0
    ? "none waiting"
    : `${count(found.waiting)} waiting`;
}

function reachingShort(found: Reaching, now: number): string | null {
  return found.why === null && found.sent_ms !== null
    ? clock(found.sent_ms, now)
    : null;
}

type Look = AssuranceState | "old";

// Said to a screen reader, whose user does not see the mark.
const LOOKS: Record<Look, string> = {
  ok: "Working",
  trouble: "In trouble",
  chosen: "Off",
  old: "Not known now",
};

const MARKS: Record<Look, string> = {
  ok: "M3 8.5l3.2 3.2L13 4.8",
  trouble: "M4 4l8 8M12 4l-8 8",
  chosen: "M3.5 8h9",
  old: "M3.5 8h9",
};

type Line = {
  name: string;
  look: Look;
  words: string;
  more: ComponentChildren;
};

// The chips, then what the open one rests on: one place for all three, after
// them as it is drawn, so that reading and the keyboard go down the page.
function Lines(props: { lines: Line[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const id = useId();
  const shown = props.lines.find((line) => line.name === open);
  return (
    <>
      <ul class="assurance" aria-label="What this rests on">
        {props.lines.map(({ name, look, words }) => (
          <li key={name} class={`a-${look}`}>
            <Chip
              expanded={name === open}
              controls={name === open ? id : undefined}
              onClick={() => {
                setOpen(name === open ? null : name);
              }}
            >
              <svg
                class="icon"
                viewBox="0 0 16 16"
                role="img"
                aria-label={LOOKS[look]}
              >
                <path d={MARKS[look]} />
              </svg>
              <b>{name}</b>
              {words}
            </Chip>
          </li>
        ))}
      </ul>
      {shown !== undefined && (
        <div class="well opened" id={id} role="region" aria-label={shown.name}>
          {shown.more}
        </div>
      )}
    </>
  );
}

function hostLine(host: HostRead, now: number): string {
  switch (host.why) {
    case "new":
      return "Not read yet";
    case "host":
      return `Out of reach. Last read ${host.read_ms === null ? "never" : clock(host.read_ms, now)}`;
    case "checks":
      return "Read, but its health checks were not";
    default:
      return host.read_ms === null
        ? "Not read yet"
        : `Read ${at(host.read_ms, now)}`;
  }
}

function channelLine(channel: ChannelReach, now: number): string {
  if (channel.failing_since_ms !== null) {
    return `Failing since ${clock(channel.failing_since_ms, now)}. ${channel.error ?? ""}`.trim();
  }
  return channel.sent_ms === null
    ? "Nothing sent lately"
    : `Last sent ${at(channel.sent_ms, now)}`;
}

export function AssuranceLines(props: {
  found: Assurance;
  model: ModelStatus;
  // Today's figures, the ones the page's own funnel shows.
  judged: number;
  told: number;
  // The page cannot be refreshed, so what it says was true may not be now.
  old: boolean;
  // On a phone a line that is well is said in a word or two.
  short: boolean;
  now: number;
}) {
  const { found, model, now } = props;
  const { watching, judging, reaching } = found;
  const look = (state: AssuranceState): Look =>
    props.old && state === "ok" ? "old" : state;
  const said = (short: string | null, words: string) =>
    props.short && short !== null ? short : words;
  const more = watching.services_unread - watching.services.length;
  const lines: Line[] = [
    {
      name: "Watching",
      look: look(watching.state),
      words: said(watchingShort(watching), watchingWords(watching, now)),
      more: (
        <>
          {" "}
          <dl>
            {watching.hosts.map((host) => (
              <div key={host.id}>
                <dt>{host.name}</dt>
                <dd>{hostLine(host, now)}</dd>
              </div>
            ))}
            {watching.services.map((service) => (
              <div key={`service-${String(service.id)}`}>
                <dt>{`${service.name} on ${service.source}`}</dt>
                <dd>Could not be read</dd>
              </div>
            ))}
          </dl>
          {more > 0 && (
            <p>{`${plural(more, "more service")} could not be read.`}</p>
          )}
          {watching.ignored > 0 && (
            <p>{`${plural(watching.ignored, "service")} ${watching.ignored === 1 ? "is" : "are"} set to be ignored.`}</p>
          )}
          <p>
            <Link href="/hosts">Hosts</Link>
          </p>
        </>
      ),
    },
    {
      name: "Judging",
      look: look(judging.state),
      words: said(
        judgingShort(judging),
        judgingWords(judging, props.judged, model, now),
      ),
      more: (
        <>
          {" "}
          <p>
            {props.judged === 0
              ? "Nothing judged yet today."
              : `Of ${count(props.judged)} judged today, ${count(props.told)} ${props.told === 1 ? "was" : "were"} worth telling you.`}
            {judging.oldest_ms !== null &&
              ` ${waits(judging.waiting)}, the oldest since ${clock(judging.oldest_ms, now)}.`}
            {model.model !== null && ` The model is ${model.model}.`}
          </p>
          {judging.state === "ok" && judging.waiting === 0 && (
            <p>
              This says that everything found was judged, not that every
              judgement was right.
            </p>
          )}
          <p>
            <Link href="/issues?tab=ongoing">What it judged can wait</Link>
            <Link href="/settings/model">Model providers</Link>
          </p>
        </>
      ),
    },
    {
      name: "Reaching you",
      look: look(reaching.state),
      words: said(reachingShort(reaching, now), reachingWords(reaching, now)),
      more: (
        <>
          {" "}
          {reaching.channels.length > 0 && (
            <dl>
              {reaching.channels.map((channel) => (
                <div key={channel.id}>
                  <dt>{channel.name}</dt>
                  <dd>{channelLine(channel, now)}</dd>
                </div>
              ))}
            </dl>
          )}
          <p>
            Sent means that the channel took the message, not that a device
            showed it.
          </p>
          <p>
            <Link href="/settings/notifications">Notifications</Link>
          </p>
        </>
      ),
    },
  ];
  return <Lines lines={lines} />;
}
