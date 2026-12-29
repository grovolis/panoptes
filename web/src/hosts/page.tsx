import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "preact/hooks";

import { count, midnight, plural } from "../format";
import { modalOpen, typing, useKeysSetting } from "../issues/keys";
import { byNetwork } from "../networks";
import { useBeside } from "../beside";
import { HostsIcon, PlusIcon } from "../icons";
import { useMedia } from "../media";
import { Pane } from "../pane";
import { Link, navigate, useQuery } from "../router";
import { Button, Chip, ErrorAlert, Held, Seg, useTitle } from "../ui";
import {
  AddHostForm,
  AGENT_NOT_TOLD,
  AgentHost,
  HOST_KIND,
  useHosts,
} from "./agents";
import {
  hoursBack,
  indexTrouble,
  type Measure,
  type Period,
  PERIODS,
  periodWords,
  spansOf,
  troubleCells,
  troubleWords,
  type Update,
  volumeCells,
  volumeOf,
  volumeWords,
} from "./cells";
import { knownNetworks } from "./frame";
import type { HostContext } from "./host-pane";
import { type Drawn, type HostRow, Matrix, SortBy } from "./matrix";
import {
  type Counts,
  firstRead,
  hostCounts,
  hostState,
  lastOutage,
  serviceShown,
  serviceState,
  type Sort,
  type SortKey,
  sortServices,
  updateWords,
  weekParts,
  wentThisWeek,
} from "./model";
import { type Read, useLive, useRead, useVolumes } from "./reads";
import { ServicePane } from "./service-pane";
import {
  DEFAULT_HOME_NAME,
  HomeAssistantForm,
  HomeHost,
  SOURCES,
  type Source,
  sameName,
  useSourceList,
} from "./sources";
import {
  type Change,
  type HostReach,
  type Lane,
  type ReachBody,
  type SourceView,
  startsOpen,
  type StreamView,
  type TroubleBody,
} from "./views";
import { watchedName, watchLead, watchList } from "./watch";

const H = 3_600_000;
// The window below which the matrix is a phone's list, as in the stylesheet.
const PHONE = "(max-width: 820px)";
// The hub's furthest reach for the trouble read, and for a host's hours.
const MOST_TROUBLE_HOURS = 721;
const MOST_VOLUME_HOURS = 169;
// The strips' column, as it is headed.
const HEADED: Record<Period, string> = {
  "24h": "Last 24 hours",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
};
// How many services the 30 days' lead lists under its sentence.
const WATCHED = 5;

function periodOf(said: string | null): Period {
  return said === "7d" || said === "30d" ? said : "24h";
}

// The page's first reads at a time and over a period, named once for the
// page and for reading it ahead.
function readsAt(now: number, period: Period) {
  const from = spansOf(period, now)[0]?.start ?? now;
  const monthFrom = spansOf("30d", now)[0]?.start ?? now;
  const weekFrom = spansOf("7d", now)[0]?.start ?? now;
  return {
    dashboard: `/api/dashboard?day_start_ms=${String(midnight(now))}`,
    reach: `/api/sources/reach?from_ms=${String(monthFrom)}`,
    // No further back than the period shown, since a month of every issue's
    // hours is a large answer; the panes' last 24 hours are in any of them.
    trouble: `/api/issues/trouble?hours=${String(hoursBack(from, now, MOST_TROUBLE_HOURS))}`,
    // An hour of lanes is enough: only what each host asks of the owner now
    // is read from them.
    lanes: "/api/sources/lanes?hours=1",
    changes: `/api/changes?since_ms=${String(weekFrom)}`,
  };
}

// What the page at this address reads first.
export function hostsFirstReads(query: URLSearchParams): string[] {
  const reads = readsAt(Date.now(), periodOf(query.get("period")));
  return [SOURCES, ...Object.values(reads)];
}

function isWaiting(source: Source): boolean {
  return (
    source.kind === HOST_KIND &&
    (source.host === undefined ||
      source.host === null ||
      source.host.state === "waiting")
  );
}

// The heading says whether every host is being read, and names those that
// are not.
function title(sources: Source[]): string {
  if (sources.length === 0) return "No hosts yet.";
  const down = sources.filter((s) => s.enabled && s.state === "unreachable");
  if (down.length === 1) return `${down[0]?.name ?? ""} is out of reach.`;
  if (down.length > 1) return `${count(down.length)} hosts are out of reach.`;
  const unread = sources.filter(
    (s) => !s.enabled || isWaiting(s) || s.state === "not_read",
  );
  if (unread.length === 1) return `${unread[0]?.name ?? ""} is not being read.`;
  if (unread.length > 1)
    return `${count(unread.length)} hosts are not being read.`;
  return "Every host is being read.";
}

// The week's outages that are over, named when one host had them.
function reachClause(
  sources: Source[],
  reach: ReachBody | null,
  now: number,
): string | null {
  const over = sources.flatMap((s) => {
    const last = lastOutage(
      reach?.hosts.find((h) => h.source_id === s.id),
      now,
    );
    return last === null ? [] : [{ name: s.name, last }];
  });
  const [one] = over;
  if (one === undefined) return null;
  if (over.length > 1)
    return `${count(over.length)} hosts were out of reach this week`;
  return `${one.name} was out of reach for ${one.last.lasted} ${one.last.day}`;
}

// What is watched, counting the services that are there, and how the week
// has drifted: what is new, silent or gone, and an outage that is over.
function Summary(props: {
  sources: Source[];
  views: Map<number, SourceView> | null;
  reach: ReachBody | null;
  networks: number;
  now: number;
}) {
  const { sources, views } = props;
  const hosts = plural(sources.length, "host");
  const nets =
    props.networks > 0 ? ` on ${plural(props.networks, "network")}` : "";
  if (views === null) {
    const waiting = sources.filter(isWaiting).length;
    return (
      <p class="hs-lede">
        {`${hosts}${nets}.`}
        {waiting === 1 && " One is waiting for pairing."}
        {waiting > 1 && ` ${count(waiting)} are waiting for pairing.`}
      </p>
    );
  }
  const there = sources
    .flatMap((s) => views.get(s.id)?.streams ?? [])
    .filter((stream) => !stream.gone);
  const counts = sources.reduce<Counts>(
    (sum, s) => {
      const found = hostCounts(views.get(s.id)?.streams ?? [], props.now);
      return {
        new: sum.new + found.new,
        silent: sum.silent + found.silent,
        gone: sum.gone + found.gone,
      };
    },
    { new: 0, silent: 0, gone: 0 },
  );
  const clause = reachClause(sources, props.reach, props.now);
  // The outage closes the sentence, after a semicolon in place of its stop.
  const close = (text: string) =>
    clause === null ? text : text.replace(/\.$/, `; ${clause}.`);
  const parts = weekParts(counts).map(
    ([bold, after], i, all): [string, string] => [
      bold,
      i === all.length - 1 ? close(after) : after,
    ],
  );
  return (
    <p class="hs-lede">
      {`${hosts} and ${plural(there.length, "service")}${nets}. `}
      {parts.length === 0
        ? close("None is new, silent or gone this week.")
        : parts.map(([bold, after]) => (
            <span key={bold}>
              <b>{bold}</b>
              {after}
            </span>
          ))}
    </p>
  );
}

// Where it hurts: over the 30 days, the service to watch and how the others
// with trouble have gone.
function Watch(props: {
  trouble: Read<TroubleBody>;
  now: number;
  paneHref: (host: number, stream?: number) => string;
}) {
  const { trouble, now } = props;
  const body = trouble.body;
  const days = spansOf("30d", now);
  // What was read for a shorter period is still shown while the 30 days are
  // on their way, and says nothing of them.
  if (body === null || body.first_hour_ms >= (days[1]?.start ?? 0)) {
    return (
      <p class="hs-note" role="status">
        {trouble.failed
          ? "The last 30 days could not be read."
          : "Reading the last 30 days."}
      </p>
    );
  }
  const rows = watchList(body, days, now);
  const [top] = rows;
  // A host as a whole is no service, so its row leaves the count of the rest.
  const untroubled = Math.max(
    0,
    body.services - rows.filter((r) => r.stream !== null).length,
  );
  const lead = top === undefined ? null : watchLead(top);
  const rest = rows.length - WATCHED;
  return (
    <section class="panel hs-watch" aria-label="Where it hurts">
      <p class="hs-lead">
        {lead === null ? (
          "Nothing had trouble of its own in the last 30 days."
        ) : (
          <>
            <b>{lead[0]}</b>
            {lead[1]}
          </>
        )}
      </p>
      {rows.length > 0 && (
        <ul>
          {rows.slice(0, WATCHED).map((row) => (
            <li key={row.key}>
              <Link href={props.paneHref(row.source.id, row.stream?.id)}>
                {watchedName(row)}
              </Link>
              {row.needs ? (
                <Chip tone="amber">{row.trend}</Chip>
              ) : (
                <span>{row.trend}</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {(rest > 0 || untroubled > 0 || body.more > 0) && (
        <p class="hs-note">
          {[
            rest > 0 ? `${count(rest)} more had trouble.` : "",
            untroubled > 0
              ? `${untroubled === 1 ? "1 other service" : `${count(untroubled)} other services`} had no trouble in the last 30 days.`
              : "",
            body.more > 0
              ? `The ${count(body.more)} issues seen longest ago are not drawn.`
              : "",
          ]
            .filter((said) => said !== "")
            .join(" ")}
        </p>
      )}
    </section>
  );
}

type Adding = "host" | "home";

function AddPane(props: {
  defaultTaken: boolean;
  networks: string[];
  hosts: ReturnType<typeof useHosts>;
  add: Parameters<typeof HomeAssistantForm>[0]["add"];
  onAdded: (source: Source) => void;
  onLeftWaiting: (name: string) => void;
  onClose: () => void;
}) {
  const [kind, setKind] = useState<Adding>("host");
  const body = useRef<HTMLDivElement>(null);
  // The host already saved as waiting for pairing, once the form is past its
  // first step.
  const waiting = useRef<string | null>(null);
  // Beside the list the pane does not take the focus by itself, and the
  // button that opened it is a whole matrix away from its first field.
  useEffect(() => {
    body.current?.querySelector("input")?.focus();
  }, []);
  return (
    <Pane
      label="Add a host"
      title="Add a host"
      emblem={<HostsIcon />}
      onClose={() => {
        // Closed part of the way through, the host stays, and the owner is
        // told where to go on.
        if (waiting.current === null) props.onClose();
        else props.onLeftWaiting(waiting.current);
      }}
      lead={
        <div>
          <Seg
            label="What to add"
            value={kind}
            options={[
              ["host", "A Docker host"],
              ["home", "Home Assistant"],
            ]}
            onChange={setKind}
          />
        </div>
      }
    >
      <div class="inset hs-part" ref={body}>
        {kind === "host" ? (
          <AddHostForm
            hosts={props.hosts}
            network
            networks={props.networks}
            onAdded={props.onAdded}
            onLeftWaiting={props.onLeftWaiting}
            onWaiting={(name) => {
              waiting.current = name;
            }}
          />
        ) : (
          <HomeAssistantForm
            add={props.add}
            nameNeeded={props.defaultTaken}
            network
            networks={props.networks}
            onAdded={props.onAdded}
          />
        )}
      </div>
    </Pane>
  );
}

// One of a set of choices, with how many it leaves in the quieter ink.
function Choice(props: { words: string; n: number }) {
  return (
    <>
      {`${props.words} `}
      <span class="hs-n">{count(props.n)}</span>
    </>
  );
}

// The name of the row that opens this address, which a closing pane hands
// the keyboard back to.
function rowLink(href: string): HTMLElement | null {
  const row = [
    ...document.querySelectorAll<HTMLElement>(".hs-matrix [data-row]"),
  ].find((of) => of.dataset.row === href);
  return row?.querySelector<HTMLElement>(".hs-name") ?? null;
}

export function HostsPage(props: { id?: string; stream?: string }) {
  useTitle("Hosts");
  const query = useQuery();
  const search = query.toString() === "" ? "" : `?${query.toString()}`;
  const period = periodOf(query.get("period"));
  // The hub keeps a host's lines by the hour for a week, so a longer period
  // has only trouble to show.
  const volumeKept = period !== "30d";
  const measure: Measure =
    volumeKept && query.get("measure") === "volume" ? "volume" : "trouble";

  const live = useLive();
  // Bumped when a host joins or leaves, to read the figures again.
  const [round, setRound] = useState(0);
  const refresh = `${String(live)}:${String(round)}`;
  const found = useSourceList(live);
  const hosts = useHosts(found);
  const { sources } = found;

  const now = Date.now();
  const hour = now - (now % H);
  const spans = useMemo(() => spansOf(period, now), [period, hour]);
  const day = useMemo(() => spansOf("24h", now), [hour]);
  const weekFrom = spansOf("7d", now)[0]?.start ?? now;
  const paths = readsAt(now, period);

  const dashboard = useRead<{ sources: SourceView[] }>(
    paths.dashboard,
    refresh,
  );
  const views = useMemo(
    () =>
      dashboard.body === null
        ? null
        : new Map(dashboard.body.sources.map((s) => [s.id, s])),
    [dashboard.body],
  );
  const reach = useRead<ReachBody>(paths.reach, refresh);
  const reachOf = useMemo(
    () => new Map((reach.body?.hosts ?? []).map((h) => [h.source_id, h])),
    [reach.body],
  );
  const trouble = useRead<TroubleBody>(paths.trouble, refresh);
  const lanes = useRead<{ lanes: Lane[] }>(paths.lanes, refresh);
  const laneOf = useMemo(
    () => new Map((lanes.body?.lanes ?? []).map((l) => [l.source_id, l])),
    [lanes.body],
  );
  const changes = useRead<{ changes: Change[] }>(paths.changes, refresh);
  const volumes = useVolumes(
    (sources ?? []).filter((s) => !isWaiting(s)).map((s) => s.id),
    measure !== "volume"
      ? null
      : period === "24h"
        ? 24
        : hoursBack(weekFrom, now, MOST_VOLUME_HOURS),
    refresh,
  );

  const index = useMemo(
    () =>
      trouble.body === null ? null : indexTrouble(trouble.body, spans, now),
    [trouble.body, spans],
  );
  // The panes draw the last 24 hours whatever the matrix shows.
  const dayIndex = useMemo(
    () =>
      period === "24h"
        ? index
        : trouble.body === null
          ? null
          : indexTrouble(trouble.body, day, now),
    [trouble.body, day, index, period],
  );

  // What the trouble read says of now: which services and hosts have an
  // issue that needs the owner.
  const asked = useMemo(() => {
    const streams = new Set<number>();
    const sources = new Set<number>();
    for (const issue of trouble.body?.issues ?? []) {
      if (issue.bucket !== "needs") continue;
      sources.add(issue.source.id);
      if (issue.stream !== null) streams.add(issue.stream.id);
    }
    return { streams, sources };
  }, [trouble.body]);

  // The week's updates, for the mark over a cell, by service and by host.
  const updates = useMemo(() => {
    const byStream = new Map<number, Update[]>();
    const byHost = new Map<number, Update[]>();
    const today = new Set<number>();
    for (const change of changes.body?.changes ?? []) {
      if (change.kind !== "service_updated" || change.stream === null) continue;
      const update = { at_ms: change.at_ms, words: updateWords(change) };
      byStream.set(change.stream.id, [
        ...(byStream.get(change.stream.id) ?? []),
        update,
      ]);
      byHost.set(change.source.id, [
        ...(byHost.get(change.source.id) ?? []),
        update,
      ]);
      if (change.at_ms >= midnight(now)) today.add(change.stream.id);
    }
    return { byStream, byHost, today };
  }, [changes.body, midnight(now)]);

  const [adding, setAdding] = useState(false);
  const [only, setOnly] = useState<"all" | "look">("all");
  const [sort, setSort] = useState<Sort>({ key: "look", dir: 1 });
  const phone = useMedia(PHONE);
  // Whether each host is open, once the owner or the page has settled it; the
  // others are as they start. Kept for the visit and no longer.
  const [folds, setFolds] = useState<ReadonlyMap<number, boolean>>(new Map());
  const [notice, setNotice] = useState<string | null>(null);
  // A notice the owner must act on reads as attention, not as done.
  const [warns, setWarns] = useState(false);
  const [, setTold] = useState(0);
  const [keysOn] = useKeysSetting();
  const status = useRef<HTMLParagraphElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);

  const networks = knownNetworks(sources ?? []);
  const states = new Map(
    (sources ?? []).map((s) => [
      s.id,
      hostState(s, {
        waiting: isWaiting(s),
        needs:
          asked.sources.has(s.id) ||
          (laneOf.get(s.id)?.need ?? null) !== null ||
          views?.get(s.id)?.state === "attention",
        canWait: laneOf.get(s.id)?.can_wait ?? 0,
      }),
    ]),
  );
  const stateOf = (id: number) =>
    states.get(id) ?? { kind: "quiet" as const, word: "" };
  const groups = byNetwork(sources ?? [], (s) => {
    const kind = stateOf(s.id).kind;
    return kind === "serious" || kind === "needs";
  });
  const named = groups.some((g) => g.network !== null);
  const chosenHost =
    props.id === undefined
      ? undefined
      : sources?.find((s) => String(s.id) === props.id);
  const starts = (id: number) =>
    startsOpen(
      { id, needs: stateOf(id).kind === "needs" },
      chosenHost?.id ?? null,
    );
  let services = 0;
  let looked = 0;
  const rows = groups.map((group) => ({
    network: group.network,
    hosts: group.hosts.map((source): HostRow => {
      const view = views?.get(source.id);
      const streams = view?.streams ?? [];
      const first = firstRead(streams);
      const stated = (stream: StreamView) =>
        serviceState(stream, first, updates.today.has(stream.id), now);
      // A gone service is no row: its container is not there to watch.
      const all = streams
        .filter((stream) => !stream.gone)
        .map((stream) => ({
          stream,
          state: stated(stream),
          needs:
            asked.streams.has(stream.id) ||
            stream.state === "attention" ||
            stream.state === "unread",
        }));
      const changed = all.filter((s) => s.state.look !== "log");
      const went = streams
        .filter((stream) => wentThisWeek(stream, now))
        .sort((a, b) => (b.last_listed_ms ?? 0) - (a.last_listed_ms ?? 0))
        .map((stream) => ({ stream, state: stated(stream) }));
      services += all.length;
      looked += changed.length;
      return {
        source,
        view,
        state: stateOf(source.id),
        services: sortServices(only === "look" ? changed : all, sort),
        total: all.length,
        went,
        // Narrowed to what changed, a host that has any shows it: folded, it
        // would hide what was asked for.
        open:
          folds.get(source.id) ??
          (starts(source.id) ||
            (only === "look" && changed.length + went.length > 0)),
      };
    }),
  }));
  // The hub refuses a second host of one name, so the default name may be taken.
  const defaultTaken =
    sources?.some((s) => sameName(s.name, DEFAULT_HOME_NAME)) ?? false;

  const chosenStream: StreamView | undefined =
    chosenHost === undefined || props.stream === undefined
      ? undefined
      : views
          ?.get(chosenHost.id)
          ?.streams.find((s) => String(s.id) === props.stream);

  // A host that opened by itself stays open when what opened it has passed, so
  // that no row goes from under the reader.
  const opened = [...states.keys()].filter(starts).join(" ");
  useEffect(() => {
    if (opened === "") return;
    setFolds((was) => {
      const found = opened
        .split(" ")
        .map(Number)
        .filter((id) => !was.has(id));
      return found.length === 0
        ? was
        : new Map([...was, ...found.map((id) => [id, true] as const)]);
    });
  }, [opened]);

  // A service opened from elsewhere is shown in its host, even one the owner
  // had folded, who can fold it again.
  const inHost = chosenStream === undefined ? undefined : chosenHost?.id;
  useEffect(() => {
    if (inHost !== undefined) fold(inHost, true);
  }, [inHost, chosenStream?.id]);

  function paneHref(host: number, stream?: number): string {
    const service = stream === undefined ? "" : `/services/${String(stream)}`;
    return `/hosts/${String(host)}${service}${search}`;
  }

  function issuesHref(host: number, stream?: number): string {
    return stream === undefined
      ? `/issues?source=${String(host)}`
      : `/issues?stream=${String(stream)}`;
  }

  // Another row in the pane takes the place of the one before it in the
  // history, and the list keeps the reader's place.
  function go(href: string, replace = chosenHost !== undefined) {
    const y = window.scrollY;
    navigate(href, { replace });
    window.scrollTo(0, y);
  }

  // A row opened with the keyboard takes the keyboard into its pane, where
  // Escape hands it back; one opened with the pointer, or passed with J and
  // K, leaves it in the list.
  const intoPane = useRef(false);
  useEffect(() => {
    if (!intoPane.current) return;
    const shown = document.querySelector<HTMLElement>("aside.pane");
    if (shown === null) return;
    intoPane.current = false;
    shown.focus();
  });

  // On a phone what is behind the pane cannot take the focus until the pane is
  // gone, which is with the next draw.
  const backTo = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const to = backTo.current;
    if (to === null) return;
    backTo.current = null;
    // The list keeps its place, and what was told is brought into view.
    to.focus({ preventScroll: to !== status.current });
  });

  function choose(href: string, byKey = false) {
    setAdding(false);
    intoPane.current = byKey;
    go(href);
  }

  // Closing the form to add a host shows what was there before it. Either
  // way the keyboard goes back to where the pane was opened from: the button
  // that offered to add a host, or the row that was chosen.
  function close() {
    if (adding) {
      setAdding(false);
      backTo.current = addButton.current;
      return;
    }
    const from =
      chosenHost === undefined
        ? null
        : (rowLink(paneHref(chosenHost.id, chosenStream?.id)) ??
          // Its service is folded away.
          rowLink(paneHref(chosenHost.id)));
    if (props.id !== undefined) go(`/hosts${search}`, false);
    backTo.current = from;
  }

  function setInQuery(name: string, value: string, plain: string) {
    const next = new URLSearchParams(window.location.search);
    if (value === plain) next.delete(name);
    else next.set(name, value);
    const said = next.toString();
    navigate(window.location.pathname + (said === "" ? "" : `?${said}`), {
      replace: true,
    });
  }

  // Told as a pane closes, the line takes the focus with the draw that takes
  // the pane away. The same words again change nothing, so a draw is asked for:
  // the focus would otherwise wait for one that comes long after.
  function tell(text: string, warning = false) {
    setNotice(text);
    setWarns(warning);
    setTold((n) => n + 1);
    backTo.current = status.current;
  }

  function added(source: Source) {
    setAdding(false);
    setRound((n) => n + 1);
    tell(`${source.name} is added.`);
    go(paneHref(source.id));
  }

  async function remove(id: number): Promise<void> {
    const gone = sources?.find((s) => s.id === id);
    await found.remove(id);
    setRound((n) => n + 1);
    go(`/hosts${search}`, true);
    tell(`${gone?.name ?? "The host"} is removed.`);
  }

  function sortBy(key: SortKey) {
    setSort((was) =>
      was.key === key
        ? { key, dir: was.dir === 1 ? -1 : 1 }
        : { key, dir: key === "rate" || key === "issues" ? -1 : 1 },
    );
  }

  function fold(id: number, open: boolean) {
    setFolds((was) =>
      was.get(id) === open ? was : new Map([...was, [id, open]]),
    );
  }

  function draw(source: Source, stream: StreamView | null): Drawn | null {
    const name = stream?.name ?? source.name;
    if (measure === "volume") {
      if (isWaiting(source)) return null;
      const lines = volumeOf(
        volumes.hosts.get(source.id),
        stream === null ? null : [stream.id],
        spans,
      );
      if (lines === null && !volumes.settled) return null;
      return {
        cells: volumeCells(lines, period, spans, now),
        label: `${name}: ${volumeWords(lines, period)}.`,
      };
    }
    const cells = troubleCells({
      period,
      spans,
      now,
      sums:
        stream === null
          ? index?.sources.get(source.id)
          : index?.streams.get(stream.id),
      reach: reachOf.get(source.id),
      updates:
        (stream === null
          ? updates.byHost.get(source.id)
          : updates.byStream.get(stream.id)) ?? [],
      href:
        stream === null
          ? issuesHref(source.id)
          : issuesHref(source.id, stream.id),
    });
    return { cells, label: `${name}: ${troubleWords(cells, period)}.` };
  }

  // J and K move the chosen row down and up the matrix, through the hosts
  // and the services shown, as they move through the issues.
  useEffect(() => {
    if (!keysOn) return undefined;
    function onKey(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (typing(event.target) || modalOpen(event.target)) return;
      const key = event.key.toLowerCase();
      if (key !== "j" && key !== "k") return;
      const all = [
        ...document.querySelectorAll<HTMLElement>(".hs-matrix [data-row]"),
      ];
      if (all.length === 0) return;
      const at = all.findIndex((row) => row.classList.contains("hs-sel"));
      const next =
        at < 0
          ? all[0]
          : all[
              Math.max(0, Math.min(all.length - 1, at + (key === "j" ? 1 : -1)))
            ];
      const href = next?.dataset.row;
      if (next === undefined || href === undefined) return;
      event.preventDefault();
      choose(href);
      const link = next.querySelector<HTMLElement>(".hs-name");
      link?.focus({ preventScroll: true });
      // jsdom has no layout, and so nothing to scroll.
      if (typeof next.scrollIntoView === "function") {
        next.scrollIntoView({ block: "nearest" });
      }
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  });

  const paneReach: Read<HostReach | undefined> = {
    body:
      reach.body === null || chosenHost === undefined
        ? null
        : reachOf.get(chosenHost.id),
    failed: reach.failed,
  };

  function hostContext(source: Source): HostContext {
    return {
      view: views?.get(source.id),
      state: stateOf(source.id),
      reach: paneReach,
      trouble: {
        body: dayIndex === null ? null : dayIndex.sources.get(source.id),
        failed: trouble.failed,
      },
      updates: updates.byHost.get(source.id) ?? [],
      networks,
      now,
      refresh,
      issuesHref: issuesHref(source.id),
      onClose: close,
    };
  }

  function pane() {
    if (adding) {
      return (
        <AddPane
          defaultTaken={defaultTaken}
          networks={networks}
          hosts={hosts}
          add={found.add}
          onAdded={added}
          onLeftWaiting={(name) => {
            setAdding(false);
            tell(
              `${name} waits for pairing. Continue pairing from its pane when its agent runs.`,
            );
          }}
          onClose={close}
        />
      );
    }
    if (chosenHost === undefined) return null;
    if (props.stream !== undefined) {
      if (chosenStream === undefined) return null;
      const first = firstRead(views?.get(chosenHost.id)?.streams ?? []);
      return (
        <ServicePane
          key={chosenStream.id}
          stream={chosenStream}
          context={{
            host: { id: chosenHost.id, name: chosenHost.name },
            hostHref: paneHref(chosenHost.id),
            state: serviceShown(
              serviceState(
                chosenStream,
                first,
                updates.today.has(chosenStream.id),
                now,
              ),
              stateOf(chosenHost.id),
              asked.streams.has(chosenStream.id),
              chosenStream.state,
            ),
            reach: paneReach,
            trouble: {
              body:
                dayIndex === null
                  ? null
                  : dayIndex.streams.get(chosenStream.id),
              failed: trouble.failed,
            },
            updates: updates.byStream.get(chosenStream.id) ?? [],
            rate:
              chosenStream.gone || stateOf(chosenHost.id).kind === "serious"
                ? null
                : chosenStream.events_per_hour,
            now,
            refresh,
            issuesHref: issuesHref(chosenHost.id, chosenStream.id),
            onClose: close,
            onPinned: () => {
              setRound((n) => n + 1);
            },
          }}
        />
      );
    }
    if (chosenHost.kind === HOST_KIND) {
      return (
        <AgentHost
          key={chosenHost.id}
          source={chosenHost}
          context={hostContext(chosenHost)}
          hosts={hosts}
          onChange={found.change}
          onNetwork={(name) => {
            tell(`The network of ${name} is saved.`);
          }}
          onRemove={remove}
          onRevoked={(name, heard) => {
            setRound((n) => n + 1);
            go(`/hosts${search}`, true);
            tell(
              heard
                ? `${name} is revoked.`
                : `${name} is revoked. ${AGENT_NOT_TOLD}`,
              !heard,
            );
          }}
        />
      );
    }
    return (
      <HomeHost
        key={chosenHost.id}
        source={chosenHost}
        context={hostContext(chosenHost)}
        onChange={found.change}
        onNetwork={(name) => {
          tell(`The network of ${name} is saved.`);
        }}
        onReplaceToken={found.replaceToken}
        onRemove={remove}
        onTest={found.test}
      />
    );
  }

  const shown = pane();
  // The row of the pane, and once it closes the row it was of.
  const shownRow = useRef<string | null>(null);
  if (!adding && chosenHost !== undefined) {
    shownRow.current = paneHref(chosenHost.id, chosenStream?.id);
  }
  const told = useBeside(
    shown !== null,
    "The chosen host or service",
    () =>
      [...document.querySelectorAll<HTMLElement>(".hs-matrix [data-row]")].find(
        (of) => of.dataset.row === shownRow.current,
      ) ?? null,
  );

  return (
    <div class={shown === null ? "page split hs alone" : "page split hs"}>
      <div class="hs-top">
        <header class="hs-head">
          <div>
            <h1>{sources === null ? "Hosts" : title(sources)}</h1>
            {sources !== null && (
              <Summary
                sources={sources}
                views={views}
                reach={reach.body}
                networks={networks.length}
                now={now}
              />
            )}
          </div>
          {sources !== null && (
            <div class="hs-tools">
              <Seg
                label="Period"
                value={period}
                options={PERIODS}
                onChange={(value) => {
                  setInQuery("period", value, "24h");
                }}
              />
              <Seg
                label="What the strips show"
                value={measure}
                options={[
                  ["trouble", "Trouble"],
                  ["volume", "Volume"],
                ]}
                off={volumeKept ? [] : ["volume"]}
                onChange={(value) => {
                  setInQuery("measure", value, "trouble");
                }}
              />
              <button
                ref={addButton}
                type="button"
                class="btn primary"
                aria-expanded={adding ? "true" : "false"}
                onClick={() => {
                  setAdding(!adding);
                }}
              >
                <PlusIcon />
                Add a host
              </button>
            </div>
          )}
        </header>
        <p
          ref={status}
          tabIndex={-1}
          role="status"
          aria-live="polite"
          class={warns ? "hs-said warn" : "hs-said"}
        >
          {notice}
        </p>
        {(services > 0 || !volumeKept) && (
          <div class="hs-bar">
            {services > 0 && (
              <Seg
                label="Which services"
                value={only}
                options={[
                  ["all", <Choice words="All" n={services} />],
                  ["look", <Choice words="Changed or silent" n={looked} />],
                ]}
                onChange={setOnly}
              />
            )}
            {services > 0 && phone && <SortBy sort={sort} onSort={setSort} />}
            {!volumeKept && (
              <p class="hs-note">
                Lines are kept by the hour for 7 days, so 30 days show trouble
                only.
              </p>
            )}
          </div>
        )}
      </div>
      <div class="list">
        <p class="sr" aria-live="polite">
          {told}
        </p>
        {sources === null ? (
          <div class="hs-state">
            {found.error === null ? (
              <Held
                words="Loading the hosts."
                count={6}
                shape="row"
                class="hs-held"
              />
            ) : (
              <>
                <ErrorAlert message={found.error} />
                <Button onClick={found.retry}>Try again</Button>
              </>
            )}
          </div>
        ) : sources.length === 0 ? (
          <div class="panel hs-empty">
            <b>Nothing is watched yet</b>
            <p>No hosts yet. Add one to start watching its logs.</p>
            <Button
              onClick={() => {
                setAdding(true);
              }}
            >
              Add a host
            </Button>
          </div>
        ) : (
          <>
            {period === "30d" && (
              <Watch trouble={trouble} now={now} paneHref={paneHref} />
            )}
            {dashboard.failed && (
              <div class="hs-state">
                <p class="hs-note" role="status">
                  The services and their figures could not be read.
                </p>
                <Button
                  onClick={() => {
                    setRound((n) => n + 1);
                  }}
                >
                  Try again
                </Button>
              </div>
            )}
            {measure === "trouble" && trouble.failed && (
              <p class="hs-note" role="status">
                {`The trouble of ${periodWords(period)} could not be read.`}
              </p>
            )}
            {measure === "volume" && volumes.failed && (
              <p class="hs-note" role="status">
                {`The lines read in ${periodWords(period)} could not be read.`}
              </p>
            )}
            <Matrix
              narrow={phone}
              groups={rows}
              named={named}
              period={HEADED[period]}
              sort={sort}
              onSort={sortBy}
              chosen={
                adding || chosenHost === undefined
                  ? null
                  : {
                      host: chosenHost.id,
                      stream: chosenStream?.id ?? null,
                    }
              }
              needs={asked.streams}
              draw={draw}
              paneHref={paneHref}
              issuesHref={issuesHref}
              onChoose={choose}
              onFold={fold}
            />
            <p class="hs-note hs-key">
              A row opens its host or service beside the list, and a cell the
              issues of its row.
              {measure === "trouble" &&
                " Darker is further above the usual rate. Amber is when something needed you, red stripes when the host was out of reach, hatching a maintenance window, and a mark above a cell an update."}
            </p>
          </>
        )}
      </div>
      {shown}
    </div>
  );
}
