import { count } from "./format";
import { Link } from "./router";

export type Level = 0 | 1 | 2 | 3 | 4 | 5;

export type StripCell = {
  // How much, on the data ramp; nothing when it is 0 or left out.
  level?: Level;
  // The cell is of a time when something needed the owner.
  amber?: boolean;
  // What is drawn was out of reach then.
  down?: boolean;
  // A maintenance window covered it.
  maint?: boolean;
  // Something was changed then, as a service is by an update.
  changed?: boolean;
  tip?: string;
  href?: string;
};

// How dark an issue's cell is: by how far what was seen is above its usual
// rate, so that a chatty problem at its usual rate stays faint, and by how
// much was seen where no usual rate is known yet.
export function shade(seen: number, usual: number | null): Level {
  if (seen <= 0) return 0;
  if (usual !== null && usual > 0) {
    const ratio = seen / usual;
    return ratio <= 1.6 ? 1 : ratio <= 3 ? 2 : ratio <= 8 ? 3 : 4;
  }
  return seen <= 2 ? 2 : seen <= 20 ? 3 : 4;
}

// The one look a cell is drawn in: out of reach before all else, a
// maintenance window only where nothing was seen in it, then amber, then the
// ramp. A legend reads it to explain only what is drawn.
export type Look = "down" | "maint" | "amber" | "ramp" | "none";

export function lookOf(cell: StripCell): Look {
  const level = cell.level ?? 0;
  if (cell.down === true) return "down";
  if (cell.maint === true && level === 0) return "maint";
  if (cell.amber === true) return "amber";
  return level > 0 ? "ramp" : "none";
}

function cellClass(cell: StripCell): string {
  const level = cell.level ?? 0;
  const look = lookOf(cell);
  const names: string[] = [];
  if (look === "down" || look === "maint") names.push(look);
  else if (look === "amber") {
    names.push(`a${String(Math.max(1, Math.min(3, level - 1)))}`);
  } else if (look === "ramp") names.push(`v${String(level)}`);
  if (cell.changed === true) names.push("chg");
  return names.join(" ");
}

// The left and right arrows, Home and End move between a strip's links.
function between(event: KeyboardEvent) {
  const step = { ArrowLeft: -1, ArrowRight: 1, Home: -Infinity, End: Infinity }[
    event.key
  ];
  const at = event.target;
  if (step === undefined || !(at instanceof HTMLAnchorElement)) return;
  const links = [
    ...(at.parentElement?.querySelectorAll<HTMLAnchorElement>("a") ?? []),
  ];
  const next =
    links[Math.max(0, Math.min(links.length - 1, links.indexOf(at) + step))];
  if (next === undefined) return;
  event.preventDefault();
  next.focus();
}

// Cells over time, oldest first: one an hour, six hours or a day. `label`
// says in words what the cells show, since a screen reader is given that and
// not the cells; a cell with a link is a link under its own words. Where
// many strips stand in one list, `oneStop` makes each a single stop for Tab,
// at its latest link, with the arrows to move between its links.
export function Strip(props: {
  cells: StripCell[];
  label: string;
  thin?: boolean;
  oneStop?: boolean;
}) {
  const linked = props.cells.some((cell) => cell.href !== undefined);
  const oneStop = props.oneStop === true;
  const latest = props.cells.findLastIndex((cell) => cell.href !== undefined);
  return (
    <div
      class={props.thin === true ? "cellstrip thin" : "cellstrip"}
      role={linked ? "group" : "img"}
      aria-label={props.label}
      onKeyDown={oneStop ? between : undefined}
    >
      {props.cells.map((cell, at) =>
        cell.href === undefined ? (
          <i
            // The cells are a fixed row, oldest first.
            key={at}
            class={cellClass(cell)}
            data-tip={cell.tip}
            aria-hidden={linked ? "true" : undefined}
          />
        ) : (
          <Link
            key={at}
            href={cell.href}
            class={cellClass(cell)}
            data-tip={cell.tip}
            aria-label={cell.tip ?? props.label}
            tabIndex={oneStop ? (at === latest ? 0 : -1) : undefined}
          >
            {null}
          </Link>
        ),
      )}
    </div>
  );
}

export type BarMark = { at: number; words: string };
export type BarTick = { at: number; words: string };

// The room under the axis for the ticks' words, above the bars when there
// are no marks, and for each line of the marks' words when there are.
const UNDER = 16;
const ABOVE = 6;
const ABOVE_MARKS = 30;
const MARK_LINE = 14;

// The line of words each mark takes, the first being the top one. Words run
// rightwards from a mark in the left of the drawing and back leftwards from
// one in the right, so the first kind step down from left to right and the
// second from right to left: no mark's words then cross a neighbour's line.
function markLines(marks: BarMark[], flipped: (mark: BarMark) => boolean) {
  const byPlace = [...marks].sort((a, b) => a.at - b.at);
  const order = [
    ...byPlace.filter((mark) => !flipped(mark)),
    ...byPlace.filter(flipped).reverse(),
  ];
  return new Map(order.map((mark, line) => [mark, line]));
}

// Bars over time, oldest first, with the usual rate as a dashed line, words
// under the axis at `ticks` and what happened marked at `marks`. `label` says
// what the bars count; the marks' words are added to it, since a screen
// reader is given the label and not the drawing.
export function Bars(props: {
  values: number[];
  label: string;
  usual?: number;
  marks?: BarMark[];
  ticks?: BarTick[];
  tone?: "hot" | "red";
  // The first bar that takes the tone: those before it are of a time when
  // nothing was asked of the owner yet.
  from?: number;
  width?: number;
  height?: number;
}) {
  const { values } = props;
  const marks = props.marks ?? [];
  const width = props.width ?? 300;
  const height = props.height ?? 96;
  const usual = props.usual ?? 0;
  const top =
    marks.length > 0
      ? Math.max(ABOVE_MARKS, 2 + MARK_LINE * marks.length)
      : ABOVE;
  const base = height - UNDER;
  // Half as much again as the usual rate, so that its line is never the top.
  const max = Math.max(...values, usual * 1.5, 1);
  const step = width / Math.max(1, values.length);
  const y = (value: number) => base - (value / max) * (base - top);
  const last = values.length - 1;
  const markX = (mark: BarMark) => mark.at * step + step / 2;
  // Past the middle the words run back from the mark, to stay inside.
  const flipped = (mark: BarMark) => markX(mark) > width * 0.55;
  const lines = markLines(marks, flipped);
  return (
    <svg
      class="bars"
      viewBox={`0 0 ${String(width)} ${String(height)}`}
      role="img"
      aria-label={[props.label, ...marks.map((mark) => mark.words)].join(". ")}
    >
      {values.map((value, at) => {
        if (value <= 0) return null;
        // An hour that saw anything shows, however tall its neighbours.
        const tall = Math.max(2, base - y(value));
        return (
          <rect
            key={at}
            class={
              props.tone === undefined || at < (props.from ?? 0)
                ? "b"
                : `b ${props.tone}`
            }
            x={(at * step + 1).toFixed(1)}
            y={(base - tall).toFixed(1)}
            width={(step - 2).toFixed(1)}
            height={tall.toFixed(1)}
            rx="1.5"
          />
        );
      })}
      {usual > 0 && (
        <line
          class="usual"
          x1="0"
          x2={String(width)}
          y1={y(usual).toFixed(1)}
          y2={y(usual).toFixed(1)}
        />
      )}
      <line
        class="axis"
        x1="0"
        x2={String(width)}
        y1={String(base + 0.5)}
        y2={String(base + 0.5)}
      />
      {(props.ticks ?? []).map((tick) => {
        // The first and the last keep inside the drawing's edges.
        const end = tick.at >= last;
        return (
          <text
            key={tick.at}
            x={String(
              tick.at === 0 ? 0 : end ? width : tick.at * step + step / 2,
            )}
            y={String(height - 3)}
            text-anchor={tick.at === 0 ? "start" : end ? "end" : "middle"}
          >
            {tick.words}
          </text>
        );
      })}
      {marks.map((mark, k) => {
        const x = markX(mark);
        const line = 10 + (lines.get(mark) ?? k) * MARK_LINE;
        const flip = flipped(mark);
        return (
          <g key={k}>
            <line
              class="mk"
              x1={String(x)}
              x2={String(x)}
              y1={String(line + 3)}
              y2={String(base)}
            />
            <circle
              class="mk-dot"
              cx={String(x)}
              cy={String(line - 3)}
              r="2.5"
            />
            <text
              class="mk-text"
              x={String(flip ? x - 7 : x + 7)}
              y={String(line)}
              text-anchor={flip ? "end" : "start"}
            >
              {mark.words}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

// The rate now against the usual one: a bar for now, the ramp's darkest when
// it is more than twice the usual, and a tick at the usual. Both are said in
// words. It is never amber: a rate says how much, not that the owner is
// needed.
export function Bullet(props: { now: number; usual: number; label?: string }) {
  const { now, usual } = props;
  // Room past the larger of the two, so that neither ends at the edge.
  const scale = Math.max(now, usual, 0.5) * 1.6;
  const over = usual > 0 && now > usual * 2;
  const words =
    props.label ??
    (usual > 0
      ? `${count(now)} an hour now, usually ${count(usual)}`
      : `${count(now)} an hour now, no usual rate yet`);
  return (
    <div class="bullet" role="img" aria-label={words} data-tip={words}>
      <i
        class={over ? "over" : undefined}
        style={{ width: `${String(Math.min(100, (now / scale) * 100))}%` }}
      />
      {usual > 0 && (
        <b
          style={{ left: `${String(Math.min(98, (usual / scale) * 100))}%` }}
        />
      )}
    </div>
  );
}
