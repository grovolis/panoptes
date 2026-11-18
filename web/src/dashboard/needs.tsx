import { clock, count, kindName, plural, sourceLabel } from "../format";
import { Link } from "../router";
import { needState } from "../states";
import { Fact, Panel, State } from "../ui";
import type { Need } from "./dashboard";

function href(need: Need): string {
  if (need.issue_id !== null) return `/issues/${String(need.issue_id)}`;
  if (need.fold !== null) return `/issues?source=${String(need.source.id)}`;
  return `/hosts/${String(need.source.id)}`;
}

function subLine(need: Need): string | null {
  if (need.summary !== null) return need.summary;
  if (need.reason === "unreachable" || need.reason === "unread") {
    return need.error;
  }
  if (need.reason === "urgent") return "The model judged this urgent.";
  return null;
}

// Under the host's name: the stream, else what the whole host is. A Home
// Assistant left with its kind's name is not named twice, as in the hub's
// own sentences.
function under(need: Need, kinds: Map<number, string>): string | null {
  if (need.stream !== null) return need.stream.name;
  const kind = kinds.get(need.source.id);
  if (kind !== "home_assistant") return "the whole host";
  const label = sourceLabel(kind, need.source.name);
  return label === need.source.name ? null : kindName(kind);
}

function Head() {
  return (
    <div class="tr h" aria-hidden="true">
      <span>State</span>
      <span>Issue</span>
      <span>Where</span>
      <span class="num">Seen</span>
      <span class="num">Since</span>
    </div>
  );
}

function Row(props: {
  need: Need;
  kinds: Map<number, string>;
  now: number;
  wait?: boolean;
}) {
  const { need, now } = props;
  const [mark, word] = needState(need.reason);
  const sub = subLine(need);
  const line = under(need, props.kinds);
  // A need with no issue of its own, such as a host out of reach, has no count
  // worth reading.
  const counted = need.issue_id !== null || need.fold !== null;
  return (
    <li>
      <Link class={props.wait === true ? "tr wait" : "tr"} href={href(need)}>
        <span class="st">
          <State mark={mark}>{word}</State>
        </span>
        <span class="what">
          <span class="t">
            <span class="title">{need.title}</span>
            {need.muted && <Fact>Muted</Fact>}
            {need.alert_sent_ms !== null && (
              <Fact sent>{`Alert sent ${clock(need.alert_sent_ms, now)}`}</Fact>
            )}
          </span>
          {sub !== null && <span class="d">{sub}</span>}
        </span>
        <span class="where">
          <b>{need.source.name}</b>
          {line !== null && <span>{line}</span>}
        </span>
        {/* The column heads are hidden from assistive technology, which
            reads each row as one link, so the figures carry their own. */}
        <span class="num seen">
          {counted && <span class="sr">Seen </span>}
          {counted ? count(need.count) : ""}
        </span>
        <span class="num since">
          <span class="sr">since </span>
          {clock(need.since_ms, now)}
        </span>
      </Link>
    </li>
  );
}

export function NeedsTable(props: {
  needs: Need[];
  more: number;
  kinds: Map<number, string>;
  now: number;
  // Whether a run has read anything, so that an empty list is not taken for
  // an all-clear before then.
  read?: boolean;
}) {
  const aside = <Link href="/issues">All issues</Link>;
  if (props.needs.length === 0) {
    const read = props.read ?? true;
    return (
      <Panel title="Needs attention" aside={aside}>
        <div class="empty">
          {read && <State mark="quiet">Clear</State>}
          <span>
            {read
              ? "Nothing needs your attention right now."
              : "Nothing has been read yet."}
          </span>
        </div>
      </Panel>
    );
  }
  return (
    <Panel title="Needs attention" aside={aside}>
      <Head />
      <ul class="rows">
        {props.needs.map((need, index) => (
          <Row
            key={`${need.reason}-${String(need.issue_id ?? need.fold ?? index)}`}
            need={need}
            kinds={props.kinds}
            now={props.now}
          />
        ))}
      </ul>
      {props.more > 0 && (
        <p class="panel-foot">
          <Link href="/issues">and {count(props.more)} more</Link>
        </p>
      )}
    </Panel>
  );
}

export function CanWait(props: {
  issues: Need[];
  more: number;
  kinds: Map<number, string>;
  nextDigestMs: number | null;
  now: number;
}) {
  if (props.issues.length === 0) return null;
  return (
    <Panel
      title="Can wait"
      aside={
        props.nextDigestMs === null
          ? plural(props.issues.length + props.more, "issue")
          : `The next digest goes out at ${clock(props.nextDigestMs, props.now)}.`
      }
    >
      <Head />
      <ul class="rows">
        {props.issues.map((issue, index) => (
          <Row
            key={String(issue.issue_id ?? index)}
            need={issue}
            kinds={props.kinds}
            now={props.now}
            wait
          />
        ))}
      </ul>
      {props.more > 0 && (
        <p class="panel-foot">
          <Link href="/issues?severity=digest">
            and {count(props.more)} more
          </Link>
        </p>
      )}
    </Panel>
  );
}
