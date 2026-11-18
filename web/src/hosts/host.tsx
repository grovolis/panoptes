import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView, StreamView } from "../dashboard/dashboard";
import { ago, clock, count, kindName, midnight, plural } from "../format";
import { Link } from "../router";
import { sourceState, streamState } from "../states";
import { ErrorAlert, messageOf, PageHead, Panel, State } from "../ui";

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; sources: SourceView[]; at: number };

function Crumbs(props: { source?: SourceView }) {
  const network = props.source?.network ?? null;
  return (
    <nav class="crumbs" aria-label="Breadcrumb">
      <Link href="/hosts">Hosts</Link>
      {network !== null && network !== "" && (
        <>
          <span aria-hidden="true">/</span>
          <span class="here">{network}</span>
        </>
      )}
      {props.source !== undefined && (
        <>
          <span aria-hidden="true">/</span>
          <span class="here">{props.source.name}</span>
        </>
      )}
    </nav>
  );
}

function StreamRow(props: { stream: StreamView; now: number }) {
  const { stream, now } = props;
  const [mark, word] = streamState(stream.state);
  return (
    <li>
      <Link class="tr str" href={`/logs?stream=${String(stream.id)}`}>
        <span class="nm">
          <span class="name">{stream.name}</span>
          {stream.no_logs !== null && <small>{stream.no_logs}</small>}
          {stream.error !== null && (
            <small class="problem">{stream.error}</small>
          )}
        </span>
        <span class="st">
          <State mark={mark}>{word}</State>
        </span>
        <span class="num rate">
          {count(stream.events_per_hour)}
          <span class="unit"> lines an hour</span>
        </span>
        <span class="num last">
          {stream.last_event_ms === null
            ? "Never"
            : ago(stream.last_event_ms, now)}
        </span>
        <span class="num open">
          {stream.open_issues > 0 ? count(stream.open_issues) : ""}
        </span>
      </Link>
    </li>
  );
}

function Streams(props: { source: SourceView; now: number }) {
  const { streams } = props.source;
  return (
    <Panel title="Streams" aside={plural(streams.length, "stream")}>
      {streams.length === 0 ? (
        <p class="body muted">No streams yet.</p>
      ) : (
        <>
          <div class="tr str h" aria-hidden="true">
            <span>Stream</span>
            <span>State</span>
            <span class="num">Lines an hour</span>
            <span class="num">Last log line</span>
            <span class="num">Open</span>
          </div>
          <ul class="rows">
            {streams.map((stream) => (
              <StreamRow key={stream.id} stream={stream} now={props.now} />
            ))}
          </ul>
        </>
      )}
    </Panel>
  );
}

function Host(props: { source: SourceView; now: number }) {
  const { source, now } = props;
  const [mark, word] = sourceState(source.state);
  return (
    <>
      <PageHead
        title={source.name}
        meta={
          <span class="host-line">
            <State mark={mark}>{word}</State>
            <span>{kindName(source.kind)}</span>
            <span>
              {`${plural(source.streams.length, "stream")}, ${count(source.events_per_hour)} lines an hour`}
            </span>
            <span>
              {source.last_read_ms === null
                ? "Not read yet"
                : `Read at ${clock(source.last_read_ms, now)}`}
            </span>
          </span>
        }
      >
        <Crumbs source={source} />
      </PageHead>
      {source.error !== null && <p class="host-error">{source.error}</p>}
      <Streams source={source} now={now} />
      <p class="muted">
        <Link href="/hosts">Manage this host on the Hosts page</Link>
      </p>
    </>
  );
}

export function HostPage(props: { id: string }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    // The dashboard is the one answer that gives each host with its streams.
    api<{ sources: SourceView[] }>(
      "GET",
      `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setShown({ kind: "shown", sources: body.sources, at: Date.now() });
      },
      (caught: unknown) => {
        if (!controller.signal.aborted) {
          setShown({ kind: "failed", message: messageOf(caught) });
        }
      },
    );
    return () => {
      controller.abort();
    };
  }, [props.id]);

  switch (shown.kind) {
    case "loading":
      return (
        <>
          <PageHead title="Host">
            <Crumbs />
          </PageHead>
          <p role="status" class="muted">
            Reading the host
          </p>
        </>
      );
    case "failed":
      return (
        <>
          <PageHead title="Host">
            <Crumbs />
          </PageHead>
          <ErrorAlert message={shown.message} />
        </>
      );
    case "shown": {
      const source = shown.sources.find((s) => String(s.id) === props.id);
      if (source === undefined) {
        return (
          <>
            <PageHead title="No such host" />
            <p class="muted">
              There is no host at this address. See{" "}
              <Link href="/hosts">Hosts</Link>.
            </p>
          </>
        );
      }
      return <Host source={source} now={shown.at} />;
    }
  }
}
