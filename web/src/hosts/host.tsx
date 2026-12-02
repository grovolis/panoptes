import { useEffect, useId, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView, StreamView } from "../dashboard/dashboard";
import {
  hostWords,
  type Lane,
  type LanesBody,
  useLanes,
} from "../dashboard/hosts";
import { Cells, Ticks } from "../dashboard/lanes";
import { ago, clock, count, kindName, midnight, plural } from "../format";
import { pinName } from "../issues/actions";
import type { IssueRow } from "../issues/issue";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { issueState, sourceState, streamState } from "../states";
import { ErrorAlert, messageOf, PageHead, Panel, State } from "../ui";

const LANE_HOURS = 72;
const OPEN_SHOWN = 20;

type Issues =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; issues: IssueRow[] };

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
          {stream.pin !== null && (
            <small>
              {`Pinned to ${pinName(stream.pin)}${stream.pin_origin === "suggestion" ? " by a suggestion" : ""}`}
            </small>
          )}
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

function HostLane(props: {
  source: SourceView;
  lanes: LanesBody | null;
  failed: boolean;
  now: number;
}) {
  const { source, lanes } = props;
  const id = useId();
  const lane: Lane | undefined = lanes?.lanes.find(
    (l) => l.source_id === source.id,
  );
  if (props.failed && lanes === null) {
    return <p class="muted">The host's activity could not be read.</p>;
  }
  const [, words] = hostWords(source, lane);
  return (
    <section class="window host-lane" aria-labelledby={id}>
      <div class="win-top">
        <div class="win-title">
          <h2 id={id}>Activity</h2>
          <span>The last three days, an hour a cell</span>
        </div>
      </div>
      <div
        role="img"
        aria-label={`${source.name} over the last three days: ${words}`}
      >
        {lane === undefined ? (
          <span class="cells-gap" />
        ) : (
          <Cells lane={lane} />
        )}
      </div>
      <Ticks lanes={lanes} now={props.now} />
      <p class="says">
        Each cell is an hour, darker for more lines. Amber marks the hours of an
        issue that needs attention now; pale amber, the hours it was already
        open; red, the hours the host could not be reached.
      </p>
    </section>
  );
}

// Without a stream an issue is about the host, or the Home Assistant
// instance, as a whole.
function streamOf(issue: IssueRow, kind: string): string {
  if (issue.stream !== null) return issue.stream.name;
  return kind === "home_assistant" ? "the whole instance" : "the whole host";
}

function OpenIssues(props: { source: SourceView; now: number }) {
  const { source, now } = props;
  const [issues, setIssues] = useState<Issues>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    api<{ issues: IssueRow[] }>(
      "GET",
      `/api/issues?source_id=${String(source.id)}&status=open&limit=${String(OPEN_SHOWN)}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setIssues({ kind: "shown", issues: body.issues });
      },
      (caught: unknown) => {
        if (!controller.signal.aborted) {
          setIssues({ kind: "failed", message: messageOf(caught) });
        }
      },
    );
    return () => {
      controller.abort();
    };
  }, [source.id]);

  return (
    <Panel title="Open issues" aside={plural(source.open_issues, "open issue")}>
      {issues.kind === "loading" && (
        <p role="status" class="body muted">
          Reading the open issues.
        </p>
      )}
      {issues.kind === "failed" && (
        <div class="body">
          <ErrorAlert message={issues.message} />
        </div>
      )}
      {issues.kind === "shown" &&
        (issues.issues.length === 0 ? (
          <p class="body muted">Nothing is open on this host.</p>
        ) : (
          <>
            <div class="tr hiss h" aria-hidden="true">
              <span>State</span>
              <span>Issue</span>
              <span>Stream</span>
              <span class="num seen">Seen</span>
              <span class="num since">Last seen</span>
            </div>
            <ul class="rows">
              {issues.issues.map((issue) => {
                const [mark, word] = issueState(issue);
                return (
                  <li key={issue.id}>
                    <Link class="tr hiss" href={`/issues/${String(issue.id)}`}>
                      <span class="st">
                        <State mark={mark}>{word}</State>
                      </span>
                      <span class="what">
                        <span class="t">
                          <Pattern text={issue.title} />
                        </span>
                        {issue.summary !== null && (
                          <span class="d">{issue.summary}</span>
                        )}
                      </span>
                      <span class="where">
                        <span>{streamOf(issue, source.kind)}</span>
                      </span>
                      <span class="num seen">
                        <span class="sr">Seen </span>
                        {count(issue.count)}
                      </span>
                      <span class="num since">
                        <span class="sr">last seen </span>
                        {ago(issue.last_seen_ms, now)}
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </>
        ))}
      <p class="body host-foot">
        <Link href={`/issues?source=${String(source.id)}&status=all`}>
          All issues on this host
        </Link>
        , resolved ones included.
      </p>
    </Panel>
  );
}

function Host(props: { source: SourceView; now: number }) {
  const { source, now } = props;
  const [mark, word] = sourceState(source.state);
  const { lanes, failed } = useLanes(LANE_HOURS);
  return (
    <div class="host-page">
      <div class="host-head">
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
        <Link class="btn" href="/hosts">
          Manage this host
        </Link>
      </div>
      {source.error !== null && <p class="host-error">{source.error}</p>}
      <HostLane source={source} lanes={lanes} failed={failed} now={now} />
      <OpenIssues source={source} now={now} />
      <Streams source={source} now={now} />
    </div>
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
            Reading the host.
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
