import { useEffect, useState } from "preact/hooks";

import { api } from "./api";
import type { SourceView } from "./dashboard/dashboard";
import { midnight, sourceLabel } from "./format";

// The dashboard is the one answer that lists every source with its streams.
// A change of `version` reads it again, as after the owner changed an issue.
export function useSources(version = 0): SourceView[] | null {
  const [sources, setSources] = useState<SourceView[] | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<{ sources: SourceView[] }>(
      "GET",
      `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setSources(body.sources);
      },
      () => {
        // A picker without its list still lets the page show what it can.
        if (!controller.signal.aborted) setSources([]);
      },
    );
    return () => {
      controller.abort();
    };
  }, [version]);
  return sources;
}

// The options of a stream picker, grouped by source; with `on`, each names its
// source too, as a picker that shows only the chosen option needs.
export function StreamOptions(props: { sources: SourceView[]; on?: boolean }) {
  return (
    <>
      {props.sources
        .filter((s) => s.streams.length > 0)
        .map((s) => (
          <optgroup key={s.id} label={sourceLabel(s.kind, s.name)}>
            {s.streams.map((stream) => (
              <option key={stream.id} value={String(stream.id)}>
                {props.on === true
                  ? `${stream.name} on ${s.name}`
                  : stream.name}
              </option>
            ))}
          </optgroup>
        ))}
    </>
  );
}
