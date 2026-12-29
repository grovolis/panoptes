import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, dateOf, plural } from "../format";
import { Link } from "../router";
import { messageOf, Seg } from "../ui";
import { Failed, on, Head, Panel, Reading, Table, type Named } from "./parts";

export type Week = { from_ms: number; alerts: number; quietened: number };

export type Service = {
  source: Named;
  // Nothing for a problem of the host itself.
  stream: Named | null;
  alerts: number;
  needed: number;
  quietened: number;
  cleared: number;
  // Those of the alerts that learning never tunes.
  fixed: number;
  reading: string;
  pin: string | null;
  origin: string | null;
};

export type Scorecard = {
  days: number;
  kept_days: number;
  alerts: number;
  needed: number;
  quietened: number;
  cleared: number;
  // Of the alerts, those asked about in a conversation after they were sent.
  looked_into?: number;
  raised: number;
  weeks: Week[];
  services: Service[];
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; card: Scorecard };

type Period = "7" | "30" | "90";

const PERIODS: [Period, string][] = [
  ["7", "7 days"],
  ["30", "30 days"],
  ["90", "90 days"],
];

// More dots than this would not fit a phone's line, and say no more than the
// sentence beside them.
const MAX_DOTS = 20;

function nameOf(service: Service): string {
  return service.stream === null
    ? service.source.name
    : on(service.stream.name, service.source.name);
}

// How many of the period's alerts were worth sending, which is all but those
// the owner quietened, and where the quietened came from: a service is named
// only where it can be counted, never what its alerts were about.
export function verdictWords(card: Scorecard): [string, string] {
  const { alerts, quietened } = card;
  const worth = alerts - quietened;
  const lead =
    alerts === 1
      ? `The one alert was ${worth === 1 ? "" : "not "}worth sending.`
      : worth === alerts
        ? `All ${count(alerts)} alerts were worth sending.`
        : worth === 0
          ? `None of the ${count(alerts)} alerts was worth sending.`
          : `${count(worth)} of ${count(alerts)} alerts were worth sending.`;
  if (quietened === 0) {
    return [
      lead,
      alerts === 1 ? "You did not quieten it." : "You quietened none.",
    ];
  }
  const from = card.services.filter((service) => service.quietened > 0);
  const [only] = from;
  if (quietened === 1) {
    const who = worth === 0 ? "It" : "The other";
    return [lead, only === undefined ? "" : `${who} was from ${nameOf(only)}.`];
  }
  const who = worth === 0 ? "They" : `The other ${count(quietened)}`;
  if (from.length === 1 && only !== undefined) {
    return [lead, `${who} were all from ${nameOf(only)}.`];
  }
  return [lead, `${who} came from ${plural(from.length, "service")}.`];
}

const PINNED: Record<string, string> = {
  digest: "In the digest only",
  alert: "Always alerts",
  ignore: "Treated as noise",
};

const READINGS: Record<string, string> = {
  right: "About right",
  mixed: "Too loud at times",
  loud: "Too loud",
  suggested_digest: "Too loud: digest only is suggested",
  suggested_alert: "Too quiet: alerting on all of it is suggested",
  fixed: "Container and host problems, which learning leaves alone",
};

// What Panoptes makes of a service's alerts. A reading this page does not
// know, as a later hub may send, is left unsaid.
export function readingWords(service: Service): string {
  if (service.reading === "pinned") {
    const pinned = PINNED[service.pin ?? ""];
    if (pinned === undefined) return "";
    if (service.origin === "trial") return `${pinned}, on trial by Panoptes`;
    return service.origin === "suggestion"
      ? `${pinned}, by a suggestion you accepted`
      : `${pinned}, pinned by you`;
  }
  return READINGS[service.reading] ?? "";
}

function reading(service: Service): ComponentChildren {
  const words = readingWords(service);
  // The part after the colon is what the Suggestions tab is asking.
  const at = words.indexOf(": ");
  if (!service.reading.startsWith("suggested_") || at < 0) return words;
  return (
    <>
      {words.slice(0, at + 2)}
      <Link href="/tuning">{words.slice(at + 2)}</Link>
    </>
  );
}

function weekWords(week: Week): string {
  const { alerts, quietened } = week;
  if (alerts === 0) return "none";
  if (quietened === 0) return count(alerts);
  if (quietened < alerts) {
    return `${count(alerts)}, of which you quietened ${count(quietened)}`;
  }
  const all =
    alerts === 1 ? "which" : alerts === 2 ? "both of which" : "all of which";
  return `${count(alerts)}, ${all} you quietened`;
}

// The chart in words, since a screen reader is given these and not the
// columns.
export function weeksWords(weeks: Week[]): string {
  const said = weeks.map(weekWords).join("; ");
  return weeks.length === 1
    ? `Alerts in the last week: ${said}.`
    : `Alerts in each of the last ${String(weeks.length)} weeks, oldest first: ${said}.`;
}

function tipOf(week: Week): string {
  const from = `The week from ${dateOf(week.from_ms)}`;
  if (week.alerts === 0) return `${from}: no alerts`;
  const quietened =
    week.quietened > 0
      ? `, of which you quietened ${count(week.quietened)}`
      : "";
  return `${from}: ${plural(week.alerts, "alert")}${quietened}`;
}

function share(part: number, whole: number): string {
  return `${String(Math.round((part / whole) * 100))}%`;
}

// Alerts a week, oldest first: a column for each week, as tall as its
// alerts, with those the owner quietened pale at its top.
function Weeks(props: { weeks: Week[] }) {
  const { weeks } = props;
  const most = Math.max(...weeks.map((week) => week.alerts));
  const [first] = weeks;
  if (first === undefined || most === 0) return null;
  return (
    <div class="inset tu-weeks">
      <p>
        <b>Alerts a week</b>
        {weeks.length === 1
          ? "the last week"
          : `the last ${String(weeks.length)} weeks`}
      </p>
      <div class="tu-cols" role="img" aria-label={weeksWords(weeks)}>
        {weeks.map((week) => (
          <i
            key={week.from_ms}
            style={{ height: share(week.alerts, most) }}
            data-tip={tipOf(week)}
          >
            {week.alerts > 0 && (
              <b style={{ height: share(week.quietened, week.alerts) }} />
            )}
          </i>
        ))}
      </div>
      <p class="tu-axis" aria-hidden="true">
        <span>{dateOf(first.from_ms)}</span>
        <span class="tu-keys">
          <span>
            <i />
            worth sending
          </span>
          <span>
            <i class="quiet" />
            you quietened
          </span>
        </span>
        <span>now</span>
      </p>
    </div>
  );
}

function Figures(props: { card: Scorecard }) {
  const { card } = props;
  const figures: [number, string, string][] = [
    [
      card.alerts,
      card.alerts === 1 ? "alert sent" : "alerts sent",
      `${plural(card.raised, "issue")} raised in the period`,
    ],
    [
      card.needed,
      "needed you",
      (card.looked_into ?? 0) > 0
        ? `resolved by you, or still open; ${count(card.looked_into ?? 0)} you asked the model about`
        : "resolved by you, or still open",
    ],
    [card.quietened, "you quietened", "muted, ignored or pinned down"],
    [card.cleared, "cleared alone", "stopped with nothing from you"],
  ];
  return (
    <ul class="tu-figs" aria-label="Alerts in the period">
      {figures.map(([n, name, what]) => (
        <li key={name} class="well">
          <b>{count(n)}</b>
          <span>{name}</span>
          <small>{what}</small>
        </li>
      ))}
    </ul>
  );
}

function Verdict(props: { card: Scorecard }) {
  const { card } = props;
  const [lead, rest] = verdictWords(card);
  const worth = card.alerts - card.quietened;
  return (
    <p class="tu-verdict">
      {card.alerts <= MAX_DOTS && (
        // The sentence says what the dots show.
        <span class="tu-dots" aria-hidden="true">
          {Array.from({ length: card.alerts }, (_, at) => (
            <i key={at} class={at < worth ? "dark" : "miss"} />
          ))}
        </span>
      )}
      <span>
        <strong>{lead}</strong> {rest}
      </span>
    </p>
  );
}

const COLUMNS: [keyof Service, string][] = [
  ["alerts", "Alerts"],
  ["needed", "Needed you"],
  ["quietened", "Quietened"],
  ["cleared", "Cleared alone"],
];

function Services(props: { services: Service[] }) {
  return (
    <Table label="Alerts by service">
      <thead>
        <tr>
          <th scope="col">Service</th>
          {COLUMNS.map(([key, label]) => (
            <th key={key} scope="col" class="tu-num">
              {label}
            </th>
          ))}
          <th scope="col">What Panoptes makes of it</th>
        </tr>
      </thead>
      <tbody>
        {props.services.map((service) => (
          <tr
            key={`${String(service.source.id)}:${String(service.stream?.id ?? "")}`}
          >
            <th scope="row">{nameOf(service)}</th>
            {COLUMNS.map(([key]) => (
              <td key={key} class="tu-num">
                {count(service[key] as number)}
              </td>
            ))}
            <td>
              {reading(service)}
              {service.fixed > 0 && service.reading !== "fixed" && (
                <span class="tu-under">
                  {service.fixed === 1
                    ? "1 of them was a container or host problem"
                    : `${count(service.fixed)} of them were container or host problems`}
                </span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}

// How well Panoptes judged: every alert it delivered in a period and what
// became of it, where only an alert the owner quietened counts against it.
export function Scored() {
  const [days, setDays] = useState<Period>("30");
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    // A slower answer to an earlier choice must not replace the later one.
    let current = true;
    setShown({ kind: "loading" });
    api<Scorecard>("GET", `/api/tuning/scorecard?days=${days}`).then(
      (card) => {
        if (current) setShown({ kind: "shown", card });
      },
      (caught: unknown) => {
        if (current) setShown({ kind: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      current = false;
    };
  }, [days, asked]);

  const card = shown.kind === "shown" ? shown.card : null;
  return (
    <>
      <Head
        title="How well it judged"
        note={
          <>
            Every alert it sent in the period, and what became of it. An alert
            you muted, ignored or pinned down counts against it.
          </>
        }
      >
        <Seg label="Period" value={days} options={PERIODS} onChange={setDays} />
      </Head>
      <Panel>
        {shown.kind === "loading" && <Reading>Reading the alerts.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              setAsked((n) => n + 1);
            }}
          />
        )}
        {card !== null && card.kept_days < card.days && (
          <p class="tu-note">
            A resolved issue's history is kept for {count(card.kept_days)} days,
            so older alerts may be missing.
          </p>
        )}
        {card !== null && card.alerts === 0 && (
          <p class="tu-note">
            No alert was sent in the last {String(card.days)} days, so there is
            nothing to score.
          </p>
        )}
        {card !== null && card.alerts > 0 && (
          <>
            <Figures card={card} />
            <Verdict card={card} />
          </>
        )}
        {card !== null && <Weeks weeks={card.weeks} />}
        {card !== null && card.alerts > 0 && (
          <Services services={card.services} />
        )}
      </Panel>
    </>
  );
}
