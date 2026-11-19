import { costText, count } from "../format";
import { ModelLine, type ModelStatus } from "../model-status";
import type { DashboardBody } from "./dashboard";

const LEFT_THE_HUB =
  "Filtered on the hub. Nothing above the line left your network.";

// How far the bars fill apart, so that the day reads down the page.
const STEP_MS = 70;
const FLOOR = 1.5;

// A log scale, so that a day's millions of lines and its two alerts share a
// track; nothing still shows a sliver.
function share(value: number, largest: number): number {
  const v = Math.max(0, value);
  const whole = Math.log10(largest + 1);
  const part = whole > 0 ? (Math.log10(v + 1) / whole) * 100 : 0;
  if (!Number.isFinite(part)) return FLOOR;
  return Math.round(Math.max(FLOOR, Math.min(100, part)) * 100) / 100;
}

type Stage = { label: string; value: number; out: boolean; cost?: string };

export function Funnel(props: {
  pipeline: DashboardBody["pipeline"];
  model: ModelStatus;
}) {
  const p = props.pipeline;
  const stages: Stage[] = [
    { label: "Log lines read", value: p.events_read, out: false },
    { label: "Warnings or errors", value: p.candidates, out: false },
    { label: "Distinct patterns", value: p.patterns, out: false },
    {
      label: "Sent to the model",
      value: p.triaged,
      out: true,
      cost: costText(p.model_cost_usd, p.model_cost_known),
    },
    { label: "For the digest", value: p.digest_items, out: true },
    { label: "Alerts sent", value: p.alerts, out: true },
  ];
  const largest = Math.max(0, ...stages.map((s) => s.value));
  // The line takes a place of its own, so that the fill reaches the model's
  // stages a beat after the last of the ones kept on the hub.
  const places = stages.map((_, index) => (index < 3 ? index : index + 1));
  const unused = props.model.state !== "on" && props.model.sentence !== null;
  const known = p.known_or_ignored;
  return (
    <section
      class="funnel surface"
      aria-label="Since midnight, from log lines to alerts"
    >
      <header>
        <h2>Today</h2>
        <span class="aside">Since midnight</span>
      </header>
      <ol class="stages">
        {stages.flatMap((stage, index) => {
          const row = (
            <li key={stage.label} class={stage.out ? "stage out" : "stage"}>
              <span class="top">
                <span class="l">{stage.label}</span>
                <b class="v">
                  {count(stage.value)}
                  {stage.cost !== undefined && <small> {stage.cost}</small>}
                </b>
              </span>
              <span class="track" aria-hidden="true">
                <i
                  style={{
                    width: `${String(share(stage.value, largest))}%`,
                    animationDelay: `${String((places[index] ?? index) * STEP_MS)}ms`,
                  }}
                />
              </span>
            </li>
          );
          return index === 3
            ? [
                // Read as a sentence between the stages, not as a seventh.
                <li key="line" class="boundary" role="presentation">
                  Below this line, sent off your network
                </li>,
                row,
              ]
            : [row];
        })}
      </ol>
      <div class="cap">
        {unused ? <ModelLine status={props.model} /> : <p>{LEFT_THE_HUB}</p>}
        <p>
          {`${count(known)} ${known === 1 ? "pattern" : "patterns"} repeated an issue already recorded or matched an ignore rule.`}
        </p>
      </div>
    </section>
  );
}
