import { useEffect, useState } from "preact/hooks";

import { api } from "./api";
import { count, sourceLabel } from "./format";
import { ErrorAlert, Select, messageOf } from "./ui";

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

// What each source raised in a period and how the owner settled it, which is
// what tells the owner whether the setting has been too loud.
export function NoiseTable() {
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
    <div class="noise">
      <div class="body noise-head">
        <p class="muted">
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
        <p role="status" class="muted body">
          Reading the figures.
        </p>
      )}
      {shown.kind === "failed" && (
        <div class="body">
          <ErrorAlert message={shown.message} />
        </div>
      )}
      {shown.kind === "shown" &&
        (shown.sources.length === 0 ? (
          <p class="empty">No source is watched yet.</p>
        ) : (
          <table class="noise-table stack-sm" aria-label="Noise">
            <thead>
              <tr>
                <th scope="col">Source</th>
                {COLUMNS.map(([key, label]) => (
                  <th key={key} scope="col" class="num">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.sources.map((source) => (
                <tr key={source.source_id}>
                  <td class="kind">{sourceLabel(source.kind, source.name)}</td>
                  {COLUMNS.map(([key, label]) => (
                    <td key={key} class="num" data-label={label}>
                      {count(source[key] as number)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        ))}
    </div>
  );
}
