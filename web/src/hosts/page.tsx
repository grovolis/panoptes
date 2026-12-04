import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView } from "../dashboard/dashboard";
import { type Lane, useLanes } from "../dashboard/hosts";
import { hostWords } from "../dashboard/timeline-model";
import { count, midnight, plural } from "../format";
import { modalOpen, typing, useKeysSetting } from "../issues/keys";
import { byNetwork } from "../networks";
import { navigate } from "../router";
import { ErrorAlert, type Mark, useTitle } from "../ui";
import {
  AddHostForm,
  AGENT_NOT_TOLD,
  AgentHost,
  HOST_KIND,
  useHosts,
} from "./agents";
import { kindLine, knownNetworks } from "./frame";
import { type Counts, hostCounts, weekParts } from "./model";
import {
  HOME_ASSISTANT_KIND,
  HomeAssistantForm,
  HomeHost,
  type Source,
  useSourceList,
} from "./sources";

// The reach line's hours: as many as the hub keeps of a host's outages.
const REACH_HOURS = 72;
const H = 3_600_000;
const DAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];
const TROUBLE: ReadonlySet<Mark> = new Set(["down", "worse", "new"]);

// Each host's state, figures and streams, which only the dashboard's answer
// gives. The page stands without it: the roster and the host then leave out
// what it would have said.
function useViews(refresh: unknown): Map<number, SourceView> | null {
  const [views, setViews] = useState<Map<number, SourceView> | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<{ sources: SourceView[] }>(
      "GET",
      `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setViews(new Map(body.sources.map((s) => [s.id, s])));
      },
      () => {
        // Left out, as above.
      },
    );
    return () => {
      controller.abort();
    };
  }, [refresh]);
  return views;
}

function isWaiting(source: Source): boolean {
  return (
    source.kind === HOST_KIND &&
    (source.host === undefined ||
      source.host === null ||
      source.host.state === "waiting")
  );
}

function wordsOf(
  source: Source,
  lane: Lane | undefined,
  now: number,
): [Mark, string] {
  if (isWaiting(source)) return ["quiet", "Waiting for pairing"];
  return hostWords(source, lane, now);
}

// The title says whether every host is being read, and names those that are not.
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

function Summary(props: {
  sources: Source[];
  views: Map<number, SourceView> | null;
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
      <p class="hp-sum">
        {`${hosts}${nets}.`}
        {waiting === 1 && " One is waiting for pairing."}
        {waiting > 1 && ` ${count(waiting)} are waiting for pairing.`}
      </p>
    );
  }
  const streams = sources.flatMap((s) => views.get(s.id)?.streams ?? []);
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
  const parts = weekParts(counts);
  return (
    <p class="hp-sum">
      {`${hosts} and ${plural(streams.length, "service")}${nets}. `}
      {parts.length === 0
        ? "None is new, silent or gone this week."
        : parts.map(([bold, after]) => (
            <span key={bold}>
              <b>{bold}</b>
              {after}
            </span>
          ))}
    </p>
  );
}

// The roster's notes: what is new, silent or gone, and an outage that is over.
function notesOf(
  view: SourceView | undefined,
  lane: Lane | undefined,
  firstHourMs: number,
  now: number,
) {
  const notes: [string, string][] = [];
  if (view !== undefined) {
    const counts = hostCounts(view.streams, now);
    if (counts.new > 0) notes.push(["new", `${count(counts.new)} new`]);
    if (counts.silent > 0)
      notes.push(["silent", `${count(counts.silent)} silent`]);
    if (counts.gone > 0) notes.push(["gone", `${count(counts.gone)} gone`]);
  }
  const marks = lane?.marks ?? [];
  const last = marks.lastIndexOf("down");
  if (last !== -1 && last < marks.length - 1) {
    const at = firstHourMs + last * H;
    const day =
      at >= midnight(now) ? "today" : `on ${DAYS[new Date(at).getDay()] ?? ""}`;
    notes.push(["gone", `out of reach ${day}`]);
  }
  return notes;
}

type Adding = "host" | "home";

function AddPanel(props: {
  hasHome: boolean;
  networks: string[];
  hosts: ReturnType<typeof useHosts>;
  add: Parameters<typeof HomeAssistantForm>[0]["add"];
  onAdded: (source: Source) => void;
  onLeftWaiting: (name: string) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<Adding>("host");
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  const shown = props.hasHome ? "host" : kind;
  return (
    <section class="hp-host hp-adding" aria-labelledby="hp-add-title">
      <div class="hp-top">
        <div>
          <h2 id="hp-add-title" ref={heading} tabIndex={-1}>
            Add a host
          </h2>
        </div>
        <div class="hp-acts">
          <button type="button" class="btn" onClick={props.onCancel}>
            Cancel
          </button>
        </div>
      </div>
      {!props.hasHome && (
        <div class="hp-sec">
          <div class="hp-chips" role="group" aria-label="What to add">
            <button
              type="button"
              class="hp-chip"
              aria-pressed={shown === "host" ? "true" : "false"}
              onClick={() => {
                setKind("host");
              }}
            >
              A Docker host
            </button>
            <button
              type="button"
              class="hp-chip"
              aria-pressed={shown === "home" ? "true" : "false"}
              onClick={() => {
                setKind("home");
              }}
            >
              Home Assistant
            </button>
          </div>
        </div>
      )}
      {shown === "host" ? (
        <AddHostForm
          hosts={props.hosts}
          network
          networks={props.networks}
          onAdded={props.onAdded}
          onLeftWaiting={props.onLeftWaiting}
        />
      ) : (
        <HomeAssistantForm
          add={props.add}
          network
          networks={props.networks}
          onAdded={props.onAdded}
        />
      )}
    </section>
  );
}

export function HostsPage(props: { id?: string }) {
  useTitle("Hosts");
  const found = useSourceList();
  const hosts = useHosts(found);
  const { sources } = found;
  // Bumped when a host joins or leaves, to read the figures again.
  const [round, setRound] = useState(0);
  const views = useViews(round);
  const { lanes } = useLanes(REACH_HOURS);
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // A notice the owner must act on reads as attention, not as done.
  const [warns, setWarns] = useState(false);
  const [keysOn] = useKeysSetting();
  const status = useRef<HTMLParagraphElement>(null);
  const now = Date.now();
  const networks = knownNetworks(sources ?? []);
  const byId = new Map((lanes?.lanes ?? []).map((l) => [l.source_id, l]));
  const words = new Map(
    (sources ?? []).map((s) => [s.id, wordsOf(s, byId.get(s.id), now)]),
  );
  const groups = byNetwork(sources ?? [], (s) =>
    TROUBLE.has((words.get(s.id) ?? ["quiet", ""])[0]),
  );
  const named = groups.some((g) => g.network !== null);
  const order = groups.flatMap((g) => g.hosts);
  const chosen =
    order.find((s) => props.id !== undefined && String(s.id) === props.id) ??
    order[0];
  const hasHome = sources?.some((s) => s.kind === HOME_ASSISTANT_KIND) ?? false;

  function tell(text: string, warning = false) {
    setNotice(text);
    setWarns(warning);
    status.current?.focus();
  }

  function choose(id: number) {
    setAdding(false);
    // A new host keeps the reader's place on the page, as the roster does.
    const y = window.scrollY;
    navigate(`/hosts/${String(id)}`, { replace: true });
    window.scrollTo(0, y);
  }

  function added(source: Source) {
    setRound(round + 1);
    tell(`${source.name} is added.`);
    choose(source.id);
  }

  async function remove(id: number): Promise<void> {
    const gone = sources?.find((s) => s.id === id);
    await found.remove(id);
    setRound(round + 1);
    tell(`${gone?.name ?? "The host"} is removed.`);
  }

  useEffect(() => {
    if (!keysOn) return undefined;
    function onKey(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (typing(event.target) || modalOpen(event.target)) return;
      const key = event.key.toLowerCase();
      if ((key !== "j" && key !== "k") || chosen === undefined) return;
      const at = order.findIndex((s) => s.id === chosen.id);
      const next =
        order[
          Math.max(0, Math.min(order.length - 1, at + (key === "j" ? 1 : -1)))
        ];
      if (next === undefined) return;
      event.preventDefault();
      choose(next.id);
      document
        .querySelector<HTMLButtonElement>(
          `.hp-h[data-host="${String(next.id)}"]`,
        )
        ?.focus({ preventScroll: true });
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  });

  const context = {
    view: chosen === undefined ? undefined : views?.get(chosen.id),
    lanes,
    networks,
    now,
  };

  return (
    <div class="hosts-page">
      <header class="hp-head">
        <div>
          <h1>{sources === null ? "Hosts" : title(sources)}</h1>
          {sources !== null && (
            <Summary
              sources={sources}
              views={views}
              networks={networks.length}
              now={now}
            />
          )}
        </div>
        {sources !== null && (
          <button
            type="button"
            class="btn primary"
            aria-expanded={adding ? "true" : "false"}
            onClick={() => {
              setAdding(!adding);
            }}
          >
            Add a host
          </button>
        )}
      </header>
      <p
        ref={status}
        tabIndex={-1}
        role="status"
        aria-live="polite"
        class={warns ? "result notice" : "result notice ok"}
      >
        {notice}
      </p>
      {sources === null ? (
        <div>
          {found.error === null && (
            <p role="status" class="muted">
              Loading the hosts.
            </p>
          )}
          <ErrorAlert message={found.error} />
        </div>
      ) : (
        <div class="hp-split">
          <nav class="hp-roster" aria-label="Hosts">
            {groups.map((group) => (
              <div
                key={group.network ?? ""}
                class="hp-group"
                role={named ? "group" : undefined}
                aria-label={named ? (group.network ?? "No network") : undefined}
              >
                {named && <h2>{group.network ?? "No network"}</h2>}
                {group.hosts.map((source) => {
                  const lane = byId.get(source.id);
                  const view = views?.get(source.id);
                  const [mark, word] = words.get(source.id) ?? ["quiet", ""];
                  const notes = notesOf(
                    view,
                    lane,
                    lanes?.first_hour_ms ?? 0,
                    now,
                  );
                  const on = !adding && chosen?.id === source.id;
                  return (
                    <button
                      key={source.id}
                      type="button"
                      class="hp-h"
                      data-host={source.id}
                      aria-pressed={on ? "true" : "false"}
                      onClick={() => {
                        choose(source.id);
                      }}
                    >
                      <span class="hp-h-top">
                        <b title={source.name}>{source.name}</b>
                        <span
                          class={
                            mark === "down"
                              ? "hp-state down"
                              : mark === "quiet" || mark === "done"
                                ? "hp-state"
                                : "hp-state need"
                          }
                        >
                          {word}
                        </span>
                      </span>
                      <span class="hp-kind">
                        {view === undefined
                          ? kindLine(source.kind)
                          : `${kindLine(source.kind)}, ${plural(view.streams.length, "service")}`}
                      </span>
                      {notes.length > 0 && (
                        <span class="hp-notes">
                          {notes.map(([tone, text]) => (
                            <span key={text} class={`hp-note ${tone}`}>
                              {text}
                            </span>
                          ))}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
            <div class="hp-add">
              <button
                type="button"
                class="btn"
                aria-expanded={adding ? "true" : "false"}
                onClick={() => {
                  setAdding(true);
                }}
              >
                Add a host
              </button>
            </div>
          </nav>
          {adding || chosen === undefined ? (
            adding ? (
              <AddPanel
                hasHome={hasHome}
                networks={networks}
                hosts={hosts}
                add={found.add}
                onAdded={(source) => {
                  setAdding(false);
                  added(source);
                }}
                onLeftWaiting={(name) => {
                  setAdding(false);
                  tell(
                    `${name} waits for pairing. Continue pairing from its page when its agent runs.`,
                  );
                }}
                onCancel={() => {
                  setAdding(false);
                }}
              />
            ) : (
              <section class="hp-host hp-none">
                <p class="hp-empty">
                  No hosts yet. Add one to start watching its logs.
                </p>
              </section>
            )
          ) : chosen.kind === HOST_KIND ? (
            <AgentHost
              key={chosen.id}
              source={chosen}
              context={context}
              hosts={hosts}
              onChange={found.change}
              onNetwork={(name) => {
                tell(`The network of ${name} is saved.`);
              }}
              onRemove={remove}
              onRevoked={(name, heard) => {
                tell(
                  heard
                    ? `${name} is revoked.`
                    : `${name} is revoked. ${AGENT_NOT_TOLD}`,
                  !heard,
                );
              }}
            />
          ) : (
            <HomeHost
              key={chosen.id}
              source={chosen}
              context={context}
              onChange={found.change}
              onNetwork={(name) => {
                tell(`The network of ${name} is saved.`);
              }}
              onReplaceToken={found.replaceToken}
              onRemove={remove}
              onTest={found.test}
            />
          )}
        </div>
      )}
    </div>
  );
}
