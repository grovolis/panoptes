import type { ComponentChildren } from "preact";

import { Strip } from "../charts";
import { clock, count, longDate } from "../format";
import { Pane } from "../pane";
import { Link } from "../router";
import { HostsIcon } from "../icons";
import { PartsWaiting, Together, useLanded } from "../together";
import {
  reachCells,
  spansOf,
  type Sum,
  troubleCells,
  troubleWords,
  type Update,
} from "./cells";
import { kindLine, OpenCount, Part, Rate, StateChip } from "./frame";
import { changeWords, type HostChange, type HostState, reachOf } from "./model";
import { type Read, useRead } from "./reads";
import { Routines } from "./routines-panel";
import type { Source } from "./sources";
import type { HostReach, SourceView } from "./views";

// What the page knows of the chosen host beyond the source itself. Each part
// is left out when its read has not come or has failed, and the pane stands
// without it.
export type HostContext = {
  // Its figures and streams.
  view: SourceView | undefined;
  state: HostState;
  // Its periods out of reach and its maintenance; null until they are read.
  reach: Read<HostReach | undefined>;
  // Its trouble in each of the last 24 hours; null until it is read.
  trouble: Read<Sum[] | undefined>;
  updates: Update[];
  // The networks already used, offered when one is changed.
  networks: string[];
  now: number;
  // Changes when the page reads again.
  refresh: unknown;
  issuesHref: string;
  onClose: () => void;
};

// What the host runs, as its top line says it after where it is.
function runs(source: Source, view: SourceView | undefined): string | null {
  if (source.kind === "home_assistant") {
    const core = view?.streams.find((s) => s.key === "ha:core");
    return core?.version == null ? null : `Core ${core.version}`;
  }
  const versions = view?.versions ?? {};
  const said = [
    versions.docker === undefined ? null : `Docker ${versions.docker}`,
    versions.kernel === undefined ? null : `kernel ${versions.kernel}`,
  ].filter((s): s is string => s !== null);
  return said.length === 0 ? null : said.join(", ");
}

function where(source: Source, view: SourceView | undefined): string {
  const net =
    source.network === null || source.network === ""
      ? kindLine(source.kind)
      : `${kindLine(source.kind)} on the ${source.network} network`;
  const what = runs(source, view);
  return what === null ? `${net}.` : `${net}. ${what}.`;
}

// The state at the pane's top: since when, for a host out of reach now.
function stateWords(context: HostContext): string {
  const { state, now } = context;
  const going = context.reach.body?.outages.at(-1);
  if (state.kind === "serious" && going !== undefined && going.end_ms === null)
    return `Out of reach since ${clock(going.start_ms, now)}`;
  return state.word;
}

function Reach(props: { name: string; context: HostContext }) {
  const { reach, now, view } = props.context;
  useLanded(reach.body !== null || reach.failed);
  if (reach.body === null) {
    return (
      <Part title="In reach, last 7 days">
        <p class="hs-note">
          {reach.failed
            ? "Its reach could not be read."
            : "Reading the last 7 days."}
        </p>
      </Part>
    );
  }
  const said = reachOf(reach.body, now);
  return (
    <Part title="In reach, last 7 days">
      <Strip
        thin
        cells={reachCells(
          spansOf("7d", now),
          reach.body,
          now,
          view?.created_ms,
        )}
        label={`${props.name}: ${said.words}${said.maintenance ? ", with maintenance" : ""}.`}
      />
      <p class="hs-note">{`${said.words}.`}</p>
    </Part>
  );
}

function Trouble(props: { context: HostContext }) {
  const { context } = props;
  const { now, trouble } = context;
  useLanded(trouble.body !== null || trouble.failed);
  const spans = spansOf("24h", now);
  const cells = trouble.failed
    ? null
    : troubleCells({
        period: "24h",
        spans,
        now,
        sums: trouble.body ?? undefined,
        reach: context.reach.body ?? undefined,
        updates: context.updates,
        href: context.issuesHref,
      });
  return (
    <Part title="Trouble, last 24 hours">
      {cells === null ? (
        <p class="hs-note">The last 24 hours could not be read.</p>
      ) : (
        <>
          <Strip
            oneStop
            cells={cells}
            label={`${troubleWords(cells, "24h")}.`}
          />
          <p class="hs-note">
            {`From ${clock(spans[0]?.start ?? now, now)} to now. Amber needs you; darker is further above usual.`}
          </p>
        </>
      )}
    </Part>
  );
}

function firstRead(at: number | null, now: number): string {
  return at === null ? "Still to come" : longDate(at, now);
}

function Facts(props: { source: Source; context: HostContext }) {
  const { view, now } = props.context;
  if (view === undefined) return null;
  // Those that are there: what went is told under what changed.
  const there = view.streams.filter((s) => !s.gone);
  const silent = there.filter((s) => s.state === "silent").length;
  return (
    <Part title="Facts">
      <dl class="hs-kv">
        <dt>Last read</dt>
        <dd>
          {view.last_read_ms === null
            ? "Not yet"
            : clock(view.last_read_ms, now)}
        </dd>
        <dt>Lines an hour</dt>
        <dd>{count(view.events_per_hour)}</dd>
        <dt>Services</dt>
        <dd>
          {count(there.length)}
          {silent > 0 ? `, ${count(silent)} silent` : ""}
        </dd>
        <dt>Watched since</dt>
        <dd>
          {view.created_ms === undefined
            ? "Not known"
            : longDate(view.created_ms, now)}
        </dd>
        <dt>First read</dt>
        <dd>{firstRead(props.source.first_read_ms, now)}</dd>
      </dl>
    </Part>
  );
}

function Changed(props: { source: number; now: number; refresh: unknown }) {
  const changes = useRead<{ changes: HostChange[] }>(
    `/api/sources/${String(props.source)}/changes`,
    props.refresh,
  );
  useLanded(changes.body !== null || changes.failed);
  return (
    <Part title="What changed here this week">
      {changes.failed && <p class="hs-note">What changed could not be read.</p>}
      {changes.body !== null &&
        (changes.body.changes.length === 0 ? (
          <p class="hs-note">Nothing changed in what it runs.</p>
        ) : (
          <ul class="hs-hist">
            {changes.body.changes.map((change) => {
              const words = changeWords(change, props.now);
              return (
                <li
                  key={`${String(change.at_ms)}-${String(change.stream.id)}-${change.kind}`}
                >
                  <time dateTime={new Date(change.at_ms).toISOString()}>
                    {words.when}
                  </time>
                  <div>
                    {words.what}
                    {words.more !== "" && <p>{words.more}</p>}
                  </div>
                </li>
              );
            })}
          </ul>
        ))}
    </Part>
  );
}

// The chosen host: its state, what it is and where, the actions on it, its
// reach, its trouble, its figures, what changed there, its routines and how
// it is read. Each kind of host gives its own actions and boxes.
export function HostPane(props: {
  source: Source;
  context: HostContext;
  waiting?: boolean;
  acts: ComponentChildren;
  boxes?: ComponentChildren;
  // How it is read: the section's heading, its words, its buttons and what
  // they open.
  connTitle: string;
  conn: ComponentChildren;
  connActs?: ComponentChildren;
  connBoxes?: ComponentChildren;
}) {
  const { source, context } = props;
  const { now, view } = context;
  const waiting = props.waiting === true;
  return (
    <Pane
      key={source.id}
      label="The chosen host"
      title={source.name}
      onClose={context.onClose}
      emblem={<HostsIcon />}
      where={<p class="hs-sub">{where(source, view)}</p>}
      lead={
        <>
          <div class="hs-chips">
            <StateChip kind={context.state.kind} word={stateWords(context)} />
            {view !== undefined && (
              <Rate
                n={context.state.kind === "serious" ? 0 : view.events_per_hour}
              />
            )}
            {view !== undefined && view.open_issues > 0 && (
              <OpenCount n={view.open_issues} />
            )}
          </div>
          {source.error !== null && (
            <p
              class={
                source.state === "unreachable" ? "hs-error down" : "hs-error"
              }
            >
              {source.error}
            </p>
          )}
          <div class="hs-acts">
            {props.acts}
            <Link
              class="btn"
              href={`/timeline?range=30d&host=${String(source.id)}`}
            >
              This host's history
            </Link>
          </div>
          <div class="hs-boxes">{props.boxes}</div>
        </>
      }
    >
      <Together subject={String(source.id)} waiting={<PartsWaiting />}>
        {waiting ? (
          <Part title="Services">
            <p class="hs-note">Nothing is read until the host is paired.</p>
          </Part>
        ) : (
          <>
            <Reach name={source.name} context={context} />
            <Trouble context={context} />
            <Facts source={source} context={context} />
            <Changed source={source.id} now={now} refresh={context.refresh} />
            <Routines source={source.id} now={now} refresh={context.refresh} />
          </>
        )}
        <Part title={props.connTitle}>
          <div class="hs-conn">{props.conn}</div>
          {props.connActs !== undefined && (
            <div class="hs-acts">{props.connActs}</div>
          )}
          <div class="hs-boxes">{props.connBoxes}</div>
        </Part>
      </Together>
    </Pane>
  );
}
