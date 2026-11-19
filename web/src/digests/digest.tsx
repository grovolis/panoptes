import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { clock, count, dateOf, times } from "../format";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { digestItemState } from "../states";
import { Button, ErrorAlert, messageOf, PageHead, Panel, State } from "../ui";
import { Delivered, KINDS, type DigestRow } from "./digests";

type Item = {
  issue_id: number;
  title: string;
  source: string;
  stream: string | null;
  category: string;
  kind?: string;
  severity: string | null;
  count: number;
  summary: string;
  flapping: boolean;
  known_since_learning: boolean;
};

type Counts = Record<string, Record<string, Record<string, number>>>;

type DigestBody = DigestRow & {
  reason_sentence: string | null;
  summary: { broke: string; still_broken: string; can_wait: string } | null;
  items: Item[];
  counts: Counts;
  muted: number;
  ignored: number;
  learning: number;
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

function Crumbs(props: { here?: string }) {
  return (
    <nav class="crumbs" aria-label="Breadcrumb">
      <Link href="/digests">Digests</Link>
      <span aria-hidden="true">/</span>
      {props.here !== undefined && <span class="here">{props.here}</span>}
    </nav>
  );
}

function Said(props: { text: string }) {
  return props.text === "" ? (
    <p class="muted">Nothing to say.</p>
  ) : (
    <p>{props.text}</p>
  );
}

function Summary(props: { summary: NonNullable<DigestBody["summary"]> }) {
  const { summary } = props;
  return (
    <Panel title="Summary">
      <div class="body digest-summary">
        <h3>What broke</h3>
        <Said text={summary.broke} />
        <h3>Still broken</h3>
        <Said text={summary.still_broken} />
        <h3>Can wait</h3>
        <Said text={summary.can_wait} />
      </div>
    </Panel>
  );
}

function wherever(item: Item): string {
  return item.stream === null
    ? item.source
    : `${item.stream} on ${item.source}`;
}

function ItemState(props: { item: Item }) {
  const [mark, word] = digestItemState(
    props.item.category,
    props.item.severity,
  );
  return <State mark={mark}>{word}</State>;
}

function Category(props: { title: string; items: Item[] }) {
  return (
    <Panel title={props.title}>
      <ul class="digest-items">
        {props.items.map((item) => (
          <li key={item.issue_id}>
            <ItemState item={item} />
            <div class="digest-what">
              <Link href={`/issues/${String(item.issue_id)}`}>
                <Pattern text={item.title} />
              </Link>
              <span class="sub">
                {[
                  wherever(item),
                  item.severity === null
                    ? null
                    : (SEVERITIES[item.severity] ?? item.severity),
                  item.kind === "observation"
                    ? null
                    : `Seen ${times(item.count)}`,
                  item.flapping ? "Keeps coming back" : null,
                  item.known_since_learning ? "There since learning" : null,
                ]
                  .filter((part) => part !== null)
                  .join(" · ")}
              </span>
              {item.summary !== "" && <span class="said">{item.summary}</span>}
            </div>
          </li>
        ))}
      </ul>
    </Panel>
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
  return <p class="muted">{`Not listed: ${listed}.`}</p>;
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
    <section class="panel surface" aria-labelledby={heading}>
      <header>
        <h2 id={heading}>Counts</h2>
      </header>
      <table class="stack-sm" aria-labelledby={heading}>
        <thead>
          <tr>
            <th scope="col">Source</th>
            <th scope="col">Stream</th>
            {CATEGORIES.map(([key, label]) => (
              <th key={key} scope="col" class="num">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ source, stream, found }) => (
            <tr key={`${source}\n${stream}`}>
              <td class="kind">{source}</td>
              <td data-label="Stream">
                {stream === "" ? "The source as a whole" : stream}
              </td>
              {CATEGORIES.map(([key, label]) => (
                <td key={key} class="num" data-label={label}>
                  {count(found[key] ?? 0)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <div class="panel-foot">
        <LeftOut left={props.left} />
      </div>
    </section>
  );
}

function Loaded(props: { digest: DigestBody }) {
  const { digest } = props;
  const date = dateOf(digest.period_end_ms);
  const hasCounts = Object.keys(digest.counts).length > 0;
  return (
    <>
      <PageHead
        title={`Digest for ${date}`}
        meta={
          <>
            {`${clock(digest.period_start_ms)} to ${clock(digest.period_end_ms)} · `}
            <b>{KINDS[digest.kind] ?? digest.kind}</b>
            {" · "}
            <Delivered delivered={digest.delivered} />
          </>
        }
      >
        <Crumbs here={date} />
      </PageHead>
      <div class="stack">
        {digest.summary !== null && <Summary summary={digest.summary} />}
        {digest.reason_sentence !== null && (
          <Panel title="Written without the model">
            <p class="body">{digest.reason_sentence}</p>
          </Panel>
        )}
        {digest.kind === "all_clear" && (
          <section class="panel surface headless" aria-label="All clear">
            <div class="body">
              <p>Nothing to report for this period.</p>
              {!hasCounts && <LeftOut left={digest} />}
            </div>
          </section>
        )}
        {CATEGORIES.map(([key, label]) => {
          const items = digest.items.filter((item) => item.category === key);
          return items.length === 0 ? null : (
            <Category key={key} title={label} items={items} />
          );
        })}
        {hasCounts && <CountsTable counts={digest.counts} left={digest} />}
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

  switch (shown.kind) {
    case "loading":
      return (
        <>
          <PageHead title="Digest">
            <Crumbs />
          </PageHead>
          <p role="status" class="muted">
            Reading the digest
          </p>
        </>
      );
    case "missing":
      return (
        <>
          <PageHead title="No such digest">
            <Crumbs />
          </PageHead>
          <section class="panel surface headless">
            <p class="body muted">
              There is no digest at this address.{" "}
              <Link href="/digests">Go to the digests</Link>
            </p>
          </section>
        </>
      );
    case "failed":
      return (
        <>
          <PageHead title="Digest">
            <Crumbs />
          </PageHead>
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
        </>
      );
    case "shown":
      return <Loaded digest={shown.digest} />;
  }
}
