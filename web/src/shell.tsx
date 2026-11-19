import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, fetchHealth } from "./api";
import { every } from "./format";
import { CloseIcon, MenuIcon } from "./icons";
import { Link } from "./router";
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

function Brand() {
  return <div class="brand">Panoptes</div>;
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
                <span class="needs-count">{String(props.needs)}</span>{" "}
                <span class="sr">
                  {props.needs === 1 ? "needs attention" : "need attention"}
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
      <Navigation current={props.current} needs={props.needs} onGo={go} />
      <HubFoot foot={props.foot} element="div" />
    </div>
  );
}

export function Shell(props: {
  current: Section | null;
  needs?: number;
  children: ComponentChildren;
}) {
  const foot = useFoot();
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLButtonElement>(null);

  return (
    <div class="shell">
      <header class="topbar">
        <Brand />
        <Navigation current={props.current} needs={props.needs} />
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
          needs={props.needs}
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
