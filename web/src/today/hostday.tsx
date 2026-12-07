import { Fragment } from "preact";

import { type Look, lookOf, Strip, type StripCell } from "../charts";
import { clock, count, plural } from "../format";
import { byNetwork } from "../networks";
import { Link } from "../router";
import { type Kind, State } from "../ui";
import {
  type Change,
  firstHour,
  H,
  hostCells,
  type LanesBody,
  linesByHour,
  type Need,
  type NeedBlock,
  sentShare,
  type SourceView,
  type TimelineBody,
  type TroubleBody,
} from "./model";
import type { Beside } from "./reads";

// What a host's row ends with: that it is out of reach, how many things on it
// need the owner, why it is not read, that it is learning, or that it is
// quiet.
export function hostTail(
  source: SourceView,
  needs: Need[],
  blocks: NeedBlock[],
  now: number,
): [Kind, string] {
  if (source.state === "unreachable") {
    const need = needs.find(
      (n) => n.reason === "unreachable" && n.source.id === source.id,
    );
    return [
      "serious",
      need === undefined
        ? "Out of reach"
        : `Out of reach since ${clock(need.since_ms, now)}`,
    ];
  }
  const mine = blocks.filter((block) => block.source.id === source.id).length;
  if (mine > 0)
    return ["needs", mine === 1 ? "1 needs you" : `${count(mine)} need you`];
  if (source.state === "attention") return ["needs", "Needs you"];
  if (source.state === "not_read") return ["quiet", "Not read yet"];
  if (source.learning_until_ms > now) {
    return ["quiet", `Learning until ${clock(source.learning_until_ms, now)}`];
  }
  return ["quiet", "Quiet"];
}

// The cells in words, for a reader who is given the strip's name and not its
// cells.
function cellWords(name: string, cells: StripCell[]): string {
  const hours = (test: (cell: StripCell) => boolean) =>
    cells.filter(test).length;
  const parts = [
    `trouble in ${plural(
      hours((c) => (c.level ?? 0) > 0),
      "hour",
    )}`,
  ];
  const needed = hours((c) => c.amber === true);
  if (needed > 0) parts.push(`needing you in ${count(needed)}`);
  const down = hours((c) => c.down === true);
  if (down > 0) parts.push(`out of reach in ${count(down)}`);
  const maint = hours((c) => c.maint === true);
  if (maint > 0) parts.push(`maintenance in ${count(maint)}`);
  const changed = hours((c) => c.changed === true);
  if (changed > 0) parts.push(`an update in ${count(changed)}`);
  return `${name} over the last 24 hours: ${parts.join(", ")}`;
}

// What the cells' looks mean. The two shades of the ramp are always said;
// the rest only where a cell is drawn so, since a swatch of amber or red on a
// day that has neither would be the page's only one.
function Legend(props: { cells: StripCell[] }) {
  const looks = new Set<Look>(props.cells.map(lookOf));
  const updated = props.cells.some((cell) => cell.changed === true);
  return (
    <div class="legend">
      <span>
        <i class="k-usual" />
        Known trouble at its usual rate
      </span>
      <span>
        <i class="k-above" />
        Above usual, or new
      </span>
      {looks.has("amber") && (
        <span>
          <i class="k-needs" />
          Needs you
        </span>
      )}
      {looks.has("down") && (
        <span>
          <i class="k-down" />
          Out of reach
        </span>
      )}
      {looks.has("maint") && (
        <span>
          <i class="k-maint" />
          Maintenance
        </span>
      )}
      {updated && (
        <span>
          <i class="k-changed" />A service was updated
        </span>
      )}
    </div>
  );
}

export function HostDay(props: {
  sources: SourceView[];
  needs: Need[];
  blocks: NeedBlock[];
  lanes: Beside<LanesBody>;
  trouble: Beside<TroubleBody>;
  timeline: Beside<TimelineBody>;
  changes: Change[];
  now: number;
}) {
  const { now } = props;
  const shown = props.sources.filter((source) => source.enabled);
  if (shown.length === 0) {
    return (
      <p class="sub">
        No host is turned on. <Link href="/hosts">Add or turn on a host</Link>.
      </p>
    );
  }
  const lanes = props.lanes.body;
  const trouble = props.trouble.body;
  const first =
    lanes?.first_hour_ms ?? trouble?.first_hour_ms ?? firstHour(now);
  const lines = linesByHour(
    lanes?.lanes ?? [],
    new Set(shown.map((source) => source.id)),
  );
  const most = Math.max(...lines, 1);
  const total = lines.reduce((sum, n) => sum + n, 0);
  const sent = props.timeline.body?.sent ?? [];
  const sentTotal = sent.reduce((sum, n) => sum + n, 0);
  const groups = byNetwork(shown, (source) =>
    ["unreachable", "attention"].includes(source.state),
  );
  const cellsOf = new Map(
    shown.map((source) => [
      source.id,
      hostCells(source.id, {
        trouble,
        lane: lanes?.lanes.find((l) => l.source_id === source.id),
        changes: props.changes,
        first,
      }),
    ]),
  );
  // Nothing drawn would read as a day without trouble.
  const unread = trouble === null && props.trouble.failed;
  // So, while it is being read, the strips are held rather than drawn empty.
  const reading = trouble === null && !props.trouble.failed;
  const volReading = lanes === null && !props.lanes.failed;
  return (
    <>
      {reading && (
        <span class="sr" role="status">
          Reading the hosts' last 24 hours.
        </span>
      )}
      <div class="day" aria-busy={reading ? "true" : undefined}>
        <div class="blank" />
        <div class="axis" aria-hidden="true">
          {[0, 3, 6, 9, 12, 15, 18, 21].map((at) => (
            <span key={at}>{clock(first + at * H, first + at * H)}</span>
          ))}
        </div>
        <div class="blank" />
        <div class="sub">Lines read, and the share sent to the model</div>
        {volReading ? (
          <div class="vol" aria-hidden="true">
            <span class="held-shape held-vol" />
          </div>
        ) : (
          <div
            class="vol"
            role="img"
            aria-label={`Lines read each hour over the last 24 hours, ${count(total)} in all, with ${plural(sentTotal, "pattern")} sent to the model`}
          >
            {lines.map((n, at) => (
              <i
                key={at}
                style={{ height: `${String(Math.round((n / most) * 100))}%` }}
                data-tip={`${clock(first + at * H, first + at * H)}. ${plural(n, "line")} read, ${plural(sent[at] ?? 0, "pattern")} sent to the model`}
              >
                <b
                  style={{ height: `${String(sentShare(sent[at] ?? 0, n))}%` }}
                />
              </i>
            ))}
          </div>
        )}
        <div class="tail sub">
          {lanes === null
            ? props.lanes.failed
              ? "Could not be read"
              : ""
            : `${count(total)} in 24 hours`}
        </div>
        {groups.map((group) => (
          <Fragment key={group.network ?? ""}>
            {group.network !== null && (
              <div class="network">{group.network}</div>
            )}
            {group.hosts.map((source) => {
              const cells = cellsOf.get(source.id) ?? [];
              const [kind, word] = hostTail(
                source,
                props.needs,
                props.blocks,
                now,
              );
              const services = source.streams.filter(
                (stream) => !stream.gone,
              ).length;
              return (
                <Fragment key={source.id}>
                  <Link class="who" href={`/hosts/${String(source.id)}`}>
                    {source.name} <small>{plural(services, "service")}</small>
                  </Link>
                  {reading ? (
                    <span class="held-shape held-strip" aria-hidden="true" />
                  ) : (
                    <Strip
                      cells={cells}
                      label={cellWords(source.name, cells)}
                    />
                  )}
                  <div class="tail">
                    <State kind={kind}>{word}</State>
                  </div>
                </Fragment>
              );
            })}
          </Fragment>
        ))}
      </div>
      {unread && (
        <p class="sub">
          The hosts' trouble could not be read, so their cells are empty. It is
          read again with the hub's next read.
        </p>
      )}
      <Legend cells={[...cellsOf.values()].flat()} />
    </>
  );
}
