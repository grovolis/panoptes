import type { ComponentChildren, JSX } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, fetchHealth } from "./api";
import { EYE } from "./brand";
import { clock, everyWords } from "./format";
import {
  HostsIcon,
  IssuesIcon,
  LogsIcon,
  SearchIcon,
  SettingsIcon,
  TimelineIcon,
  TodayIcon,
  TuningIcon,
} from "./icons";
import { JumpBox } from "./jump";
import { useMedia } from "./media";
import { Link, usePath } from "./router";
import {
  isReading,
  nextReadLabel,
  ringProgress,
  type RunTiming,
  useNow,
} from "./run";
import { faviconHref, NeedsContext, setBadge } from "./tab";
import { State } from "./ui";

export type Section =
  "today" | "issues" | "timeline" | "hosts" | "logs" | "tuning" | "settings";

type Item = {
  section: Section;
  href: string;
  label: string;
  icon: () => JSX.Element;
};

const PAGES: Item[] = [
  { section: "today", href: "/", label: "Today", icon: TodayIcon },
  { section: "issues", href: "/issues", label: "Issues", icon: IssuesIcon },
  {
    section: "timeline",
    href: "/timeline",
    label: "Timeline",
    icon: TimelineIcon,
  },
  { section: "hosts", href: "/hosts", label: "Hosts", icon: HostsIcon },
  { section: "logs", href: "/logs", label: "Logs", icon: LogsIcon },
  { section: "tuning", href: "/tuning", label: "Tuning", icon: TuningIcon },
  {
    section: "settings",
    href: "/settings",
    label: "Settings",
    icon: SettingsIcon,
  },
];

// A phone's bar has room for five: the logs are reached from a host, a
// service or an issue, and the timeline from Today, a host or a service.
const BAR = PAGES.filter(
  (item) => item.section !== "logs" && item.section !== "timeline",
);

// The width under which the bar stands in for the sidebar. The stylesheet
// has the same figure, for the page's own measures.
const PHONE = "(max-width: 820px)";

// The sidebar's mark is the kit's whole eye. Its disc turns amber while
// something needs the owner, as the tab's icon does.
function Brand(props: { needs: boolean }) {
  return (
    <Link
      class={props.needs ? "brand needs" : "brand"}
      href="/"
      aria-label="Panoptes, Today"
    >
      <svg
        class="brand-mark"
        viewBox="4 29 192 142"
        aria-hidden="true"
        focusable="false"
      >
        <path d={EYE} fill="currentColor" />
        <circle class="disc" cx="100" cy="100" r="17.5" />
      </svg>
      <span class="word">Panoptes</span>
    </Link>
  );
}

type Foot = { version?: string; interval?: number; degraded?: boolean };

// When the hub reads next, in words beside a ring that fills as the interval
// goes, then how often it reads and when it last did. The ring carries the
// same thing for the eye and is hidden from a screen reader, and nothing here
// is announced, since the words change each second. With no read to count
// down to, only how often the hub reads is said. A phone's top bar, `brief`,
// has room for the first line only, and says how often in fewer words.
function NextRead(props: {
  run: RunTiming | undefined;
  foot: Foot;
  brief?: boolean;
}) {
  const now = useNow(props.run);
  const run = props.run ?? null;
  const label = nextReadLabel(run, now);
  const interval = run?.intervalS ?? props.foot.interval;
  const brief = props.brief === true;
  if (label === null) {
    if (interval === undefined) return null;
    return (
      <div class="next-read idle">
        <span>
          {brief ? "Every" : "Reads every"} {everyWords(interval)}
        </span>
      </div>
    );
  }
  const progress = ringProgress(run, now);
  const last =
    run === null || run.lastMs === null ? null : clock(run.lastMs, now);
  const often = [
    interval === undefined ? null : `every ${everyWords(interval)}`,
    last === null ? null : `last at ${last}`,
  ]
    .filter((part) => part !== null)
    .join(", ");
  return (
    <div class={isReading(run, now) ? "next-read reading" : "next-read"}>
      <svg viewBox="0 0 28 28" aria-hidden="true" focusable="false">
        <circle class="track" cx="14" cy="14" r="10" />
        <circle
          class="run"
          cx="14"
          cy="14"
          r="10"
          pathLength="100"
          stroke-dasharray="100"
          stroke-dashoffset={(100 * (1 - progress)).toFixed(2)}
        />
      </svg>
      <span>
        <b>{label}</b>
      </span>
      {often !== "" && !brief && (
        <span>{often.charAt(0).toUpperCase() + often.slice(1)}</span>
      )}
    </div>
  );
}

// Read once for the frame, which stays mounted from page to page. Either half
// may be missing, and the frame then leaves it out rather than guess.
function useFoot(): Foot {
  const [foot, setFoot] = useState<Foot>({});
  useEffect(() => {
    let live = true;
    fetchHealth().then(
      (health) => {
        if (live) {
          setFoot((was) => ({
            ...was,
            version: health.version,
            degraded: health.checks.database !== "ok",
          }));
        }
      },
      () => undefined,
    );
    api<{ values: Record<string, number> }>(
      "GET",
      "/api/settings/pipeline",
    ).then(
      (pipeline) => {
        const interval = pipeline.values.interval_seconds;
        if (live && interval !== undefined) {
          setFoot((was) => ({ ...was, interval }));
        }
      },
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, []);
  return foot;
}

// The count is followed by what it counts, for a screen reader only.
function Count(props: { n: number | undefined; hot: boolean; of: string[] }) {
  if (props.n === undefined || props.n <= 0) return null;
  return (
    <>
      {" "}
      <span class={props.hot ? "n hot" : "n"}>{String(props.n)}</span>{" "}
      <span class="sr">{props.of[props.n === 1 ? 0 : 1]}</span>
    </>
  );
}

function Navigation(props: {
  current: Section | null;
  needs: number | undefined;
  suggestions: number | undefined;
}) {
  return (
    <nav class="nav" aria-label="Pages">
      {PAGES.flatMap((item) => [
        // A rule sets Settings apart from the pages above it.
        item.section === "settings" ? <hr key="rule" /> : null,
        <Link
          key={item.href}
          href={item.href}
          aria-current={item.section === props.current ? "page" : undefined}
        >
          <item.icon />
          {item.label}
          {item.section === "issues" && (
            <Count n={props.needs} hot of={["needs you", "need you"]} />
          )}
          {item.section === "tuning" && (
            <Count
              n={props.suggestions}
              hot={false}
              of={["suggestion", "suggestions"]}
            />
          )}
        </Link>,
      ])}
    </nav>
  );
}

function TabBar(props: { current: Section | null }) {
  return (
    <nav class="tabbar" aria-label="Pages">
      {BAR.map((item) => (
        <Link
          key={item.href}
          href={item.href}
          aria-current={item.section === props.current ? "page" : undefined}
        >
          <item.icon />
          {item.label}
        </Link>
      ))}
    </nav>
  );
}

// The hub's version, and its database when the hub cannot read it: kept
// quiet, in the sidebar's foot and, where there is no sidebar, under the
// page.
function HubLine(props: { foot: Foot; under?: boolean }) {
  const { foot } = props;
  if (foot.version === undefined) return null;
  const Tag = props.under === true ? "footer" : "p";
  return (
    <Tag class={props.under === true ? "hub-line hub-foot" : "hub-line"}>
      <span>Hub {foot.version}</span>
      {foot.degraded === true && (
        <State kind="needs">Database unavailable</State>
      )}
    </Tag>
  );
}

function isMac(): boolean {
  return /Mac|iPhone|iPad/.test(navigator.userAgent);
}

// The box that jumps, opened by its button or by Command K (Control K off a
// Mac) from anywhere, and closed by the same key. Closed, the focus goes back
// to where it was.
function useJump(): { open: boolean; show: () => void; hide: () => void } {
  const [open, setOpen] = useState(false);
  // What the key's listener, set once, reads.
  const shown = useRef(false);
  shown.current = open;
  const from = useRef<Element | null>(null);
  const path = usePath();

  function show() {
    from.current = document.activeElement;
    setOpen(true);
  }

  function hide() {
    setOpen(false);
    if (from.current instanceof HTMLElement) from.current.focus();
    from.current = null;
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (
        event.key.toLowerCase() !== "k" ||
        !(event.metaKey || event.ctrlKey) ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      // Otherwise the browser's own key, for its address bar or a link.
      event.preventDefault();
      if (shown.current) hide();
      else show();
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  // A page that changes under the box, as the back button changes it, is
  // what the owner asked for.
  useEffect(() => {
    setOpen(false);
  }, [path]);

  return { open, show, hide };
}

// The tab's icons are the page's own links in index.html: the SVG, and the
// .ico beside it for browsers that read no SVG. An SVG link is made when a
// page has none. Both go back to the plain icon when the frame leaves, so that
// the sign-in page never keeps the attention one.
const SVG_ICON = 'link[rel="icon"][type="image/svg+xml"]';
const ICO_ICON = 'link[rel="icon"][sizes="48x48"]';

function setIcons(needs: number) {
  document.head
    .querySelector<HTMLLinkElement>(SVG_ICON)
    ?.setAttribute("href", faviconHref(needs));
  document.head
    .querySelector<HTMLLinkElement>(ICO_ICON)
    ?.setAttribute("href", faviconHref(needs, "ico"));
  setBadge(needs);
}

function useFavicon(needs: number) {
  useEffect(() => {
    if (document.head.querySelector(SVG_ICON) === null) {
      const link = document.createElement("link");
      link.rel = "icon";
      link.type = "image/svg+xml";
      document.head.appendChild(link);
    }
    setIcons(needs);
  }, [needs]);

  useEffect(
    () => () => {
      setIcons(0);
    },
    [],
  );
}

export function Shell(props: {
  current: Section | null;
  needs?: number;
  suggestions?: number | undefined;
  run?: RunTiming | undefined;
  children: ComponentChildren;
}) {
  const foot = useFoot();
  const jump = useJump();
  // One of the two is rendered, not both with one hidden, so that the pages
  // are named once to a screen reader and to a search of the page.
  const phone = useMedia(PHONE);
  useFavicon(props.needs ?? 0);
  const mac = isMac();

  return (
    <NeedsContext.Provider value={props.needs}>
      <div class="frame">
        {!phone && (
          <header class="sidebar">
            <Brand needs={(props.needs ?? 0) > 0} />
            <button
              type="button"
              class="jump"
              aria-haspopup="dialog"
              aria-expanded={jump.open}
              aria-keyshortcuts={mac ? "Meta+K" : "Control+K"}
              onClick={jump.show}
            >
              <SearchIcon />
              Jump to…
              <kbd aria-hidden="true">{mac ? "⌘K" : "Ctrl K"}</kbd>
            </button>
            <Navigation
              current={props.current}
              needs={props.needs}
              suggestions={props.suggestions}
            />
            <NextRead run={props.run} foot={foot} />
            <HubLine foot={foot} />
          </header>
        )}
        {phone && (
          <header class="masthead">
            <Brand needs={(props.needs ?? 0) > 0} />
            <NextRead run={props.run} foot={foot} brief />
            <button
              type="button"
              class="masthead-jump"
              aria-haspopup="dialog"
              aria-expanded={jump.open}
              aria-label="Jump to a page, host, service or issue"
              onClick={jump.show}
            >
              <SearchIcon />
            </button>
          </header>
        )}
        <main class="main" id="main">
          {props.children}
          {phone && <HubLine foot={foot} under />}
        </main>
        {phone && <TabBar current={props.current} />}
      </div>
      {jump.open && <JumpBox onClose={jump.hide} />}
    </NeedsContext.Provider>
  );
}
