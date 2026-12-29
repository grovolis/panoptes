import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { clock, count, dateOf, lasting, times } from "../format";
import { ChevronRightIcon } from "../icons";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { Button, ErrorAlert, messageOf, State, useTitle } from "../ui";
import { Delivered, KINDS, type DigestRow } from "./digests";
import { SpotChecks } from "../tuning/spot-checks";
import { itemState } from "./states";

type Item = {
  issue_id: number;
  title: string;
  source: string;
  stream: string | null;
  category: string;
  kind?: string;
  severity: string | null;
  // For an observation, the episodes that began in the period, and of its
  // time in the period how long the longest and all of them held; a digest
  // stored before these were kept has none, and its observation's count is 0.
  count: number;
  longest_ms?: number;
  held_ms?: number;
  summary: string;
  flapping: boolean;
  // Found by its host's first read: there when Panoptes started watching.
  already_there?: boolean;
  // The same, in a digest stored while hosts still had a learning period.
  known_since_learning?: boolean;
  // The model's name for the problem; none on an observation, on an issue it
  // has not named, or in a digest stored before the name was kept.
  topic?: string | null;
  // A line for several issues of one topic: how many, on how many hosts and
  // streams. A digest stored before lines were problems has none.
  issues?: number;
  hosts?: number;
  streams?: number;
};

type Counts = Record<string, Record<string, Record<string, number>>>;

type Neighbour = { id: number; period_end_ms: number };

type DigestBody = DigestRow & {
  reason_sentence: string | null;
  summary: { broke: string; still_broken: string; can_wait: string } | null;
  items: Item[];
  counts: Counts;
  muted: number;
  ignored: number;
  // Problems of hosts still learning, which only a digest from before the
  // first look counted.
  learning: number;
  // The digests made before and after this one.
  older?: Neighbour | null;
  newer?: Neighbour | null;
};

type Left = Pick<DigestBody, "muted" | "ignored" | "learning">;

const CATEGORIES: [string, string][] = [
  ["new", "New"],
  ["worse", "Worse"],
  ["open", "Still open"],
  ["fixed", "Fixed"],
];

const SEVERITIES: Record<string, string> = {
  alert: "Alert",
  digest: "Digest",
};

type Shown =
  | { kind: "loading" }
  | { kind: "missing" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; digest: DigestBody };

// One way to the digest on either side. Where there is none the word stays,
// greyed, so that the other does not move under the pointer.
function Way(props: {
  to: Neighbour | null | undefined;
  word: string;
  back?: boolean;
}) {
  const body = (
    <>
      {props.back === true && <ChevronRightIcon />}
      {props.word}
      {props.to != null && (
        <span class="sr">, {dateOf(props.to.period_end_ms)}</span>
      )}
      {props.back !== true && <ChevronRightIcon />}
    </>
  );
  const name = props.back === true ? "btn dg-back" : "btn";
  return props.to == null ? (
    <a class={name} role="link" aria-disabled="true">
      {body}
    </a>
  ) : (
    <Link class={name} href={`/digests/${String(props.to.id)}`}>
      {body}
    </Link>
  );
}

function Head(props: {
  title: string;
  digest?: DigestBody;
  children?: ComponentChildren;
}) {
  useTitle(props.title);
  return (
    <header class="dg-head">
      <div>
        <h1>{props.title}</h1>
        {props.children}
      </div>
      <div class="dg-tools">
        {props.digest !== undefined && (
          <nav class="dg-step" aria-label="The digests before and after">
            <Way to={props.digest.older} word="Previous" back />
            <Way to={props.digest.newer} word="Next" />
          </nav>
        )}
        <Link class="dg-more" href="/digests">
          All digests
        </Link>
        <Link class="dg-more" href="/">
          Back to Today
        </Link>
      </div>
    </header>
  );
}

function Missing() {
  useTitle("No such digest");
  return (
    <div class="panel lost">
      <h1>No such digest</h1>
      <p>There is no digest at this address.</p>
      <Link class="btn" href="/digests">
        Go to the digests
      </Link>
    </div>
  );
}

function Said(props: { title: string; text: string }) {
  return (
    <>
      <h2>{props.title}</h2>
      {props.text === "" ? (
        <p class="dg-nothing">Nothing to say.</p>
      ) : (
        <p>{props.text}</p>
      )}
    </>
  );
}

function plural(n: number, one: string): string {
  return `${count(n)} ${one}${n === 1 ? "" : "s"}`;
}

function wherever(item: Item): string {
  const where =
    item.stream === null ? item.source : `${item.stream} on ${item.source}`;
  const issues = item.issues ?? 1;
  if (issues <= 1) return where;
  // The first issue's place would stand for all of them, so they are counted.
  const hosts = item.hosts ?? 1;
  const streams = item.streams ?? 0;
  const across = streams > 1 ? `, ${plural(streams, "stream")}` : "";
  if (hosts > 1) {
    return `${plural(issues, "issue")} on ${plural(hosts, "host")}${across}`;
  }
  return `${plural(issues, "issue")} on ${streams > 1 ? item.source : where}${across}`;
}

// An observation is counted by its episodes, never by the passes that saw
// it: an event such as a kill has no length, and one episode, or one that
// began before the period, says only how long it held.
function episodesOf(item: Item): string | null {
  const { held_ms: held, longest_ms: longest = 0 } = item;
  if (held === undefined) return null;
  if (held === 0)
    return item.count > 0 ? `Happened ${times(item.count)}` : null;
  if (item.count <= 1) return `Held ${lasting(0, held)}`;
  return `Began ${times(item.count)}, the longest ${lasting(0, longest)}, ${lasting(0, held)} in all`;
}

function ItemRow(props: { item: Item }) {
  const { item } = props;
  const [kind, word] = itemState(item.category, item.severity);
  const facts = [
    wherever(item),
    item.severity === null
      ? null
      : (SEVERITIES[item.severity] ?? item.severity),
    item.kind === "observation"
      ? episodesOf(item)
      : `Seen ${times(item.count)}`,
    item.flapping ? "Keeps coming back" : null,
    (item.already_there ?? item.known_since_learning) === true
      ? "There when Panoptes started"
      : null,
  ].filter((part) => part !== null);
  const named =
    item.topic != null && item.topic !== "" && item.topic !== item.title;
  return (
    <li>
      <State kind={kind}>{word}</State>
      <div class="dg-what">
        <Link href={`/issues/${String(item.issue_id)}`}>
          {named ? item.topic : <Pattern text={item.title} />}
        </Link>
        {named && (
          <p class="dg-pattern">
            <Pattern text={item.title} />
          </p>
        )}
        <p class="dg-where">
          {facts.map((fact, index) => (
            <span key={index}>{fact}</span>
          ))}
        </p>
        {item.summary !== "" && <p class="dg-says">{item.summary}</p>}
      </div>
    </li>
  );
}

function Category(props: { title: string; items: Item[] }) {
  const heading = useId();
  return (
    <section class="panel dg-panel" aria-labelledby={heading}>
      <h2>
        {/* The count stays out of the section's name. */}
        <span id={heading}>{props.title}</span>
        <span class="dg-n">{count(props.items.length)}</span>
      </h2>
      <ul class="dg-items">
        {props.items.map((item) => (
          <ItemRow key={item.issue_id} item={item} />
        ))}
      </ul>
    </section>
  );
}

function LeftOut(props: { left: Left }) {
  const parts = (
    [
      [props.left.muted, "muted"],
      [props.left.ignored, "ignored"],
      [props.left.learning, "found while learning"],
    ] as const
  )
    .filter(([n]) => n > 0)
    .map(([n, what]) => `${count(n)} ${what}`);
  if (parts.length === 0) return null;
  const listed = parts.reduce((joined, part, n) =>
    n === parts.length - 1 ? `${joined} and ${part}` : `${joined}, ${part}`,
  );
  return <p class="dg-left">{`Not listed: ${listed}.`}</p>;
}

function CountsTable(props: { counts: Counts; left: Left }) {
  const heading = useId();
  const rows = Object.entries(props.counts).flatMap(([source, streams]) =>
    Object.entries(streams).map(([stream, found]) => ({
      source,
      stream,
      found,
    })),
  );
  return (
    <section class="panel dg-panel" aria-labelledby={heading}>
      <h2 id={heading}>Counts</h2>
      {/* Six columns do not fit a phone, so the table scrolls in a box of its
          own, which the keyboard reaches. */}
      <div
        class="dg-scroll"
        role="group"
        aria-labelledby={heading}
        tabIndex={0}
      >
        <table class="dg-table dg-counts" aria-labelledby={heading}>
          <thead>
            <tr>
              <th scope="col">Host</th>
              <th scope="col">Stream</th>
              {CATEGORIES.map(([key, label]) => (
                <th key={key} scope="col" class="dg-num">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(({ source, stream, found }) => (
              <tr key={`${source}\n${stream}`}>
                <td>{source}</td>
                <td>{stream === "" ? "The whole host" : stream}</td>
                {CATEGORIES.map(([key]) => (
                  <td key={key} class="dg-num">
                    {count(found[key] ?? 0)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <LeftOut left={props.left} />
    </section>
  );
}

function Loaded(props: { digest: DigestBody }) {
  const { digest } = props;
  const date = dateOf(digest.period_end_ms);
  const hasCounts = Object.keys(digest.counts).length > 0;
  const reason = useId();
  return (
    <>
      <Head title={`Digest for ${date}`} digest={digest}>
        <p class="dg-facts">
          <span>{`${clock(digest.period_start_ms)} to ${clock(digest.period_end_ms)}`}</span>
          <span>{KINDS[digest.kind] ?? digest.kind}</span>
          <Delivered delivered={digest.delivered} />
        </p>
      </Head>
      <div class="dg-report">
        {digest.summary !== null && (
          <section class="panel dg-panel dg-prose" aria-label="Summary">
            <Said title="What broke" text={digest.summary.broke} />
            <Said title="Still broken" text={digest.summary.still_broken} />
            <Said title="Can wait" text={digest.summary.can_wait} />
          </section>
        )}
        {digest.reason_sentence !== null && (
          <section class="panel dg-panel dg-prose" aria-labelledby={reason}>
            <h2 id={reason}>Written without the model</h2>
            <p>{digest.reason_sentence}</p>
          </section>
        )}
        {digest.kind === "all_clear" && (
          <section class="panel dg-panel dg-prose" aria-label="All clear">
            <p>Nothing to report for this period.</p>
            {!hasCounts && <LeftOut left={digest} />}
          </section>
        )}
        {CATEGORIES.map(([key, label]) => {
          const items = digest.items.filter((item) => item.category === key);
          return items.length === 0 ? null : (
            <Category key={key} title={label} items={items} />
          );
        })}
        {hasCounts && <CountsTable counts={digest.counts} left={digest} />}
        {/* The week's spot check, on a digest of the week it was drawn in. */}
        <SpotChecks through={digest.period_end_ms} />
      </div>
    </>
  );
}

export function Digest(props: { id: string }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const live = useRef(true);

  async function load() {
    setShown({ kind: "loading" });
    try {
      const digest = await api<DigestBody>("GET", `/api/digests/${props.id}`);
      if (live.current) setShown({ kind: "shown", digest });
    } catch (caught) {
      if (!live.current) return;
      if (caught instanceof ApiError && caught.status === 404) {
        setShown({ kind: "missing" });
      } else {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [props.id]);

  let body;
  switch (shown.kind) {
    case "loading":
      body = (
        <>
          <Head title="Digest" />
          <div class="panel dg-panel">
            <p role="status" class="dg-wait">
              Reading the digest.
            </p>
          </div>
        </>
      );
      break;
    case "missing":
      body = <Missing />;
      break;
    case "failed":
      body = (
        <>
          <Head title="Digest" />
          <div class="panel dg-panel dg-failed">
            <ErrorAlert message={shown.message} />
            <Button
              onClick={() => {
                void load();
              }}
            >
              Try again
            </Button>
          </div>
        </>
      );
      break;
    case "shown":
      body = <Loaded digest={shown.digest} />;
      break;
  }
  return <div class="dg">{body}</div>;
}
