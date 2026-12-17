import type { JSX } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { plural } from "../format";
import { ChevronRightIcon } from "../icons";
import { kept, readKept } from "../kept";
import { useMedia } from "../media";
import { Button, ErrorAlert, Held, messageOf, Seg, State } from "../ui";
import {
  aroundOf,
  boundsOf,
  changeBefore,
  clockOf,
  firstChosen,
  type Lane,
  type LaneGroup,
  type Lanes,
  lanesFrom,
  type Mark,
  marksOf,
  moved,
  PRESETS,
  spanWords,
  ticksOf,
  type Tone,
  whenOf,
  windowPath,
  type WindowBody,
  windowWords,
  zoomed,
} from "./lanes-model";
import { type Choice, eventRow } from "./model";
import { RowBody } from "./row";

// What each mark is called, for the key under the lanes and for a reader.
const TONES: [Tone, string][] = [
  ["needs", "Needs you"],
  ["on", "Still going"],
  ["quiet", "Came and went"],
  ["maint", "Maintenance"],
  ["down", "Out of reach"],
  ["spike", "Logging far more than usual"],
  ["silent", "Silent"],
  ["upd", "Update"],
  ["alert", "Alert"],
  ["new", "New service"],
  ["gone", "Service gone"],
];

function useWindow(path: string) {
  const [body, setBody] = useState<WindowBody | undefined>(() =>
    kept<WindowBody>(path),
  );
  const [error, setError] = useState<string | null>(null);
  const live = useRef(0);

  async function read() {
    const mine = ++live.current;
    try {
      const found = await readKept<WindowBody>(path);
      if (mine !== live.current) return;
      setBody(found);
      setError(null);
    } catch (failed) {
      if (mine === live.current) setError(messageOf(failed));
    }
  }

  useEffect(() => {
    const had = kept<WindowBody>(path);
    if (had !== undefined) setBody(had);
    void read();
    return () => {
      live.current += 1;
    };
  }, [path]);

  return { body, error, read };
}

function labelOf(mark: Mark): string {
  const row = eventRow(mark.event, 0);
  const where =
    mark.stream === null
      ? ""
      : `, ${mark.stream.name} on ${mark.event.source.name}`;
  return `${row?.name ?? ""}${where}, ${clockOf(mark.start)}`;
}

function pct(at: number, from: number, to: number): number {
  return Math.min(100, Math.max(0, ((at - from) / (to - from)) * 100));
}

type Placed = { lane: Lane; height: "host" | "service" };

function MarkButton(props: {
  mark: Mark;
  lane: Lane;
  from: number;
  to: number;
  chosen: boolean;
  inTabOrder: boolean;
  onChoose: (mark: Mark) => void;
  onKey: (event: KeyboardEvent, lane: Lane, mark: Mark) => void;
}) {
  const { mark, from, to } = props;
  const left = pct(mark.start, from, to);
  const width = mark.end === null ? null : pct(mark.end, from, to) - left;
  return (
    <button
      type="button"
      class={`evl-mark t-${mark.tone}${mark.end === null ? " point" : ""}${props.chosen ? " evl-picked" : ""}`}
      style={
        width === null
          ? { left: `${String(left)}%` }
          : { left: `${String(left)}%`, width: `max(6px, ${String(width)}%)` }
      }
      aria-label={labelOf(mark)}
      aria-pressed={props.chosen}
      title={labelOf(mark)}
      tabIndex={props.inTabOrder ? 0 : -1}
      data-mark={`${props.lane.key}|${mark.key}`}
      onClick={() => {
        props.onChoose(mark);
      }}
      onKeyDown={(event) => {
        props.onKey(event, props.lane, mark);
      }}
    />
  );
}

function Panel(props: {
  mark: Mark | null;
  marks: Mark[];
  from: number;
  now: number;
  onChoose: (mark: Mark) => void;
}) {
  const { mark, now } = props;
  if (mark === null) {
    return (
      <section class="evl-panel" aria-label="Chosen">
        <p class="evl-hint">Choose anything to see what else was going on.</p>
      </section>
    );
  }
  const row = eventRow(mark.event, 0);
  const around = aroundOf(mark, props.marks, now);
  const before = changeBefore(mark, props.marks);
  const worse = mark.event.spell?.worse_ms ?? [];
  return (
    <section class="evl-panel" aria-label="Chosen">
      <div class="evl-what">
        {row !== null && (
          <>
            <p class="evl-state">
              <State kind={row.kind}>{row.word}</State>
              {row.where !== null && <span class="evt-where">{row.where}</span>}
            </p>
            <h2>{row.name}</h2>
          </>
        )}
        <p class="sub">{spanWords(mark, now)}</p>
        {worse.length > 0 && (
          <p class="sub">{`Got worse at ${worse.map(clockOf).join(", ")}.`}</p>
        )}
        {row !== null && row.now !== null && (
          <p class={row.nowNeeds ? "evl-now needs" : "evl-now"}>{row.now}</p>
        )}
        {row !== null && <RowBody row={row} />}
      </div>
      <div class="evl-near">
        <h3>{`Going on around ${clockOf(mark.start)}`}</h3>
        {around.length === 0 ? (
          <p class="evl-nothing">
            Nothing else was seen on any host within half an hour.
          </p>
        ) : (
          <ul>
            {around.map(({ mark: other, words }) => {
              const theirs = eventRow(other.event, 0);
              return (
                <li key={other.key}>
                  <button
                    type="button"
                    onClick={() => {
                      props.onChoose(other);
                    }}
                  >
                    <span class="evl-rel">{words}</span>
                    <i class={`evl-key t-${other.tone}`} aria-hidden="true" />
                    <span class="evl-near-name">{theirs?.name ?? ""}</span>
                    {theirs?.where !== null && theirs?.where !== undefined && (
                      <span class="evt-where">{theirs.where}</span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        <p class="evl-before">
          {before === null
            ? `Nothing changed on ${mark.event.source.name} between ${whenOf(props.from, now)} and it.`
            : `The last change on ${mark.event.source.name} before it: ${eventRow(before.event, 0)?.name ?? ""}, ${whenOf(before.start, now)}.`}
        </p>
      </div>
    </section>
  );
}

// A phone: the timeline's own width for one.
const PHONE = "(max-width: 820px)";

function along(at: number, from: number, to: number): number {
  // From the top, newest first.
  return ((to - Math.min(to, Math.max(from, at))) / (to - from)) * 100;
}

// The lanes turned on their side: time runs down, newest at the top, and a
// column for each host, or for each service of the host opened.
function Columns(props: {
  groups: LaneGroup[];
  opened: number | null;
  onOpen: (host: number | null) => void;
  from: number;
  to: number;
  now: number;
  chosen: Mark | null;
  onChoose: (mark: Mark) => void;
}) {
  const { from, to, now } = props;
  const rows = props.groups.flatMap((group) => group.rows);
  const opened = rows.find((row) => row.lane.host.id === props.opened) ?? null;
  const columns =
    opened === null
      ? rows.map((row) => ({
          lane: row.lane,
          name: row.lane.host.name,
          needs: row.needs,
          opens: row.lane.host.id,
        }))
      : opened.services.map((lane) => ({
          lane,
          name: lane.stream?.name ?? "",
          needs: lane.marks.some((mark) => mark.tone === "needs"),
          opens: null,
        }));
  const hours = ticksOf(from, to, now);
  return (
    <div class="evl-phone">
      {opened !== null && (
        <p class="evl-opened">
          <span>{`Services on ${opened.lane.host.name}`}</span>
          <Button
            quiet
            onClick={() => {
              props.onOpen(null);
            }}
          >
            All hosts
          </Button>
        </p>
      )}
      <div class="evl-cols">
        <div
          class="evl-colgrid"
          style={{
            gridTemplateColumns: `44px repeat(${String(Math.max(1, columns.length))}, minmax(64px, 1fr))`,
          }}
        >
          <span class="evl-colcorner" />
          {columns.map((column) =>
            column.opens === null ? (
              <span
                key={column.lane.key}
                class={column.needs ? "evl-colname needs" : "evl-colname"}
              >
                {column.name}
              </span>
            ) : (
              <button
                key={column.lane.key}
                type="button"
                class={column.needs ? "evl-colname needs" : "evl-colname"}
                aria-label={`${column.name}: show its services`}
                onClick={() => {
                  props.onOpen(column.opens);
                }}
              >
                {column.name}
              </button>
            ),
          )}
          <div class="evl-hours" aria-hidden="true">
            {to >= now - 60_000 && <span style={{ top: "0%" }}>now</span>}
            {hours.map((tick) => (
              <span
                key={tick.at}
                style={{ top: `${String(along(tick.at, from, to))}%` }}
              >
                {tick.words}
              </span>
            ))}
          </div>
          {columns.map((column) => (
            <div
              key={column.lane.key}
              class="evl-col"
              role="group"
              aria-label={
                column.lane.stream === null
                  ? column.lane.host.name
                  : `${column.lane.stream.name} on ${column.lane.host.name}`
              }
            >
              {hours.map((tick) => (
                <i
                  key={tick.at}
                  class="evl-hourline"
                  style={{ top: `${String(along(tick.at, from, to))}%` }}
                />
              ))}
              {column.lane.marks.map((mark) => {
                const top = along(mark.end ?? mark.start, from, to);
                const bottom = along(mark.start, from, to);
                return (
                  <button
                    key={mark.key}
                    type="button"
                    class={`evl-vmark t-${mark.tone}${mark.end === null ? " point" : ""}${mark.key === props.chosen?.key ? " evl-picked" : ""}`}
                    style={
                      mark.end === null
                        ? { top: `${String(top)}%` }
                        : {
                            top: `${String(top)}%`,
                            height: `max(6px, ${String(bottom - top)}%)`,
                          }
                    }
                    aria-label={labelOf(mark)}
                    aria-pressed={mark.key === props.chosen?.key}
                    onClick={() => {
                      props.onChoose(mark);
                    }}
                  />
                );
              })}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function LanesView(props: {
  choice: Choice;
  lanes: Lanes;
  now: number;
  onLanes: (lanes: Lanes) => void;
  // The filters, given the chosen service's name once the window names it.
  filters: (serviceName: string | null) => JSX.Element;
}) {
  const { choice, now } = props;
  const phone = useMedia(PHONE);
  // A phone shows a day at a time; the address keeps what a wide window chose.
  const lanes = phone ? { span: 24 as const, to: props.lanes.to } : props.lanes;
  const [phoneOpen, setPhoneOpen] = useState<number | null>(choice.host);
  const path = windowPath(choice, lanes, now);
  const { body, error, read } = useWindow(path);
  const [open, setOpen] = useState<ReadonlySet<number>>(
    () => new Set(choice.host === null ? [] : [choice.host]),
  );
  const [chosenKey, setChosenKey] = useState<string | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  const plot = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (choice.host !== null)
      setOpen((was) => new Set([...was, choice.host as number]));
  }, [choice.host]);

  const [from, to] =
    body === undefined ? boundsOf(lanes, now) : [body.from_ms, body.to_ms];
  const keptSince = body?.kept_since_ms ?? 0;
  const marks = body === undefined ? [] : marksOf(body.events, now);
  const groups =
    body === undefined
      ? []
      : lanesFrom(
          body.hosts,
          marks,
          phone ? new Set(phoneOpen === null ? [] : [phoneOpen]) : open,
        );
  const chosen =
    marks.find((mark) => mark.key === chosenKey) ??
    (chosenKey === null ? firstChosen(marks) : null);
  const ticks = ticksOf(from, to, now);
  const placed: Placed[] = groups.flatMap((group) =>
    group.rows.flatMap((row) => [
      { lane: row.lane, height: "host" as const },
      ...row.services.map((lane) => ({ lane, height: "service" as const })),
    ]),
  );

  const choose = (mark: Mark) => {
    setChosenKey(mark.key);
  };

  const focusMark = (lane: Lane, mark: Mark) => {
    const found = plot.current?.querySelector<HTMLElement>(
      `[data-mark="${CSS.escape(`${lane.key}|${mark.key}`)}"]`,
    );
    found?.focus();
  };

  const onKey = (event: KeyboardEvent, lane: Lane, mark: Mark) => {
    const inTime = [...lane.marks].sort((a, b) => a.start - b.start);
    const at = inTime.findIndex((m) => m.key === mark.key);
    let next: [Lane, Mark] | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      const step = event.key === "ArrowRight" ? 1 : -1;
      const other = inTime[at + step];
      if (other !== undefined) next = [lane, other];
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const step = event.key === "ArrowDown" ? 1 : -1;
      const index = placed.findIndex((p) => p.lane.key === lane.key);
      for (let i = index + step; i >= 0 && i < placed.length; i += step) {
        const other = placed[i]?.lane;
        if (other === undefined || other.marks.length === 0) continue;
        const nearest = [...other.marks].sort(
          (a, b) =>
            Math.abs(a.start - mark.start) - Math.abs(b.start - mark.start),
        )[0];
        if (nearest !== undefined) next = [other, nearest];
        break;
      }
    } else {
      return;
    }
    event.preventDefault();
    if (next !== null) focusMark(...next);
  };

  const preset = lanes.span === 24 ? "24" : lanes.span === 168 ? "168" : "";

  const serviceName =
    choice.service === null
      ? null
      : (body?.events.find((e) => e.stream?.id === choice.service)?.stream
          ?.name ?? "one service");

  return (
    <div class="evl">
      {props.filters(serviceName)}
      <div class="evl-controls">
        {!phone && (
          <Seg<"24" | "168">
            label="How long a window"
            value={preset as "24" | "168"}
            options={PRESETS}
            onChange={(value) => {
              props.onLanes({ span: value === "168" ? 168 : 24, to: null });
            }}
          />
        )}
        <Button
          onClick={() => {
            props.onLanes(moved(lanes, -1, now, keptSince));
          }}
          disabled={from <= keptSince}
        >
          Earlier
        </Button>
        <Button
          onClick={() => {
            props.onLanes(moved(lanes, 1, now, keptSince));
          }}
          disabled={lanes.to === null}
        >
          Later
        </Button>
        {!phone && (
          <span class="evl-zoom">
            <button
              type="button"
              class="btn"
              aria-label="Zoom out"
              aria-disabled={lanes.span === 168 ? "true" : undefined}
              onClick={() => {
                if (lanes.span !== 168)
                  props.onLanes(
                    zoomed(lanes, 1, now, keptSince, chosen?.start ?? null),
                  );
              }}
            >
              −
            </button>
            <button
              type="button"
              class="btn"
              aria-label="Zoom in"
              aria-disabled={lanes.span === 1 ? "true" : undefined}
              onClick={() => {
                if (lanes.span !== 1)
                  props.onLanes(
                    zoomed(lanes, -1, now, keptSince, chosen?.start ?? null),
                  );
              }}
            >
              +
            </button>
          </span>
        )}
      </div>
      <p class="evl-window">{windowWords(from, to, now)}</p>
      {body === undefined ? (
        error === null ? (
          <Held words="Reading what was going on." count={6} shape="row" />
        ) : (
          <div class="evt-failed">
            <ErrorAlert message={error} />
            <Button
              onClick={() => {
                void read();
              }}
            >
              Try again
            </Button>
          </div>
        )
      ) : (
        <>
          <ErrorAlert message={error} />
          {phone ? (
            <Columns
              groups={groups}
              opened={phoneOpen}
              onOpen={setPhoneOpen}
              from={from}
              to={to}
              now={now}
              chosen={chosen}
              onChoose={choose}
            />
          ) : (
            <div class="evl-grid">
              <div class="evl-names">
                <div class="evl-axis" />
                {groups.map((group) => (
                  <div key={group.network ?? ""} role="presentation">
                    {group.network !== null && (
                      <div class="evl-group">{group.network}</div>
                    )}
                    {group.rows.map((row) => (
                      <div key={row.lane.key}>
                        <div class="evl-name evl-host">
                          <button
                            type="button"
                            aria-expanded={open.has(row.lane.host.id)}
                            onClick={() => {
                              const next = new Set(open);
                              if (next.has(row.lane.host.id))
                                next.delete(row.lane.host.id);
                              else next.add(row.lane.host.id);
                              setOpen(next);
                            }}
                          >
                            <ChevronRightIcon />
                            <span class="evl-hostname">
                              {row.lane.host.name}
                            </span>
                            {row.needs && (
                              <span class="evl-needs">Needs you</span>
                            )}
                          </button>
                        </div>
                        {row.services.map((lane) => (
                          <div key={lane.key} class="evl-name evl-service">
                            {lane.stream?.name}
                          </div>
                        ))}
                      </div>
                    ))}
                  </div>
                ))}
              </div>
              <div
                class="evl-plot"
                ref={plot}
                onPointerMove={(event) => {
                  if (event.pointerType !== "mouse") return;
                  const box = event.currentTarget.getBoundingClientRect();
                  if (box.width <= 0) return;
                  setCursor(
                    Math.min(
                      1,
                      Math.max(0, (event.clientX - box.left) / box.width),
                    ),
                  );
                }}
                onPointerLeave={() => {
                  setCursor(null);
                }}
              >
                <div class="evl-axis" aria-hidden="true">
                  {ticks.map((tick) => (
                    <span
                      key={tick.at}
                      style={{ left: `${String(pct(tick.at, from, to))}%` }}
                    >
                      {tick.words}
                    </span>
                  ))}
                  {now >= from && now <= to && (
                    <span
                      class="now"
                      style={{ left: `${String(pct(now, from, to))}%` }}
                    >
                      now
                    </span>
                  )}
                </div>
                {groups.map((group) => (
                  <div key={group.network ?? ""} role="presentation">
                    {group.network !== null && <div class="evl-group" />}
                    {group.rows.map((row) =>
                      [row.lane, ...row.services].map((lane) => {
                        const inTime = [...lane.marks].sort(
                          (a, b) => a.start - b.start,
                        );
                        const tabbed =
                          lane.marks.find((m) => m.key === chosen?.key) ??
                          inTime[0];
                        return (
                          <div
                            key={lane.key}
                            class={`evl-track ${lane.stream === null ? "evl-host" : "evl-service"}`}
                            role="group"
                            aria-label={
                              lane.stream === null
                                ? lane.host.name
                                : `${lane.stream.name} on ${lane.host.name}`
                            }
                          >
                            {lane.marks.map((mark) => (
                              <MarkButton
                                key={mark.key}
                                mark={mark}
                                lane={lane}
                                from={from}
                                to={to}
                                chosen={mark.key === chosen?.key}
                                inTabOrder={mark.key === tabbed?.key}
                                onChoose={choose}
                                onKey={onKey}
                              />
                            ))}
                            {lane.stream === null &&
                              lane.marks
                                .filter(
                                  (mark) =>
                                    mark.tone === "maint" && mark.end !== null,
                                )
                                .map((mark) => (
                                  <span
                                    key={`${mark.key}:n`}
                                    class="evl-count"
                                    aria-hidden="true"
                                    style={{
                                      left: `calc(${String(pct(mark.end ?? mark.start, from, to))}% + 6px)`,
                                    }}
                                  >
                                    {plural(
                                      mark.event.window?.began ?? 0,
                                      "issue",
                                    )}
                                  </span>
                                ))}
                          </div>
                        );
                      }),
                    )}
                  </div>
                ))}
                <div class="evl-lines" aria-hidden="true">
                  {ticks.map((tick) => (
                    <i
                      key={tick.at}
                      style={{ left: `${String(pct(tick.at, from, to))}%` }}
                    />
                  ))}
                  {now >= from && now <= to && (
                    <i
                      class="now"
                      style={{ left: `${String(pct(now, from, to))}%` }}
                    />
                  )}
                </div>
                {cursor !== null && (
                  <div
                    class="evl-cursor"
                    aria-hidden="true"
                    style={{ left: `${String(cursor * 100)}%` }}
                  >
                    <span>{clockOf(from + cursor * (to - from))}</span>
                  </div>
                )}
              </div>
            </div>
          )}
          {marks.length === 0 && (
            <p class="evt-none">Nothing happened on any host in this window.</p>
          )}
          {body.cut && (
            <p class="sub">
              Not everything is drawn in this window. Zoom in, or open the list.
            </p>
          )}
          <ul class="evl-legend" aria-label="What the marks mean">
            {TONES.map(([tone, words]) => (
              <li key={tone}>
                <i class={`evl-key t-${tone}`} aria-hidden="true" />
                {words}
              </li>
            ))}
          </ul>
          <Panel
            mark={chosen}
            marks={marks}
            from={from}
            now={now}
            onChoose={choose}
          />
        </>
      )}
    </div>
  );
}
