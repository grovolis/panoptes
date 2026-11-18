import { useId } from "preact/hooks";

import { costText, count } from "../format";
import { ModelLine, type ModelStatus } from "../model-status";
import type { DashboardBody } from "./dashboard";

const MIDDLE = 40;
const THICKEST = 36;
const COLUMN = 200;
const FLAT = 140;
const PULL = 30;

const LEFT_THE_HUB = "Filtered on the hub. Nothing in grey left your network.";

// A log scale, so that a day's millions of lines and its two alerts share a
// band; nothing still draws a hairline.
export function halfThickness(value: number, largest: number): number {
  const v = Math.max(0, value);
  if (!(largest > 0)) return 1;
  const share = Math.log10(v + 1) / Math.log10(largest + 1);
  const half = THICKEST * share;
  return Number.isFinite(half) ? Math.max(1, Math.min(THICKEST, half)) : 1;
}

function n(value: number): string {
  return String(Number(value.toFixed(2)));
}

// Each stage holds its thickness for most of its column, then eases into the
// next; the last stage runs flat to the end.
export function bandPath(values: number[]): string {
  const largest = Math.max(0, ...values);
  const halves = values.map((v) => halfThickness(v, largest));
  const top = halves.map((h) => n(MIDDLE - h));
  const bottom = halves.map((h) => n(MIDDLE + h));
  const last = values.length - 1;
  const parts = [`M0,${top[0] ?? n(MIDDLE - 1)}`];
  for (let i = 1; i <= last; i += 1) {
    const x = COLUMN * i;
    parts.push(
      `H${n(x - COLUMN + FLAT)}`,
      `C${n(x - PULL)},${top[i - 1] ?? ""} ${n(x - PULL)},${top[i] ?? ""} ${n(x)},${top[i] ?? ""}`,
    );
  }
  parts.push(
    `H${n(COLUMN * values.length)}`,
    `V${bottom[last] ?? n(MIDDLE + 1)}`,
  );
  for (let i = last; i >= 1; i -= 1) {
    const x = COLUMN * i;
    parts.push(
      `H${n(x)}`,
      `C${n(x - PULL)},${bottom[i] ?? ""} ${n(x - PULL)},${bottom[i - 1] ?? ""} ${n(x - COLUMN + FLAT)},${bottom[i - 1] ?? ""}`,
    );
  }
  parts.push("H0", "Z");
  return parts.join(" ");
}

type Stage = { label: string; value: number; lit: boolean; cost?: string };

export function Funnel(props: {
  pipeline: DashboardBody["pipeline"];
  model: ModelStatus;
}) {
  const p = props.pipeline;
  const clip = useId();
  // The model's stages are lit once it is used, or has been today; a digest
  // item or an alert alone comes from rules and templates.
  const lit = props.model.state === "on" || p.triaged > 0;
  const stages: Stage[] = [
    { label: "Log lines read", value: p.events_read, lit: false },
    { label: "Warnings or errors", value: p.candidates, lit: false },
    { label: "Distinct patterns", value: p.patterns, lit: false },
    {
      label: "Sent to the model",
      value: p.triaged,
      lit,
      cost: costText(p.model_cost_usd, p.model_cost_known),
    },
    { label: "For the digest", value: p.digest_items, lit },
    { label: "Alerts sent", value: p.alerts, lit },
  ];
  const path = bandPath(stages.map((s) => s.value));
  const label =
    "Since midnight: " +
    stages.map((s) => `${count(s.value)} ${s.label.toLowerCase()}`).join(", ") +
    ".";
  const unused = props.model.state !== "on" && props.model.sentence !== null;
  const known = p.known_or_ignored;
  return (
    <section
      class="funnel"
      aria-label="Since midnight, from log lines to alerts"
    >
      <ol class="stages">
        {stages.map((stage) => (
          <li key={stage.label} class={stage.lit ? "stage lit" : "stage"}>
            <span class="v">
              {count(stage.value)}
              {stage.cost !== undefined && <small> {stage.cost}</small>}
            </span>
            <span class="l">{stage.label}</span>
          </li>
        ))}
      </ol>
      <svg
        viewBox="0 0 1200 80"
        preserveAspectRatio="none"
        role="img"
        aria-label={label}
      >
        {lit && (
          <defs>
            <clipPath id={clip}>
              <rect x="600" y="0" width="600" height="80" />
            </clipPath>
          </defs>
        )}
        <path class="band" d={path} />
        {lit && <path class="band-lit" clip-path={`url(#${clip})`} d={path} />}
      </svg>
      <div class="cap">
        {unused ? <ModelLine status={props.model} /> : <p>{LEFT_THE_HUB}</p>}
        <p>
          {`${count(known)} ${known === 1 ? "pattern was" : "patterns were"} already known or ignored.`}
        </p>
      </div>
    </section>
  );
}
