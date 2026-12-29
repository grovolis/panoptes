import type { TargetedMouseEvent } from "preact";
import { useId, useState } from "preact/hooks";

import { rowAhead } from "../ahead";
import { Strip, type StripCell } from "../charts";
import { Select } from "../fields";
import { count, plural } from "../format";
import {
  ChevronDownIcon,
  ChevronRightIcon,
  HostsIcon,
  SortIcon,
} from "../icons";
import { Link } from "../router";
import { Emblem, RoundButton } from "../ui";
import { kindLine, OpenCount, Rate, StateChip } from "./frame";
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
  open: boolean;
};

export type Drawn = { cells: StripCell[]; label: string };

type Chosen = { host: number; stream: number | null } | null;

type Shared = {
  // A phone's window: a service's row is its name, what it says under that,
  // and its strip.
  narrow: boolean;
  chosen: Chosen;
  needs: ReadonlySet<number>;
  // What is drawn in a row's strip; null while it cannot be.
  draw: (source: Source, stream: StreamView | null) => Drawn | null;
  paneHref: (host: number, stream?: number) => string;
  issuesHref: (host: number, stream?: number) => string;
  sort: Sort;
  onSort: (key: SortKey) => void;
  // The period of the strips, as their column is headed.
  period: string;
  // `byKey` when the keyboard opened the row, which then goes into the pane.
  onChoose: (href: string, byKey?: boolean) => void;
  onFold: (host: number, open: boolean) => void;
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
  return (event: TargetedMouseEvent<HTMLElement>) => {
    const target = event.target;
    if (target instanceof Element && target.closest("a, button") !== null) {
      return;
    }
    onChoose(href);
  };
}

// Under its column's heading the figure alone; where there is none, the
// figure says what it counts.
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

// One service: on a phone its name with what it says under that in the same
// cell, so that a screen reader reads a row once and in order, and its strip.
// One whose container went this week is read no more, so it has no figure and
// no strip, but its issues stay until they resolve and its pane still opens.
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
  const drawn = stream.gone ? null : props.draw(host.source, stream);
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
  const name = (
    <RowLink href={href} current={chosen} onChoose={props.onChoose}>
      {stream.name}
    </RowLink>
  );
  const row = {
    class: `hs-svc${stream.gone ? " hs-gone" : ""}${chosen ? " hs-sel" : ""}`,
    "data-row": href,
    onClick: rowClick(href, props.onChoose),
    ...rowAhead(href),
  };
  if (props.narrow) {
    const quiet = saysNothing(shown, stream.state);
    return (
      <tr {...row}>
        <td>
          {name}
          {(!quiet || issues !== null) && (
            <div class="hs-line">
              {!quiet && <StateChip {...shown} />}
              {issues}
            </div>
          )}
        </td>
        <td class="hs-strip">
          {drawn !== null && (
            <Strip thin cells={still(drawn.cells)} label={drawn.label} />
          )}
        </td>
      </tr>
    );
  }
  return (
    <tr {...row}>
      <td>
        <div class="hs-first">
          {name}
          {what != null && what !== "" && (
            <span class="hs-more">
              <span class="hs-image">{what}</span>
            </span>
          )}
        </div>
      </td>
      <td class="hs-cut" title={shown.word}>
        <StateChip {...shown} />
      </td>
      <td class="hs-num hs-c-rate">
        {stream.gone || host.state.kind === "serious"
          ? ""
          : count(stream.events_per_hour)}
      </td>
      <td class="hs-num">{issues}</td>
      <td class="hs-strip">
        {drawn !== null && (
          <Strip thin oneStop cells={drawn.cells} label={drawn.label} />
        )}
      </td>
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
        {/* The column a narrowed list gives up keeps a cell of its own. */}
        {!props.narrow && (
          <>
            <td class="hs-c-rate" />
            <td colSpan={2} />
          </>
        )}
      </tr>
      {open &&
        host.went.map((service) => (
          <ServiceRow
            {...props}
            key={service.stream.id}
            host={host}
            service={service}
          />
        ))}
    </>
  );
}

const COLUMNS: [SortKey, string, string?][] = [
  ["name", "Service"],
  ["state", "State", "hs-col-state"],
  ["rate", "Lines an hour", "hs-col-rate hs-num"],
  ["issues", "Open", "hs-col-open hs-num"],
];

// The columns sort the services within every host at once. On a phone, whose
// rows say themselves, they are named for a screen reader alone.
function Heads(props: Shared) {
  const { sort } = props;
  if (props.narrow) {
    return (
      <thead class="hs-srhead">
        <tr>
          <th scope="col">
            <span class="sr">Service</span>
          </th>
          <th scope="col" class="hs-strip">
            <span class="sr">{props.period}</span>
          </th>
        </tr>
      </thead>
    );
  }
  return (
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
                {on && <SortIcon up={sort.dir === 1} />}
              </button>
            </th>
          );
        })}
        <th scope="col" class="hs-strip">
          {props.period}
        </th>
      </tr>
    </thead>
  );
}

function Services(props: Shared & { host: HostRow }) {
  const { host } = props;
  const { name } = host.source;
  if (host.services.length === 0 && host.went.length === 0) {
    return (
      <p class="hs-none">
        {host.total === 0
          ? `Nothing is logging on ${name} yet.`
          : `Nothing changed or went silent on ${name}.`}
      </p>
    );
  }
  return (
    <table
      class={props.narrow ? "hs-table hs-phone" : "hs-table"}
      aria-label={`Services of ${name}`}
    >
      <Heads {...props} />
      <tbody>
        {host.services.map((service) => (
          <ServiceRow
            {...props}
            key={service.stream.id}
            host={host}
            service={service}
          />
        ))}
        {host.went.length > 0 && <Went {...props} host={host} />}
      </tbody>
    </table>
  );
}

// A host's panel: its own line, which opens its pane, and under it, once
// unfolded, its services.
function HostPanel(props: Shared & { host: HostRow; named: boolean }) {
  const { host } = props;
  const { source, view } = host;
  const href = props.paneHref(source.id);
  const chosen =
    props.chosen?.host === source.id && props.chosen.stream === null;
  const drawn = props.draw(source, null);
  const n = view?.open_issues ?? 0;
  // Under its network's heading a host is one level down.
  const Name = props.named ? "h3" : "h2";
  return (
    <section class="panel">
      <div
        class={chosen ? "hs-host hs-sel" : "hs-host"}
        data-row={href}
        onClick={rowClick(href, props.onChoose)}
        {...rowAhead(href)}
      >
        <Emblem small>
          <HostsIcon />
        </Emblem>
        <div class="hs-id">
          <Name>
            <RowLink href={href} current={chosen} onChoose={props.onChoose}>
              {source.name}
            </RowLink>
          </Name>
          <p>
            {view === undefined
              ? kindLine(source.kind)
              : plural(host.total, "service")}
          </p>
        </div>
        <div class="hs-chips">
          <StateChip {...host.state} />
          {view !== undefined && (
            <Rate
              n={host.state.kind === "serious" ? 0 : view.events_per_hour}
            />
          )}
          {n > 0 && (
            <Link
              class="hs-count"
              href={props.issuesHref(source.id)}
              aria-label={`${plural(n, "open issue")} on ${source.name}`}
            >
              <OpenCount n={n} />
            </Link>
          )}
        </div>
        <div class="hs-strip">
          {drawn !== null && (
            <Strip
              thin
              oneStop={!props.narrow}
              cells={props.narrow ? still(drawn.cells) : drawn.cells}
              label={drawn.label}
            />
          )}
        </div>
        {view !== undefined && (
          <RoundButton
            label={`${host.open ? "Fold" : "Open"} ${source.name}`}
            expanded={host.open}
            onClick={() => {
              props.onFold(source.id, !host.open);
            }}
          >
            {host.open ? <ChevronDownIcon /> : <ChevronRightIcon />}
          </RoundButton>
        )}
      </div>
      {host.open && view !== undefined && <Services {...props} host={host} />}
    </section>
  );
}

type Group = { network: string | null; hosts: HostRow[] };

function Network(props: Shared & { group: Group; named: boolean }) {
  const { group } = props;
  const id = useId();
  const hosts = group.hosts.map((host) => (
    <HostPanel {...props} key={host.source.id} host={host} />
  ));
  if (!props.named) return <div class="hs-group">{hosts}</div>;
  return (
    <section class="hs-group" aria-labelledby={id}>
      <h2 class="label hs-network" id={id}>
        {group.network ?? "No network"}
      </h2>
      {hosts}
    </section>
  );
}

// Everything watched: a panel for each host under its network, with a strip
// of the period chosen.
export function Matrix(
  props: Shared & {
    groups: Group[];
    // Whether any host has a network, and so the groups their names.
    named: boolean;
  },
) {
  return (
    <div class="hs-matrix">
      {props.groups.map((group) => (
        <Network {...props} key={group.network ?? ""} group={group} />
      ))}
    </div>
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
