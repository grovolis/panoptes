import { costText, count, usd } from "../format";
import { modelFix, type ModelStatus } from "../model-status";
import { Link } from "../router";
import {
  type Pipeline,
  SIEVE_HEIGHT,
  SIEVE_WIDTH,
  sieveHeight,
  type SpendBody,
  type Stage,
} from "./model";

// The stages drawn narrowing from the lines read to the alerts sent: a post
// for each, the band that went on to the next and, under it, what fell away.
function Drawing(props: { stages: Stage[] }) {
  const { stages } = props;
  const first = stages[0]?.n ?? 0;
  const last = stages[stages.length - 1];
  const step = SIEVE_WIDTH / Math.max(1, stages.length);
  return (
    <svg
      viewBox={`0 0 ${String(SIEVE_WIDTH)} ${String(SIEVE_HEIGHT)}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={`Today's lines narrowing from ${count(first)} read to ${count(last?.n ?? 0)} ${last?.n === 1 ? "alert" : "alerts"}`}
    >
      {stages.map((stage, at) => {
        const x = at * step;
        const tall = sieveHeight(stage.n, first);
        const after = stages[at + 1];
        // Never more than came in, whatever the counts say.
        const on =
          after === undefined ? 0 : Math.min(tall, sieveHeight(after.n, first));
        const ends = after === undefined;
        return (
          <g key={stage.key}>
            {!ends && on > 0 && (
              <path
                class="flow"
                d={`M${String(x + 6)} 0H${String(x + step)}V${String(on)}H${String(x + 6)}Z`}
              />
            )}
            {!ends && tall > on && (
              <path
                class="gone"
                d={`M${String(x + 6)} ${String(on)}V${String(tall)}C${String(x + step * 0.42)} ${String(tall)} ${String(x + step * 0.5)} ${String(on)} ${String(x + step * 0.86)} ${String(on)}Z`}
              />
            )}
            <rect
              // Amber says an alert went out, so a day without one has none.
              class={ends && stage.n > 0 ? "last" : "node"}
              x={String(x)}
              y="0"
              width="6"
              height={String(Math.max(tall, ends ? 3 : 0))}
              rx="1.5"
            />
          </g>
        );
      })}
    </svg>
  );
}

// The month's spend against its cap, in money where a money cap is set and in
// tokens where only a token cap is.
function Month(props: { spend: SpendBody }) {
  const { spend } = props;
  const spent = costText(spend.spent_usd, spend.spent_known);
  const cap = spend.cap_usd === null ? null : Number(spend.cap_usd);
  if (cap !== null && cap > 0) {
    const share = Math.min(100, (Number(spend.spent_usd) / cap) * 100);
    return (
      <span>
        This month <b>{spent}</b> of a {usd(spend.cap_usd ?? "")} cap
        <Gauge share={share} />
      </span>
    );
  }
  if (spend.token_cap !== null && spend.token_cap > 0) {
    const share = Math.min(100, (spend.tokens / spend.token_cap) * 100);
    return (
      <span>
        This month <b>{count(spend.tokens)}</b> of {count(spend.token_cap)}{" "}
        tokens
        <Gauge share={share} />
      </span>
    );
  }
  return (
    <span>
      This month <b>{spent}</b>, with{" "}
      <Link href="/settings/spending">no cap</Link> set.
    </span>
  );
}

// Decorative: the sentence before it gives both figures.
function Gauge(props: { share: number }) {
  return (
    <span class="gauge" aria-hidden="true">
      <i style={{ width: `${String(Math.round(props.share))}%` }} />
    </span>
  );
}

function ModelNote(props: { status: ModelStatus }) {
  const link = modelFix(props.status);
  return (
    <span class="model-off">
      {props.status.sentence}
      {link !== null && (
        <>
          {" "}
          <Link href={link.href}>{link.name}</Link>
        </>
      )}
    </span>
  );
}

export function Sieve(props: {
  stages: Stage[];
  pipeline: Pipeline;
  model: ModelStatus;
  spend: SpendBody | null;
  // The month's spend is still being read, and its place is held.
  spendReading?: boolean;
}) {
  const { pipeline, model } = props;
  const unused = model.state !== "on" && model.sentence !== null;
  return (
    <div class="sieve">
      <Drawing stages={props.stages} />
      <div class="parts">
        {props.stages.map((stage) => (
          <Link key={stage.key} class="part" href={stage.href}>
            <b>{count(stage.n)}</b>
            <span>{stage.name}</span>
            <small>{stage.fell}</small>
          </Link>
        ))}
      </div>
      <div class="cost">
        <span>
          The model cost{" "}
          <b>{costText(pipeline.model_cost_usd, pipeline.model_cost_known)}</b>{" "}
          today.
        </span>
        {props.spend !== null ? (
          <Month spend={props.spend} />
        ) : (
          props.spendReading === true && (
            <span class="held-shape held-month" aria-hidden="true" />
          )
        )}
        {unused ? (
          <ModelNote status={model} />
        ) : (
          <span>
            {pipeline.triaged > 0
              ? "Only the new patterns left your network, redacted first."
              : "Nothing left your network today."}
          </span>
        )}
      </div>
    </div>
  );
}
