import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";

import { api, fetchHealth } from "./api";
import { EYE } from "./brand";
import { every } from "./format";
import { Link } from "./router";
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
  | "overview"
  | "issues"
  | "hosts"
  | "logs"
  | "digests"
  | "rules"
  | "learning"
  | "settings";

type Item = { section: Section; href: string; label: string };

const MAIN: Item[] = [
  { section: "overview", href: "/", label: "Overview" },
  { section: "issues", href: "/issues", label: "Issues" },
  { section: "hosts", href: "/hosts", label: "Hosts" },
  { section: "logs", href: "/logs", label: "Logs" },
  { section: "digests", href: "/digests", label: "Digests" },
  { section: "rules", href: "/ignore-rules", label: "Rules" },
  { section: "learning", href: "/learning", label: "Learning" },
  { section: "settings", href: "/settings", label: "Settings" },
];

// The four bars of the brand kit's small mark, which the bare bar of setup
// keeps, with a still track where the kit's disc is.
const BARS =
  "M65 27H135C143.28 27 150 33.72 150 42C150 50.28 143.28 57 135 57H65C56.72 57 50 50.28 50 42C50 33.72 56.72 27 65 27ZM65 143H135C143.28 143 150 149.72 150 158C150 166.28 143.28 173 135 173H65C56.72 173 50 166.28 50 158C50 149.72 56.72 143 65 143ZM21 85H37C45.28 85 52 91.72 52 100C52 108.28 45.28 115 37 115H21C12.72 115 6 108.28 6 100C6 91.72 12.72 85 21 85ZM163 85H179C187.28 85 194 91.72 194 100C194 108.28 187.28 115 179 115H163C154.72 115 148 108.28 148 100C148 91.72 154.72 85 163 85Z";

const DISC =
  "M100 82.5C109.66 82.5 117.5 90.34 117.5 100C117.5 109.66 109.66 117.5 100 117.5C90.34 117.5 82.5 109.66 82.5 100C82.5 90.34 90.34 82.5 100 82.5Z";

// The sidebar's mark is the kit's whole eye, disc and all: the read ring is
// drawn in the foot beside the time, as the reference has it, since a ring at
// the eye's centre showed as a hollow there.
function RailBrand() {
  return (
    <Link class="brand" href="/" aria-label="Panoptes, Overview">
      <svg
        class="brand-mark"
        viewBox="4 29 192 142"
        aria-hidden="true"
        focusable="false"
      >
        <path d={EYE} fill="currentColor" />
        <path d={DISC} fill="currentColor" />
      </svg>
      <span class="word">Panoptes</span>
    </Link>
  );
}

function BareBrand() {
  return (
    <div class="brand">
      <svg
        class="brand-mark"
        viewBox="6 27 188 146"
        aria-hidden="true"
        focusable="false"
      >
        <path d={BARS} fill="currentColor" />
        <circle
          class="track"
          cx="100"
          cy="100"
          r="21"
          fill="none"
          stroke-width="11"
        />
      </svg>
      <span class="word">Panoptes</span>
    </div>
  );
}

// Said in words beside its own ring; the rings carry the same thing for the
// eye and are hidden from a screen reader, so that nothing announces each
// second.
function NextRead(props: { run: RunTiming | undefined }) {
  const now = useNow(props.run);
  const run = props.run ?? null;
  const label = nextReadLabel(run, now);
  if (label === null) return null;
  const progress = ringProgress(run, now);
  return (
    <p class={isReading(run, now) ? "next-read reading" : "next-read"}>
      <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <circle class="track" cx="10" cy="10" r="7" />
        <circle
          class="run"
          cx="10"
          cy="10"
          r="7"
          pathLength="100"
          stroke-dasharray="100"
          stroke-dashoffset={(100 * (1 - progress)).toFixed(2)}
        />
      </svg>
      <span>{label}</span>
    </p>
  );
}

type Foot = { version?: string; interval?: number; degraded?: boolean };

// Read once for the shell, which stays mounted from page to page. Either half
// may be missing, and the foot then leaves it out rather than guess.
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

function Navigation(props: {
  current: Section | null;
  needs: number | undefined;
  suggestions: number | undefined;
}) {
  return (
    <nav class="rail-nav" aria-label="Main">
      {MAIN.map((item) => (
        <Link
          key={item.href}
          href={item.href}
          aria-current={item.section === props.current ? "page" : undefined}
        >
          {item.label}
          {item.section === "issues" &&
            props.needs !== undefined &&
            props.needs > 0 && (
              <>
                {" "}
                <span class="nav-count needs-count">
                  {String(props.needs)}
                </span>{" "}
                <span class="sr">
                  {props.needs === 1 ? "needs you" : "need you"}
                </span>
              </>
            )}
          {item.section === "learning" &&
            props.suggestions !== undefined &&
            props.suggestions > 0 && (
              <>
                {" "}
                <span class="nav-count calm">
                  {String(props.suggestions)}
                </span>{" "}
                <span class="sr">
                  {props.suggestions === 1 ? "suggestion" : "suggestions"}
                </span>
              </>
            )}
        </Link>
      ))}
    </nav>
  );
}

function HubFoot(props: { foot: Foot }) {
  const { foot } = props;
  if (foot.version === undefined && foot.interval === undefined) return null;
  return (
    <footer class="hub">
      {foot.version !== undefined && (
        <span>
          Hub <b>{foot.version}</b>
        </span>
      )}
      {foot.degraded === true && <State mark="new">Database unavailable</State>}
      {foot.interval !== undefined && (
        <span>
          Interval <b>{every(foot.interval)}</b>
        </span>
      )}
    </footer>
  );
}

// The tab's icons are the page's own links in index.html: the SVG, and the
// .ico beside it for browsers that read no SVG. An SVG link is made when a
// page has none. Both go back to the plain icon when the shell leaves, so that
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
  useFavicon(props.needs ?? 0);

  return (
    <NeedsContext.Provider value={props.needs}>
      <div class="shell">
        <header class="rail">
          <RailBrand />
          <Navigation
            current={props.current}
            needs={props.needs}
            suggestions={props.suggestions}
          />
          <div class="rail-foot">
            <NextRead run={props.run} />
          </div>
        </header>
        <div class="frame">
          <main class="page">{props.children}</main>
          <HubFoot foot={foot} />
        </div>
      </div>
    </NeedsContext.Provider>
  );
}

// The pages outside the shell (sign-in, setup, a hub that cannot answer):
// the brand alone in a bar, with an optional word at its right.
export function Bare(props: { label?: string; children: ComponentChildren }) {
  return (
    <>
      <header class="bare-bar">
        <div class="bare-bar-in">
          <BareBrand />
          {props.label !== undefined && (
            <span class="bare-label">{props.label}</span>
          )}
        </div>
      </header>
      {props.children}
    </>
  );
}
