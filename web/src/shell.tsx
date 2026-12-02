import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, fetchHealth } from "./api";
import { every } from "./format";
import { CloseIcon, MenuIcon } from "./icons";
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
];

// The four bars of the brand kit's small mark. Its centre is the read ring
// instead of the kit's disc, so that the one mark shows both the brand and
// how far it is to the next read.
const BARS =
  "M65 27H135C143.28 27 150 33.72 150 42C150 50.28 143.28 57 135 57H65C56.72 57 50 50.28 50 42C50 33.72 56.72 27 65 27ZM65 143H135C143.28 143 150 149.72 150 158C150 166.28 143.28 173 135 173H65C56.72 173 50 166.28 50 158C50 149.72 56.72 143 65 143ZM21 85H37C45.28 85 52 91.72 52 100C52 108.28 45.28 115 37 115H21C12.72 115 6 108.28 6 100C6 91.72 12.72 85 21 85ZM163 85H179C187.28 85 194 91.72 194 100C194 108.28 187.28 115 179 115H163C154.72 115 148 108.28 148 100C148 91.72 154.72 85 163 85Z";

function Brand(props: {
  needs?: number | undefined;
  run?: RunTiming | undefined;
  // Only where there is an Overview to go to: not before sign-in or setup.
  home?: boolean;
}) {
  const now = useNow(props.run);
  const run = props.run ?? null;
  const progress = ringProgress(run, now);
  const classes = ["brand"];
  if (props.needs !== undefined && props.needs > 0) classes.push("attention");
  if (isReading(run, now)) classes.push("reading");
  const inner = (
    <>
      <svg
        class="brand-mark"
        viewBox="6 27 188 146"
        aria-hidden="true"
        focusable="false"
      >
        <path d={BARS} fill="currentColor" />
        <g transform="rotate(-90 100 100)">
          <circle
            class="track"
            cx="100"
            cy="100"
            r="21"
            fill="none"
            stroke-width="11"
          />
          <circle
            class="run"
            cx="100"
            cy="100"
            r="21"
            fill="none"
            stroke-width="11"
            pathLength="100"
            stroke-dasharray="100"
            stroke-dashoffset={(100 * (1 - progress)).toFixed(2)}
          />
        </g>
      </svg>
      <span class="word">Panoptes</span>
    </>
  );
  if (props.home === true) {
    return (
      <Link class={classes.join(" ")} href="/" aria-label="Panoptes, Overview">
        {inner}
      </Link>
    );
  }
  return <div class={classes.join(" ")}>{inner}</div>;
}

// Said in words beside the bar; the ring carries the same thing for the eye
// and is hidden from a screen reader, so that nothing announces each second.
function ReadLabel(props: { run: RunTiming | undefined }) {
  const now = useNow(props.run);
  const label = nextReadLabel(props.run ?? null, now);
  if (label === null) return null;
  return <span class="read-label">{label}</span>;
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
  onGo?: () => void;
}) {
  return (
    <nav aria-label="Main">
      {MAIN.map((item) => (
        <Link
          key={item.href}
          href={item.href}
          aria-current={item.section === props.current ? "page" : undefined}
          onClick={props.onGo}
        >
          {item.label}
          {item.section === "issues" &&
            props.needs !== undefined &&
            props.needs > 0 && (
              <>
                {" "}
                <span class="tag needs-count">{String(props.needs)}</span>{" "}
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
                <span class="tag">{String(props.suggestions)}</span>{" "}
                <span class="sr">
                  {props.suggestions === 1 ? "suggestion" : "suggestions"}
                </span>
              </>
            )}
        </Link>
      ))}
      <SettingsLink current={props.current} onGo={props.onGo} />
    </nav>
  );
}

function SettingsLink(props: { current: Section | null; onGo?: () => void }) {
  return (
    <Link
      class="settings-link"
      href="/settings"
      aria-current={props.current === "settings" ? "page" : undefined}
      onClick={props.onGo}
    >
      Settings
    </Link>
  );
}

// The shell's own foot is a footer; the menu sheet repeats it as a plain block.
function HubFoot(props: { foot: Foot; element: "footer" | "div" }) {
  const { foot } = props;
  if (foot.version === undefined && foot.interval === undefined) return null;
  const Tag = props.element;
  return (
    <Tag class="hub">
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
    </Tag>
  );
}

function focusable(root: HTMLElement): HTMLElement[] {
  return Array.from(
    root.querySelectorAll<HTMLElement>("a[href], button, input, select"),
  );
}

function Sheet(props: {
  current: Section | null;
  needs: number | undefined;
  suggestions: number | undefined;
  run: RunTiming | undefined;
  foot: Foot;
  onClose: (returnFocus: boolean) => void;
}) {
  const sheet = useRef<HTMLDivElement>(null);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    close.current?.focus();
    // Once the bar's own links show, the sheet is hidden, so an open one would
    // hold the focus somewhere unseen.
    if (typeof window.matchMedia !== "function") return;
    const wide = window.matchMedia("(min-width: 820px)");
    const onChange = () => {
      if (wide.matches) props.onClose(false);
    };
    wide.addEventListener("change", onChange);
    return () => {
      wide.removeEventListener("change", onChange);
    };
  }, []);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      props.onClose(true);
      return;
    }
    if (event.key !== "Tab" || sheet.current === null) return;
    const items = focusable(sheet.current);
    const first = items[0];
    const last = items[items.length - 1];
    if (first === undefined || last === undefined) return;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function go() {
    props.onClose(false);
  }

  return (
    <div
      ref={sheet}
      id="menu-sheet"
      class="sheet"
      role="dialog"
      aria-modal="true"
      aria-label="Menu"
      onKeyDown={onKeyDown}
    >
      <div class="sheet-head">
        <Brand needs={props.needs} run={props.run} />
        <button
          ref={close}
          type="button"
          class="menu-button"
          onClick={() => {
            props.onClose(true);
          }}
        >
          <CloseIcon />
          Close
        </button>
      </div>
      <Navigation
        current={props.current}
        needs={props.needs}
        suggestions={props.suggestions}
        onGo={go}
      />
      <HubFoot foot={props.foot} element="div" />
    </div>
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
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLButtonElement>(null);
  useFavicon(props.needs ?? 0);

  return (
    <NeedsContext.Provider value={props.needs}>
      <div class="shell">
        <header class="topbar">
          <div class="topbar-in">
            <Brand needs={props.needs} run={props.run} home />
            <Navigation
              current={props.current}
              needs={props.needs}
              suggestions={props.suggestions}
            />
            <ReadLabel run={props.run} />
            <button
              ref={menu}
              type="button"
              class="menu-button"
              aria-expanded={open ? "true" : "false"}
              aria-controls="menu-sheet"
              onClick={() => {
                setOpen(true);
              }}
            >
              <MenuIcon />
              Menu
            </button>
          </div>
        </header>
        {open && (
          <Sheet
            current={props.current}
            needs={props.needs}
            suggestions={props.suggestions}
            run={props.run}
            foot={foot}
            onClose={(returnFocus) => {
              setOpen(false);
              if (returnFocus) menu.current?.focus();
            }}
          />
        )}
        <main class="page">{props.children}</main>
        <HubFoot foot={foot} element="footer" />
      </div>
    </NeedsContext.Provider>
  );
}

// The pages outside the shell (sign-in, setup, a hub that cannot answer):
// the top bar alone, with an optional word at its right.
export function Bare(props: { label?: string; children: ComponentChildren }) {
  return (
    <>
      <header class="topbar bare">
        <div class="topbar-in">
          <Brand />
          {props.label !== undefined && (
            <span class="topbar-label">{props.label}</span>
          )}
        </div>
      </header>
      {props.children}
    </>
  );
}
