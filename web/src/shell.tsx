import type { ComponentChildren, JSX } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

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
  ringProgress,
  type RunTiming,
  timeToRead,
  useNow,
} from "./run";
import { faviconHref, NeedsContext, setBadge } from "./tab";
import { Chip, RoundButton, State } from "./ui";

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
];

const SETTINGS: Item = {
  section: "settings",
  href: "/settings",
  label: "Settings",
  icon: SettingsIcon,
};

// A phone's bar has room for five: the logs are reached from a host, a
// service or an issue, and the timeline from Today, a host or a service.
const BAR = [...PAGES, SETTINGS].filter(
  (item) => item.section !== "logs" && item.section !== "timeline",
);

// The width under which the pages are in a bar along the bottom. The
// stylesheet has the same figure, for the page's own measures.
const PHONE = "(max-width: 820px)";

// As the window narrows, words give way before the bar would wrap: first the
// next read's, then those of every page but the current one. They stay for a
// screen reader.
const NARROW = "(max-width: 1180px)";
const ICONS = "(max-width: 1000px)";

// The bar's mark is the kit's whole eye. Its disc turns amber while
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

const READING = "Reading your hosts";

// When the hub reads next, beside a ring that fills as the interval goes. The
// ring carries the same thing for the eye and is hidden from a screen reader,
// and nothing here is announced, since the time changes each second. How often
// the hub reads, when it last did and its version are in the tip, and in the
// link's description for whoever does not see one. The link leads to the hub's
// status, which says more of all three; its name is the count, so the
// description also says where it goes. With no read to count down to, only
// how often the hub reads is said.
function NextRead(props: { run: RunTiming | undefined; foot: Foot }) {
  const id = useId();
  const narrow = useMedia(NARROW);
  const now = useNow(props.run);
  const run = props.run ?? null;
  const reading = isReading(run, now);
  const left = timeToRead(run, now);
  const interval = run?.intervalS ?? props.foot.interval;
  const every = interval === undefined ? null : `Every ${everyWords(interval)}`;
  const hub =
    props.foot.version === undefined ? null : `Hub ${props.foot.version}`;
  const counting = reading || left !== null;
  if (!counting && every === null) return null;
  // The last read is told only beside a count down to the next: a time long
  // past due says nothing of when the hub reads now.
  const last =
    !counting || run === null || run.lastMs === null
      ? null
      : `${every === null ? "Last" : "last"} at ${clock(run.lastMs, now)}`;
  const often = [every, last].filter((part) => part !== null).join(", ");
  // A narrow window clips the words, so the tip says them too.
  const tip = [reading ? READING : null, often, hub]
    .filter((part) => part !== null && part !== "")
    .map((part) => `${String(part)}.`)
    .join(" ");
  return (
    <div
      class={`next-read${reading ? " reading" : counting ? "" : " idle"}`}
      data-tip={tip === "" ? undefined : tip}
    >
      <Chip href={SETTINGS.href} describedBy={id}>
        {counting ? (
          <>
            <svg
              class="icon"
              viewBox="0 0 20 20"
              aria-hidden="true"
              focusable="false"
            >
              <circle class="track" cx="10" cy="10" r="7.5" />
              <circle
                class="run"
                cx="10"
                cy="10"
                r="7.5"
                pathLength="100"
                stroke-dasharray="100"
                stroke-dashoffset={(100 * (1 - ringProgress(run, now))).toFixed(
                  2,
                )}
              />
            </svg>
            <span class={narrow ? "sr" : undefined}>
              {reading ? READING : "Next read in"}
            </span>{" "}
            {left !== null && <b>{left}</b>}
          </>
        ) : (
          every
        )}
      </Chip>
      <span hidden id={id}>
        {[tip, "Opens the hub's status."].filter(Boolean).join(" ")}
      </span>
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

type Counts = { needs: number | undefined; suggestions: number | undefined };

// What a page's count is of, in words, since the figure alone says nothing to
// a screen reader. Nothing at nought.
function countOf(
  section: Section,
  counts: Counts,
): { n: number; of: string } | null {
  const { needs = 0, suggestions = 0 } = counts;
  if (section === "issues" && needs > 0) {
    return { n: needs, of: needs === 1 ? "needs you" : "need you" };
  }
  if (section === "tuning" && suggestions > 0) {
    return {
      n: suggestions,
      of: suggestions === 1 ? "suggestion" : "suggestions",
    };
  }
  return null;
}

function Navigation(props: { current: Section | null } & Counts) {
  const icons = useMedia(ICONS);
  return (
    <nav class="pillnav" aria-label="Pages">
      {PAGES.map((item) => {
        const count = countOf(item.section, props);
        const alone = icons && item.section !== props.current;
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={item.section === props.current ? "page" : undefined}
            data-tip={alone ? item.label : undefined}
            aria-label={
              count === null
                ? undefined
                : `${item.label} ${String(count.n)} ${count.of}`
            }
          >
            <item.icon />
            <span class={alone ? "sr" : undefined}>{item.label}</span>
            {count !== null && (
              <span class={item.section === "issues" ? "n hot" : "n"}>
                {count.n}
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}

// The current page is its icon and its word, the others their icon alone. The
// dot on Issues repeats what the tab's title counts, and is told to a screen
// reader as the link's description.
function TabBar(props: { current: Section | null; needs: number }) {
  const id = useId();
  const count = countOf("issues", { ...props, suggestions: 0 });
  return (
    <nav class="tabbar glass" aria-label="Pages">
      {BAR.map((item) => {
        const dot = item.section === "issues" && count !== null;
        return item.section === props.current ? (
          <Link key={item.href} href={item.href} aria-current="page">
            <item.icon />
            {item.label}
          </Link>
        ) : (
          <Link
            key={item.href}
            href={item.href}
            aria-label={item.label}
            aria-describedby={dot ? id : undefined}
          >
            <item.icon />
            {dot && <span class="dot" />}
          </Link>
        );
      })}
      {count !== null && (
        <span hidden id={id}>
          {count.n} {count.of}
        </span>
      )}
    </nav>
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
  const needs = props.needs ?? 0;
  useFavicon(needs);

  return (
    <NeedsContext.Provider value={props.needs}>
      <div class="frame">
        <header class="masthead">
          <Brand needs={needs > 0} />
          {!phone && (
            <Navigation
              current={props.current}
              needs={props.needs}
              suggestions={props.suggestions}
            />
          )}
          <div class="masthead-end">
            <NextRead run={props.run} foot={foot} />
            <RoundButton
              label="Jump to a page, host, service or issue"
              keys={isMac() ? "Meta+K" : "Control+K"}
              dialogOpen={jump.open}
              onClick={jump.show}
            >
              <SearchIcon />
            </RoundButton>
            {!phone && (
              <Link
                class="round"
                href={SETTINGS.href}
                aria-label={SETTINGS.label}
                aria-current={
                  props.current === SETTINGS.section ? "page" : undefined
                }
              >
                <SETTINGS.icon />
              </Link>
            )}
          </div>
        </header>
        <main class="main" id="main">
          {props.children}
          {foot.degraded === true && (
            <footer class="hub-foot">
              <State kind="needs">Database unavailable</State>
            </footer>
          )}
        </main>
        {phone && <TabBar current={props.current} needs={needs} />}
      </div>
      {jump.open && <JumpBox onClose={jump.hide} />}
    </NeedsContext.Provider>
  );
}
