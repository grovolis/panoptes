import { useEffect, useState } from "preact/hooks";

import { api } from "./api";
import { sourceLabel } from "./format";

// A source as the pickers name it, with its streams.
export type PickerSource = {
  id: number;
  name: string;
  kind: string;
  enabled: boolean;
  // When Panoptes first read the host, null until it has.
  first_read_ms: number | null;
  streams: { id: number; name: string; gone: boolean }[];
};

// A change of `version` reads them again, as after the owner changed an issue.
export function useSources(version = 0): PickerSource[] | null {
  const [sources, setSources] = useState<PickerSource[] | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<{ sources: PickerSource[] }>(
      "GET",
      "/api/sources/streams",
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
// source too, as a picker that shows only the chosen option needs. A stream
// whose container is gone is not offered: nothing set for it would ever apply.
export function StreamOptions(props: {
  sources: PickerSource[];
  on?: boolean;
}) {
  return (
    <>
      {props.sources
        .map((s) => ({ ...s, streams: s.streams.filter((t) => !t.gone) }))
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
