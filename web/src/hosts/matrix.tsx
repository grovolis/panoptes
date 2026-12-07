import { Fragment, type TargetedMouseEvent } from "preact";
import { useState } from "preact/hooks";

import { Strip, type StripCell } from "../charts";
import { count, plural } from "../format";
import { ChevronRightIcon } from "../icons";
import { Link } from "../router";
import { State } from "../ui";
import type { AxisLabel } from "./cells";
import { kindLine } from "./frame";
import {
  type HostState,
  type Service,
  serviceShown,
  type Sort,
  type SortKey,
} from "./model";
import type { Source } from "./sources";
import type { SourceView, StreamView } from "./views";

export type HostRow = {
  source: Source;
  view: SourceView | undefined;
  state: HostState;
  // Those the filter leaves, in the order chosen.
  services: Service[];
  // Every service of the host that is there, whatever the filter.
  total: number;
  // Those whose container went this week, the latest first.
  went: Service[];
  folded: boolean;
};

export type Drawn = { cells: StripCell[]; label: string };

type Chosen = { host: number; stream: number | null } | null;

type Shared = {
  chosen: Chosen;
  needs: ReadonlySet<number>;
  // What is drawn in a row's strip; null while it cannot be.
  draw: (source: Source, stream: StreamView | null) => Drawn | null;
  paneHref: (host: number, stream?: number) => string;
  issuesHref: (host: number, stream?: number) => string;
  // `byKey` when the keyboard opened the row, which then goes into the pane.
  onChoose: (href: string, byKey?: boolean) => void;
  onFold: (host: number) => void;
};

// A row's name, which opens its pane. A plain click keeps the reader's place
// in the list, which the router's own move to a new page would lose.
function RowLink(props: {
  href: string;
  current: boolean;
  onChoose: (href: string, byKey?: boolean) => void;
  children: string;
}) {
  return (
    <Link
      class="hs-name"
      href={props.href}
      // A long name ends in an ellipsis, so the whole of it is here.
      title={props.children}
      aria-current={props.current ? "true" : undefined}
      onClick={(event: TargetedMouseEvent<HTMLAnchorElement>) => {
        // A modified click opens a tab, as on any link.
        if (
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }
        event.preventDefault();
        // Enter on a link is a click that no pointer made.
        props.onChoose(props.href, event.detail === 0);
      }}
    >
      {props.children}
    </Link>
  );
}

// A click anywhere in the row opens it, except on what is itself a control.
function rowClick(href: string, onChoose: (href: string) => void) {
  return (event: TargetedMouseEvent<HTMLTableRowElement>) => {
    const target = event.target;
    if (target instanceof Element && target.closest("a, button") !== null) {
      return;
    }
    onChoose(href);
  };
}

function Issues(props: { n: number; href: string; of: string }) {
  if (props.n <= 0) return null;
  return (
    <Link
      href={props.href}
      aria-label={`${plural(props.n, "open issue")} ${props.of}`}
    >
      {count(props.n)}
    </Link>
  );
}

function ServiceRow(props: Shared & { host: HostRow; service: Service }) {
  const { host, service } = props;
  const { stream } = service;
  const href = props.paneHref(host.source.id, stream.id);
  const chosen =
    props.chosen?.host === host.source.id && props.chosen.stream === stream.id;
  const shown = serviceShown(
    service.state,
    host.state,
    props.needs.has(stream.id),
    stream.state,
  );
  const drawn = props.draw(host.source, stream);
  const what = stream.version ?? stream.image;
  return (
    <tr
      class={chosen ? "hs-svc hs-sel" : "hs-svc"}
      data-row={href}
      onClick={rowClick(href, props.onChoose)}
    >
      <td>
        <div class="hs-first">
          <RowLink href={href} current={chosen} onChoose={props.onChoose}>
            {stream.name}
          </RowLink>
          {what != null && what !== "" && (
            <span class="hs-more">
              <span class="hs-image">{what}</span>
            </span>
          )}
        </div>
      </td>
      <td>
        {shown.kind === null ? (
          <span class="hs-tag">{shown.word}</span>
        ) : (
          <State kind={shown.kind}>{shown.word}</State>
        )}
      </td>
      <td class="hs-num hs-wide">
        {host.state.kind === "serious" ? "" : count(stream.events_per_hour)}
      </td>
      <td class="hs-num hs-wide">
        <Issues
          n={stream.open_issues}
          href={props.issuesHref(host.source.id, stream.id)}
          of={`of ${stream.name}`}
        />
      </td>
      <td class="hs-strip hs-wide">
        {drawn !== null && (
          <Strip thin oneStop cells={drawn.cells} label={drawn.label} />
        )}
      </td>
    </tr>
  );
}

// A service whose container went this week: what it was and since when. It
// is read no more, so it has no figure and no strip, but its issues stay
// until they resolve and its pane still opens.
function GoneRow(props: Shared & { host: HostRow; service: Service }) {
  const { host, service } = props;
  const { stream } = service;
  const href = props.paneHref(host.source.id, stream.id);
  const chosen =
    props.chosen?.host === host.source.id && props.chosen.stream === stream.id;
  const what = stream.version ?? stream.image;
  return (
    <tr
      class={chosen ? "hs-svc hs-gone hs-sel" : "hs-svc hs-gone"}
      data-row={href}
      onClick={rowClick(href, props.onChoose)}
    >
      <td>
        <div class="hs-first">
          <RowLink href={href} current={chosen} onChoose={props.onChoose}>
            {stream.name}
          </RowLink>
          {what != null && what !== "" && (
            <span class="hs-more">
              <span class="hs-image">{what}</span>
            </span>
          )}
        </div>
      </td>
      <td>
        <State kind="aside">{service.state.word}</State>
      </td>
      <td class="hs-num hs-wide" />
      <td class="hs-num hs-wide">
        <Issues
          n={stream.open_issues}
          href={props.issuesHref(host.source.id, stream.id)}
          of={`of ${stream.name}`}
        />
      </td>
      <td class="hs-strip hs-wide" />
    </tr>
  );
}

// What went this week, in one line under the host's services, which opens to
// list them: on a host of one-off containers they would otherwise outnumber
// what is there.
function Went(props: Shared & { host: HostRow }) {
  const { host } = props;
  const chosen = host.went.some(
    (service) =>
      props.chosen?.host === host.source.id &&
      props.chosen.stream === service.stream.id,
  );
  // Open from the start when the address names one of them.
  const [open, setOpen] = useState(chosen);
  return (
    <>
      <tr class="hs-went">
        <td colSpan={2}>
          <button
            type="button"
            class="hs-wentfold"
            aria-expanded={open ? "true" : "false"}
            onClick={() => {
              setOpen(!open);
            }}
          >
            <ChevronRightIcon />
            {`${count(host.went.length)} gone this week`}
          </button>
        </td>
        {/* Over the columns a phone leaves out, as in a network's row. */}
        <td colSpan={3} class="hs-wide" />
      </tr>
      {open &&
        host.went.map((service) => (
          <GoneRow
            {...props}
            key={service.stream.id}
            host={host}
            service={service}
          />
        ))}
    </>
  );
}

function HostRows(props: Shared & { host: HostRow }) {
  const { host } = props;
  const { source, view } = host;
  const href = props.paneHref(source.id);
  const chosen =
    props.chosen?.host === source.id && props.chosen.stream === null;
  const drawn = props.draw(source, null);
  return (
    <>
      <tr
        class={chosen ? "hs-host hs-sel" : "hs-host"}
        data-row={href}
        onClick={rowClick(href, props.onChoose)}
      >
        <td>
          <div class="hs-first">
            {host.total > 0 || host.went.length > 0 ? (
              <button
                type="button"
                class="hs-fold"
                aria-expanded={host.folded ? "false" : "true"}
                aria-label={`The services of ${source.name}`}
                onClick={() => {
                  props.onFold(source.id);
                }}
              >
                <ChevronRightIcon />
              </button>
            ) : (
              <span class="hs-fold" />
            )}
            <RowLink href={href} current={chosen} onChoose={props.onChoose}>
              {source.name}
            </RowLink>
            <span class="hs-more">
              <span class="hs-kind">
                {view === undefined
                  ? kindLine(source.kind)
                  : `${kindLine(source.kind)}, ${plural(host.total, "service")}`}
              </span>
            </span>
          </div>
        </td>
        <td>
          <State kind={host.state.kind}>{host.state.word}</State>
        </td>
        <td class="hs-num hs-wide">
          {view === undefined
            ? ""
            : count(host.state.kind === "serious" ? 0 : view.events_per_hour)}
        </td>
        <td class="hs-num hs-wide">
          <Issues
            n={view?.open_issues ?? 0}
            href={props.issuesHref(source.id)}
            of={`on ${source.name}`}
          />
        </td>
        <td class="hs-strip hs-wide">
          {drawn !== null && (
            <Strip oneStop cells={drawn.cells} label={drawn.label} />
          )}
        </td>
      </tr>
      {!host.folded &&
        host.services.map((service) => (
          <ServiceRow
            {...props}
            key={service.stream.id}
            host={host}
            service={service}
          />
        ))}
      {!host.folded && host.went.length > 0 && <Went {...props} host={host} />}
    </>
  );
}

const COLUMNS: [SortKey, string, string | undefined][] = [
  ["name", "Host and service", undefined],
  ["state", "State", "hs-col-state"],
  ["rate", "Lines an hour", "hs-col-rate hs-num hs-wide"],
  ["issues", "Open issues", "hs-col-open hs-num hs-wide"],
];

// Everything watched, a row each: the networks, their hosts and under each
// host its services, with a strip of the period chosen, and after them a line
// for those that went this week. The columns sort the services within their
// host.
export function Matrix(
  props: Shared & {
    groups: { network: string | null; hosts: HostRow[] }[];
    // Whether any host has a network, and so the groups their names.
    named: boolean;
    axis: AxisLabel[];
    // What the strips show, as the column is named for a screen reader.
    shows: string;
    sort: Sort;
    onSort: (key: SortKey) => void;
  },
) {
  const { sort } = props;
  return (
    <table class="hs-matrix">
      <thead>
        <tr>
          {COLUMNS.map(([key, name, look]) => {
            const on = sort.key === key;
            return (
              <th
                key={key}
                scope="col"
                class={look}
                aria-sort={
                  on ? (sort.dir === 1 ? "ascending" : "descending") : undefined
                }
              >
                <button
                  type="button"
                  class="hs-sort"
                  onClick={() => {
                    props.onSort(key);
                  }}
                >
                  {name}
                  <span aria-hidden="true">
                    {on ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
                  </span>
                </button>
              </th>
            );
          })}
          <th scope="col" class="hs-strip hs-wide">
            <span class="sr">{props.shows}</span>
            <div class="hs-ax" aria-hidden="true">
              {props.axis.map((label, k) => (
                <span
                  key={k}
                  style={{ gridColumn: `span ${String(label.span)}` }}
                >
                  {label.words}
                </span>
              ))}
            </div>
          </th>
        </tr>
      </thead>
      <tbody>
        {props.groups.map((group) => (
          <Fragment key={group.network ?? ""}>
            {props.named && (
              <tr class="hs-network">
                <th colSpan={2} scope="rowgroup">
                  {group.network ?? "No network"}
                </th>
                {/* Over the columns a phone leaves out, so that the row never
                    spans more columns than are shown. */}
                <td colSpan={3} class="hs-wide" />
              </tr>
            )}
            {group.hosts.map((host) => (
              <HostRows {...props} key={host.source.id} host={host} />
            ))}
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}
