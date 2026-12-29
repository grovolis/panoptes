import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { messageOf, Seg } from "../ui";
import { Failed, Head, Panel, Reading, Table } from "./parts";

export type SourceNoise = {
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

type Period = "7" | "30" | "90";

const PERIODS: [Period, string][] = [
  ["7", "7 days"],
  ["30", "30 days"],
  ["90", "90 days"],
];

const COLUMNS: [keyof SourceNoise, string][] = [
  ["raised", "Raised"],
  ["alerted", "Alerted"],
  ["muted", "Muted"],
  ["ignored", "Ignored"],
  ["pinned_down", "Pinned down"],
  ["resolved_untouched", "Resolved untouched"],
];

function sum(sources: SourceNoise[], key: keyof SourceNoise): number {
  return sources.reduce((total, source) => total + (source[key] as number), 0);
}

function list(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words.at(-1) ?? ""}`;
}

// The page's heading sentence: what Panoptes raised and alerted on in the
// period, and what the owner did with it.
export function noiseSentence(sources: SourceNoise[], days: number): string {
  const raised = sum(sources, "raised");
  const period = `In the last ${String(days)} days`;
  if (raised === 0) return `${period} it raised nothing.`;
  const did = [
    ["muted", "muted"],
    ["ignored", "ignored"],
    ["pinned_down", "pinned down"],
  ] as const;
  const acted = did.flatMap(([key, word]) => {
    const n = sum(sources, key);
    return n > 0 ? [`${word} ${count(n)}`] : [];
  });
  const untouched = sum(sources, "resolved_untouched");
  const owner =
    acted.length === 0 ? "You quietened none" : `You ${list(acted)}`;
  return `${period} it raised ${plural(raised, "issue")} and alerted on ${count(sum(sources, "alerted"))}. ${owner}, and ${count(untouched)} resolved without you.`;
}

// What each host raised in a period and how the owner settled it, which is
// what tells whether Panoptes has been too loud.
export function NoiseTable() {
  const [days, setDays] = useState<Period>("30");
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    // A slower answer to an earlier choice must not replace the later one.
    let current = true;
    setShown({ kind: "loading" });
    api<{ sources: SourceNoise[] }>(
      "GET",
      `/api/diagnostics/noise?days=${days}`,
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
  }, [days, asked]);

  return (
    <>
      <Head
        title="Noise"
        note={
          <>
            Issues first seen in the period, and what became of them. Resolved
            untouched means resolved with no action from you.
          </>
        }
      >
        <Seg label="Period" value={days} options={PERIODS} onChange={setDays} />
      </Head>
      <Panel>
        {shown.kind === "loading" && <Reading>Reading the figures.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              setAsked((n) => n + 1);
            }}
          />
        )}
        {shown.kind === "shown" &&
          (shown.sources.length === 0 ? (
            <p class="tu-note">No host is watched yet.</p>
          ) : (
            <Table label="Noise">
              <thead>
                <tr>
                  <th scope="col">Host</th>
                  {COLUMNS.map(([key, label]) => (
                    <th key={key} scope="col" class="tu-num">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shown.sources.map((source) => (
                  <tr key={source.source_id}>
                    <th scope="row">{source.name}</th>
                    {COLUMNS.map(([key]) => (
                      <td key={key} class="tu-num">
                        {count(source[key] as number)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </Table>
          ))}
      </Panel>
    </>
  );
}
