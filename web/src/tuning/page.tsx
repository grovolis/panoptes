import { useEffect, useRef, useState } from "preact/hooks";

import { midnight } from "../format";
import { kept, readKept } from "../kept";
import { type Tab, Tabs, useTitle } from "../ui";
import { Dependencies } from "./dependencies";
import { Facts } from "./facts";
import { Learning } from "./learning";
import { noiseSentence, type SourceNoise } from "./noise";
import { QuietHours } from "./quiet-hours";
import { useLive } from "./read";
import { Routines } from "./routines";
import { IgnoreRules, type Today } from "./rules";
import { Severity } from "./severity";
import { Suggestions } from "./suggestions";

export type TabName =
  | "suggestions"
  | "facts"
  | "rules"
  | "severity"
  | "quiet-hours"
  | "routines"
  | "dependencies"
  | "learning";

type Counts = {
  suggestions: number;
  facts: number;
  rules: number;
  severity: number;
  quiet_hours: number;
  routines: number;
};

type Summary = { counts: Counts; today: Today };

// The tabs in their order, each with its address and the count it carries,
// if it carries one.
const TABS: Record<
  TabName,
  { label: string; href: string; of?: keyof Counts }
> = {
  suggestions: { label: "Suggestions", href: "/tuning", of: "suggestions" },
  facts: { label: "Facts", href: "/tuning/facts", of: "facts" },
  rules: { label: "Ignore rules", href: "/tuning/rules", of: "rules" },
  severity: { label: "Severity", href: "/tuning/severity", of: "severity" },
  "quiet-hours": {
    label: "Quiet hours",
    href: "/tuning/quiet-hours",
    of: "quiet_hours",
  },
  routines: { label: "Routines", href: "/tuning/routines", of: "routines" },
  dependencies: { label: "Dependencies", href: "/tuning/dependencies" },
  learning: { label: "Learning", href: "/tuning/learning" },
};

export function isTab(name: string): name is TabName {
  return Object.hasOwn(TABS, name);
}

// The days the heading's sentence looks back over.
const DAYS = 30;
const NOISE = `/api/diagnostics/noise?days=${String(DAYS)}`;

function summaryPath(): string {
  return `/api/tuning?day_start_ms=${String(midnight(Date.now()))}`;
}

// What the page reads first on its default tab, the suggestions.
export function tuningFirstReads(): string[] {
  return [summaryPath(), NOISE, "/api/suggestions"];
}

// Everything that shapes what Panoptes tells the owner, as tabs of one page:
// what it suggests, what it has been told, what is ignored, pinned and held,
// the routines it knows and each host's first days.
export function Tuning(props: {
  tab: TabName;
  onSuggestions?: (open: number) => void;
}) {
  // What this session last read, until this visit's reads land.
  const [summary, setSummary] = useState<Summary | null>(
    () => kept<Summary>(summaryPath()) ?? null,
  );
  const [noise, setNoise] = useState<SourceNoise[] | null>(
    () => kept<{ sources: SourceNoise[] }>(NOISE)?.sources ?? null,
  );
  // The open suggestions as their own list counts them, which is newer than
  // the page's count while that list is shown.
  const [open, setOpen] = useState<number | null>(null);
  // Counts the changes made on the page, each of which may have moved a count.
  const [changes, setChanges] = useState(0);
  const tick = useLive();
  const tell = useRef(props.onSuggestions);
  tell.current = props.onSuggestions;
  const tabNow = useRef(props.tab);
  tabNow.current = props.tab;
  const { label, href } = TABS[props.tab];
  useTitle(props.tab === "suggestions" ? "Tuning" : `${label} · Tuning`);

  useEffect(() => {
    const controller = new AbortController();
    readKept<Summary>(summaryPath(), controller.signal).then(
      (body) => {
        setSummary(body);
        if (tabNow.current !== "suggestions") {
          tell.current?.(body.counts.suggestions);
        }
      },
      // A failed read keeps the counts that were shown.
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [tick, changes]);

  useEffect(() => {
    const controller = new AbortController();
    readKept<{ sources: SourceNoise[] }>(NOISE, controller.signal).then(
      (body) => {
        setNoise(body.sources);
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [tick]);

  function changed() {
    setChanges((n) => n + 1);
  }

  useEffect(() => {
    if (props.tab !== "suggestions") setOpen(null);
  }, [props.tab]);

  const tabs: Tab[] = Object.values(TABS).map((tab) => ({
    href: tab.href,
    label: tab.label,
    ...(tab.of === "suggestions" && open !== null
      ? { count: open }
      : summary === null || tab.of === undefined
        ? {}
        : { count: summary.counts[tab.of] }),
  }));

  return (
    // One box in the frame's page, so that the page's own spacing holds.
    <div class="tuning-page">
      <div class="tuning-head">
        <h1>Tuning</h1>
        <p>
          Everything that shapes what Panoptes tells you, in one place.
          {noise !== null && ` ${noiseSentence(noise, DAYS)}`}
        </p>
      </div>
      <Tabs label="Tuning" tabs={tabs} current={href} />
      {props.tab === "suggestions" && (
        <Suggestions
          onChanged={changed}
          onCount={(now) => {
            setOpen(now);
            props.onSuggestions?.(now);
          }}
        />
      )}
      {props.tab === "facts" && <Facts onChanged={changed} />}
      {props.tab === "rules" && (
        <IgnoreRules today={summary?.today ?? null} onChanged={changed} />
      )}
      {props.tab === "severity" && <Severity onChanged={changed} />}
      {props.tab === "quiet-hours" && <QuietHours onChanged={changed} />}
      {props.tab === "routines" && <Routines />}
      {props.tab === "dependencies" && <Dependencies onChanged={changed} />}
      {props.tab === "learning" && <Learning />}
    </div>
  );
}
