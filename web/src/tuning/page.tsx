import { useEffect, useRef, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { type Place, SidePages } from "../side";
import { useTitle } from "../ui";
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
import { Watches } from "./watches";
import {
  type Counts,
  DAYS,
  GROUPS,
  NOISE,
  summaryPath,
  TABS,
  type TabName,
} from "./tabs";

// The width under which the list would leave the tables and the suggestions'
// evidence too little room.
const NARROW = "(max-width: 1180px)";

type Summary = { counts: Counts; today: Today };

// Everything that shapes what Panoptes tells the owner, in three groups beside
// the part shown: what there is to review, how loud things are, and what it
// has been told or has found out.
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

  function counted(tab: (typeof TABS)[TabName]): Place {
    const { href, label, of } = tab;
    if (of === "suggestions" && open !== null) {
      return { href, label, count: open };
    }
    return summary === null || of === undefined
      ? { href, label }
      : { href, label, count: summary.counts[of] };
  }

  const groups = GROUPS.map((name) => ({
    name,
    places: Object.values(TABS)
      .filter((tab) => tab.group === name)
      .map(counted),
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
      <div class="tuning-split">
        <SidePages
          label="Tuning"
          groups={groups}
          current={href}
          narrow={NARROW}
        />
        <div class="tuning-main">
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
          {props.tab === "watches" && <Watches onChanged={changed} />}
          {props.tab === "rules" && (
            <IgnoreRules today={summary?.today ?? null} onChanged={changed} />
          )}
          {props.tab === "severity" && <Severity onChanged={changed} />}
          {props.tab === "quiet-hours" && <QuietHours onChanged={changed} />}
          {props.tab === "routines" && <Routines />}
          {props.tab === "dependencies" && <Dependencies onChanged={changed} />}
          {props.tab === "learning" && <Learning />}
        </div>
      </div>
    </div>
  );
}
