import {
  type ComponentChildren,
  Fragment,
  type TargetedMouseEvent,
} from "preact";
import { useState } from "preact/hooks";

import { rowAhead } from "../ahead";
import { Strip, type StripCell } from "../charts";
import { count, plural } from "../format";
import { ChevronRightIcon } from "../icons";
import { Link } from "../router";
import { Select } from "../fields";
import { State } from "../ui";
import type { AxisLabel } from "./cells";
import { kindLine } from "./frame";
import {
  type HostState,
  saysNothing,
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
  // A phone's window: a row is its name, what it says under that, and its
  // strip.
  narrow: boolean;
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

// Under its column's heading the figure alone; on a phone, where the heading
// is out of sight, the figure says what it counts.
function Issues(props: {
  n: number;
  href: string;
  of: string;
  narrow: boolean;
}) {
  if (props.n <= 0) return null;
  return (
    <Link
      class={props.narrow ? "hs-open" : undefined}
      href={props.href}
      aria-label={`${plural(props.n, "open issue")} ${props.of}`}
    >
      {props.narrow ? `${count(props.n)} open` : count(props.n)}
    </Link>
  );
}

// A cell a few pixels wide is no target for a finger, so on a phone the strip
// is a picture and its row the one target, opening the pane where the period
// is drawn at length.
function still(cells: StripCell[]): StripCell[] {
  return cells.map((cell) => {
    const { href, ...rest } = cell;
    return href === undefined ? cell : rest;
  });
}

// A phone's row: the name, under it what the row says in the same cell, and
// the strip, so that a screen reader reads a row once and in order.
function NarrowRow(props: {
  look: string;
  href: string;
  onChoose: (href: string) => void;
  first: ComponentChildren;
  said: ComponentChildren;
  strip: ComponentChildren;
}) {
  return (
    <tr
      class={props.look}
      data-row={props.href}
      onClick={rowClick(props.href, props.onChoose)}
      {...rowAhead(props.href)}
    >
      <td>
        <div class="hs-first">{props.first}</div>
        {props.said}
      </td>
      <td class="hs-strip">{props.strip}</td>
    </tr>
  );
}

// What a phone's row says under its name: a state worth reading and the
// count of open issues, or nothing when there is neither.
function Said(props: { state: ComponentChildren; issues: ComponentChildren }) {
  if (props.state === null && props.issues === null) return null;
  return (
    <div class="hs-line">
      {props.state}
      {props.issues}
    </div>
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
  const issues =
    stream.open_issues > 0 ? (
      <Issues
        n={stream.open_issues}
        href={props.issuesHref(host.source.id, stream.id)}
        of={`of ${stream.name}`}
        narrow={props.narrow}
      />
    ) : null;
  if (props.narrow) {
    return (
      <NarrowRow
        look={chosen ? "hs-svc hs-sel" : "hs-svc"}
        href={href}
        onChoose={props.onChoose}
        first={
          <RowLink href={href} current={chosen} onChoose={props.onChoose}>
            {stream.name}
          </RowLink>
        }
        said={
          <Said
            state={
              shown.kind === null ? (
                saysNothing(shown, stream.state) ? null : (
                  <span class="hs-tag">{shown.word}</span>
                )
              ) : (
                <State kind={shown.kind}>{shown.word}</State>
              )
            }
            issues={issues}
          />
        }
        strip={
          drawn !== null && (
            <Strip thin cells={still(drawn.cells)} label={drawn.label} />
          )
        }
      />
    );
  }
  return (
    <tr
      class={chosen ? "hs-svc hs-sel" : "hs-svc"}
      data-row={href}
      onClick={rowClick(href, props.onChoose)}
      {...rowAhead(href)}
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
      <td class="hs-cut" title={shown.word}>
        {shown.kind === null ? (
          <span class="hs-tag">{shown.word}</span>
        ) : (
          <State kind={shown.kind}>{shown.word}</State>
        )}
      </td>
      <td class="hs-num hs-wide hs-c-rate">
        {host.state.kind === "serious" ? "" : count(stream.events_per_hour)}
      </td>
      <td class="hs-num hs-wide">{issues}</td>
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
  const issues =
    stream.open_issues > 0 ? (
      <Issues
        n={stream.open_issues}
        href={props.issuesHref(host.source.id, stream.id)}
        of={`of ${stream.name}`}
        narrow={props.narrow}
      />
    ) : null;
  const state = <State kind="aside">{service.state.word}</State>;
  if (props.narrow) {
    return (
      <NarrowRow
        look={chosen ? "hs-svc hs-gone hs-sel" : "hs-svc hs-gone"}
        href={href}
        onChoose={props.onChoose}
        first={
          <RowLink href={href} current={chosen} onChoose={props.onChoose}>
            {stream.name}
          </RowLink>
        }
        said={<Said state={state} issues={issues} />}
        strip={null}
      />
    );
  }
  return (
    <tr
      class={chosen ? "hs-svc hs-gone hs-sel" : "hs-svc hs-gone"}
      data-row={href}
      onClick={rowClick(href, props.onChoose)}
      {...rowAhead(href)}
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
      <td class="hs-cut" title={service.state.word}>
        {state}
      </td>
      <td class="hs-num hs-wide hs-c-rate" />
      <td class="hs-num hs-wide">{issues}</td>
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
        {/* Over the columns a phone has not, as in a network's row. */}
        {!props.narrow && (
          <>
            <td class="hs-wide hs-c-rate" />
            <td colSpan={2} class="hs-wide" />
          </>
        )}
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
  const fold =
    host.total > 0 || host.went.length > 0 ? (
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
    );
  const name = (
    <RowLink href={href} current={chosen} onChoose={props.onChoose}>
      {source.name}
    </RowLink>
  );
  const state = <State kind={host.state.kind}>{host.state.word}</State>;
  const n = view?.open_issues ?? 0;
  const issues =
    n > 0 ? (
      <Issues
        n={n}
        href={props.issuesHref(source.id)}
        of={`on ${source.name}`}
        narrow={props.narrow}
      />
    ) : null;
  return (
    <>
      {props.narrow ? (
        <NarrowRow
          look={chosen ? "hs-host hs-sel" : "hs-host"}
          href={href}
          onChoose={props.onChoose}
          first={
            <>
              {fold}
              {name}
            </>
          }
          said={<Said state={state} issues={issues} />}
          strip={
            drawn !== null && (
              <Strip cells={still(drawn.cells)} label={drawn.label} />
            )
          }
        />
      ) : (
        <tr
          class={chosen ? "hs-host hs-sel" : "hs-host"}
          data-row={href}
          onClick={rowClick(href, props.onChoose)}
          {...rowAhead(href)}
        >
          <td>
            <div class="hs-first">
              {fold}
              {name}
              <span class="hs-more">
                <span class="hs-kind">
                  {view === undefined
                    ? kindLine(source.kind)
                    : `${kindLine(source.kind)}, ${plural(host.total, "service")}`}
                </span>
              </span>
            </div>
          </td>
          <td class="hs-cut" title={host.state.word}>
            {state}
          </td>
          <td class="hs-num hs-wide hs-c-rate">
            {view === undefined
              ? ""
              : count(host.state.kind === "serious" ? 0 : view.events_per_hour)}
          </td>
          <td class="hs-num hs-wide">{issues}</td>
          <td class="hs-strip hs-wide">
            {drawn !== null && (
              <Strip oneStop cells={drawn.cells} label={drawn.label} />
            )}
          </td>
        </tr>
      )}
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

const COLUMNS: [SortKey, string, string][] = [
  ["name", "Host and service", "hs-col-name"],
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
  if (props.narrow) {
    return (
      <table class="hs-matrix hs-phone">
        {/* Named for a screen reader; to the eye a phone's row says itself. */}
        <thead class="hs-srhead">
          <tr>
            <th scope="col">
              <span class="sr">Host and service</span>
            </th>
            <th scope="col" class="hs-strip">
              <span class="sr">{props.shows}</span>
            </th>
          </tr>
        </thead>
        <Body {...props} />
      </table>
    );
  }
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
      <Body {...props} />
    </table>
  );
}

function Body(
  props: Shared & {
    groups: { network: string | null; hosts: HostRow[] }[];
    named: boolean;
  },
) {
  return (
    <tbody>
      {props.groups.map((group) => (
        <Fragment key={group.network ?? ""}>
          {props.named && (
            <tr class="hs-network">
              <th colSpan={2} scope="rowgroup">
                {group.network ?? "No network"}
              </th>
              {/* Over the columns a phone has not, so that the row never
                  spans more columns than the table has. */}
              {!props.narrow && (
                <>
                  <td class="hs-wide hs-c-rate" />
                  <td colSpan={2} class="hs-wide" />
                </>
              )}
            </tr>
          )}
          {group.hosts.map((host) => (
            <HostRows {...props} key={host.source.id} host={host} />
          ))}
        </Fragment>
      ))}
    </tbody>
  );
}

// The orders a phone offers, where the headings that sort are out of sight:
// each column's own first way, and names both ways.
const ORDERS: [string, string, Sort][] = [
  ["look", "What needs you first", { key: "look", dir: 1 }],
  ["name", "Name, A to Z", { key: "name", dir: 1 }],
  ["name-down", "Name, Z to A", { key: "name", dir: -1 }],
  ["issues", "Most open issues", { key: "issues", dir: -1 }],
  ["rate", "Most lines an hour", { key: "rate", dir: -1 }],
];

// An order chosen in a wider window that the list lacks shows as the nearest
// it has, never as one it is not.
function orderOf(sort: Sort): string {
  const same = ORDERS.find(
    ([, , o]) => o.key === sort.key && o.dir === sort.dir,
  );
  const near = ORDERS.find(([, , o]) => o.key === sort.key);
  return (same ?? near ?? ORDERS[0])?.[0] ?? "look";
}

export function SortBy(props: { sort: Sort; onSort: (sort: Sort) => void }) {
  return (
    <Select
      aria-label="Sort the services"
      value={orderOf(props.sort)}
      onChange={(event) => {
        const chosen = ORDERS.find(([v]) => v === event.currentTarget.value);
        if (chosen !== undefined) props.onSort(chosen[2]);
      }}
    >
      {ORDERS.map(([value, words]) => (
        <option key={value} value={value}>
          {words}
        </option>
      ))}
    </Select>
  );
}
