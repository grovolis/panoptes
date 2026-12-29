import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, sourceLabel } from "../format";
import { Select } from "../fields";
import { ErrorAlert, messageOf } from "../ui";
import { Scroll } from "./parts";

type SourceNoise = {
  source_id: number;
  name: string;
  kind: string;
  raised: number;
  alerted: number;
  muted: number;
  ignored: number;
  pinned_down: number;
  resolved_untouched: number;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; sources: SourceNoise[] };

const PERIODS = [7, 30, 90];

const COLUMNS: [keyof SourceNoise, string][] = [
  ["raised", "Raised"],
  ["alerted", "Alerted"],
  ["muted", "Muted"],
  ["ignored", "Ignored"],
  ["pinned_down", "Pinned down"],
  ["resolved_untouched", "Resolved untouched"],
];

// What each host raised in a period and how the owner settled it, which is
// what tells the owner whether the setting has been too loud.
export function NoiseFigures() {
  const [days, setDays] = useState(30);
  const [shown, setShown] = useState<Shown>({ kind: "loading" });

  useEffect(() => {
    // A slower answer to an earlier choice must not replace the later one.
    let current = true;
    setShown({ kind: "loading" });
    api<{ sources: SourceNoise[] }>(
      "GET",
      `/api/diagnostics/noise?days=${String(days)}`,
    ).then(
      (body) => {
        if (current) setShown({ kind: "shown", sources: body.sources });
      },
      (caught: unknown) => {
        if (current) setShown({ kind: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      current = false;
    };
  }, [days]);

  return (
    <div class="set-stack">
      <div class="set-noise">
        <p class="set-words">
          Issues first seen in the period, and what became of them. Resolved
          untouched means resolved with no action from you.
        </p>
        <Select
          aria-label="Period"
          value={String(days)}
          onChange={(event) => {
            setDays(Number(event.currentTarget.value));
          }}
        >
          {PERIODS.map((p) => (
            <option key={p} value={String(p)}>{`${String(p)} days`}</option>
          ))}
        </Select>
      </div>
      {shown.kind === "loading" && (
        <p role="status" class="set-note">
          Reading the figures.
        </p>
      )}
      {shown.kind === "failed" && <ErrorAlert message={shown.message} />}
      {shown.kind === "shown" &&
        (shown.sources.length === 0 ? (
          <p class="set-empty">No host is watched yet.</p>
        ) : (
          <Scroll label="Noise, a table">
            <table class="set-table set-wide" aria-label="Noise">
              <thead>
                <tr>
                  <th scope="col">Host</th>
                  {COLUMNS.map(([key, label]) => (
                    <th key={key} scope="col" class="set-num">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shown.sources.map((source) => (
                  <tr key={source.source_id}>
                    <td>{sourceLabel(source.kind, source.name)}</td>
                    {COLUMNS.map(([key]) => (
                      <td key={key} class="set-num">
                        {count(source[key] as number)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </Scroll>
        ))}
    </div>
  );
}
