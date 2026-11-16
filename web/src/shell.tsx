import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, fetchHealth } from "./api";
import { every } from "./format";
import { CloseIcon, MenuIcon } from "./icons";
import { Link } from "./router";

export type Section =
  | "dashboard"
  | "issues"
  | "logs"
  | "digests"
  | "rules"
  | "learning"
  | "settings";

type Item = { section: Section; href: string; label: string };

const MAIN: Item[] = [
  { section: "dashboard", href: "/", label: "Dashboard" },
  { section: "issues", href: "/issues", label: "Issues" },
  { section: "logs", href: "/logs", label: "Logs" },
  { section: "digests", href: "/digests", label: "Digests" },
];

const CONFIGURE: Item[] = [
  { section: "rules", href: "/ignore-rules", label: "Ignore rules" },
  { section: "learning", href: "/learning", label: "Learning" },
  { section: "settings", href: "/settings", label: "Settings" },
];

function Brand() {
  return (
    <div class="brand">
      <span class="glyph" aria-hidden="true">
        P
      </span>
      Panoptes
    </div>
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
  issueCount: number | undefined;
  onGo?: () => void;
}) {
  function links(items: Item[]) {
    return items.map((item) => (
      <Link
        key={item.href}
        href={item.href}
        aria-current={item.section === props.current ? "page" : undefined}
        onClick={props.onGo}
      >
        {item.label}
        {item.section === "issues" &&
          props.issueCount !== undefined &&
          props.issueCount > 0 && (
            <span class="count">{String(props.issueCount)}</span>
          )}
      </Link>
    ));
  }
  return (
    <>
      <nav aria-label="Main">{links(MAIN)}</nav>
      <div>
        <p class="group-label" aria-hidden="true">
          Configure
        </p>
        <nav aria-label="Configure">{links(CONFIGURE)}</nav>
      </div>
    </>
  );
}

function HubFoot({ foot }: { foot: Foot }) {
  if (foot.version === undefined && foot.interval === undefined) return null;
  return (
    <div class="hub">
      {foot.version !== undefined && (
        <span>
          Hub <b>{foot.version}</b>
        </span>
      )}
      {foot.degraded === true && (
        <span class="hub-problem">Database unavailable</span>
      )}
      {foot.interval !== undefined && (
        <span>
          Interval <b>{every(foot.interval)}</b>
        </span>
      )}
    </div>
  );
}

function focusable(root: HTMLElement): HTMLElement[] {
  return Array.from(
    root.querySelectorAll<HTMLElement>("a[href], button, input, select"),
  );
}

function Sheet(props: {
  current: Section | null;
  issueCount: number | undefined;
  foot: Foot;
  onClose: (returnFocus: boolean) => void;
}) {
  const sheet = useRef<HTMLDivElement>(null);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    close.current?.focus();
    // At desktop width the sheet is hidden and the sidebar shown, so an open
    // sheet would hold the focus somewhere unseen.
    if (typeof window.matchMedia !== "function") return;
    const wide = window.matchMedia("(min-width: 1024px)");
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
        <Brand />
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
        issueCount={props.issueCount}
        onGo={() => {
          props.onClose(false);
        }}
      />
      <HubFoot foot={props.foot} />
    </div>
  );
}

export function Shell(props: {
  current: Section | null;
  issueCount?: number;
  children: ComponentChildren;
}) {
  const foot = useFoot();
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLButtonElement>(null);

  return (
    <div class="shell">
      <aside class="side" aria-label="Panoptes">
        <Brand />
        <Navigation current={props.current} issueCount={props.issueCount} />
        <HubFoot foot={foot} />
      </aside>
      <div class="shell-main">
        <header class="topbar">
          <Brand />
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
        </header>
        {open && (
          <Sheet
            current={props.current}
            issueCount={props.issueCount}
            foot={foot}
            onClose={(returnFocus) => {
              setOpen(false);
              if (returnFocus) menu.current?.focus();
            }}
          />
        )}
        <main class="page">{props.children}</main>
      </div>
    </div>
  );
}

// The pages outside the shell (sign-in, setup, a hub that cannot answer):
// the top bar alone, with an optional word at its right.
export function Bare(props: { label?: string; children: ComponentChildren }) {
  return (
    <>
      <header class="topbar bare">
        <Brand />
        {props.label !== undefined && (
          <span class="topbar-label">{props.label}</span>
        )}
      </header>
      {props.children}
    </>
  );
}
