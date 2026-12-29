import { costText, count, usd } from "../format";
import { CheckIcon } from "../icons";
import { modelFix, type ModelStatus } from "../model-status";
import { Link } from "../router";
import { Chip } from "../ui";
import {
  type Pipeline,
  SIEVE_HEIGHT,
  SIEVE_WIDTH,
  sieveHeight,
  type SpendBody,
  type Stage,
} from "./model";

// How far each side of a column's edge the band takes to narrow.
const BEND = 22;

// The stages as one band that narrows from the lines read to the alerts sent,
// a step at the edge of each column under it.
function Drawing(props: { stages: Stage[] }) {
  const { stages } = props;
  const first = stages[0]?.n ?? 0;
  const last = stages[stages.length - 1];
  const step = SIEVE_WIDTH / Math.max(1, stages.length);
  // Never taller than the stage before, whatever the counts say.
  let least = SIEVE_HEIGHT;
  const tall = stages.map((stage) => {
    least = Math.min(least, sieveHeight(stage.n, first));
    return least.toFixed(1);
  });
  // Along the top, then back along the foot from the last stage to the first.
  const steps = tall.slice(1).map((height, at) => {
    const edge = (at + 1) * step;
    const before = tall[at] ?? height;
    return `H${String(edge + BEND)}C${String(edge)} ${height} ${String(edge)} ${before} ${String(edge - BEND)} ${before}`;
  });
  return (
    <svg
      viewBox={`0 0 ${String(SIEVE_WIDTH)} ${String(SIEVE_HEIGHT)}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={`Today's lines narrowing from ${count(first)} read to ${count(last?.n ?? 0)} ${last?.n === 1 ? "alert" : "alerts"}`}
    >
      <path
        d={`M0 0H${String(SIEVE_WIDTH)}V${tall[tall.length - 1] ?? "0"}${steps.reverse().join("")}H0Z`}
      />
    </svg>
  );
}

// The month's spend against its cap, in money where a money cap is set and in
// tokens where only a token cap is.
function Month(props: { spend: SpendBody }) {
  const { spend } = props;
  const spent = costText(spend.spent_usd, spend.spent_known);
  if (spend.cap_usd !== null && Number(spend.cap_usd) > 0) {
    return (
      <span>
        This month <b>{spent}</b> of a {usd(spend.cap_usd)} cap
      </span>
    );
  }
  if (spend.token_cap !== null && spend.token_cap > 0) {
    return (
      <span>
        This month <b>{count(spend.tokens)}</b> of {count(spend.token_cap)}{" "}
        tokens
      </span>
    );
  }
  return (
    <span>
      This month <b>{spent}</b>, with{" "}
      <Link href="/settings/spending">no cap</Link> set
    </span>
  );
}

function ModelNote(props: { status: ModelStatus }) {
  const link = modelFix(props.status);
  return (
    <span>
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
    <>
      <div class="inset sieve">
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
      </div>
      <div class="cost">
        <Chip>
          <span>
            The model cost{" "}
            <b>
              {costText(pipeline.model_cost_usd, pipeline.model_cost_known)}
            </b>{" "}
            today
          </span>
        </Chip>
        {props.spend !== null ? (
          <Chip>
            <Month spend={props.spend} />
          </Chip>
        ) : (
          props.spendReading === true && (
            <span class="held-shape held-month" aria-hidden="true" />
          )
        )}
        {unused ? (
          <Chip>
            <ModelNote status={model} />
          </Chip>
        ) : (
          <Chip tone="green">
            <CheckIcon />
            {pipeline.triaged > 0
              ? "Only the new patterns left your network, redacted first"
              : "Nothing left your network today"}
          </Chip>
        )}
      </div>
    </>
  );
}
