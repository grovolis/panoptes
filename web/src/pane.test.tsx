import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { Pane } from "./pane";
import style from "./style.css?raw";
import { State } from "./ui";

const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");

// Every block that opens with this media query, joined.
function withinMedia(media: string): string {
  return css
    .split(`@media ${media} {`)
    .slice(1)
    .map((rest) => rest.slice(0, rest.indexOf("} }") + 1))
    .join(" ");
}

function renderPane(onClose: () => void = () => undefined) {
  return render(
    <Pane
      label="The chosen issue"
      title="Disk nearly full"
      state={<State kind="needs">New</State>}
      head={<p>db-1. First seen at 19:10.</p>}
      onClose={onClose}
    >
      <section>
        <h3>Activity</h3>
      </section>
    </Pane>,
  );
}

// Whether the pane lies over the page, as it does under 1180 px.
function stubOver(over: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: over && query === "(max-width: 1180px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
}

test("the pane is a named region: a head with the state, Close and the title, then the body", () => {
  renderPane();
  const pane = screen.getByRole("complementary", { name: "The chosen issue" });
  expect(pane).toHaveClass("pane");
  expect([...pane.children].map((c) => c.className)).toEqual(["top", "body"]);
  const head = pane.querySelector("header.top") as HTMLElement;
  expect(within(head).getByText("New")).toHaveClass("state", "s-needs");
  expect(
    within(head).getByRole("heading", { level: 2, name: "Disk nearly full" }),
  ).toHaveClass("title");
  expect(within(head).getByText("db-1. First seen at 19:10.")).toBeVisible();
  // The state and Close share the first line, the state first.
  const bar = head.querySelector(".pane-bar");
  expect(bar?.firstElementChild).toHaveClass("state");
  expect(bar?.lastElementChild).toBe(
    within(head).getByRole("button", { name: "Close" }),
  );
  const body = pane.querySelector(".body") as HTMLElement;
  expect(
    within(body).getByRole("heading", { level: 3, name: "Activity" }),
  ).toBeInTheDocument();
});

test("Close is a button that names its key without reading it out", () => {
  const onClose = vi.fn();
  renderPane(onClose);
  const close = screen.getByRole("button", { name: "Close" });
  expect(close).toHaveAttribute("type", "button");
  expect(close).toHaveAttribute("aria-keyshortcuts", "Escape");
  expect(close.querySelector(".key")).toHaveTextContent("Esc");
  expect(close.querySelector(".key")).toHaveAttribute("aria-hidden", "true");
  fireEvent.click(close);
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("Escape closes the pane, from wherever the focus is", () => {
  const onClose = vi.fn();
  renderPane(onClose);
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
  fireEvent.keyDown(screen.getByRole("button", { name: "Close" }), {
    key: "Escape",
  });
  expect(onClose).toHaveBeenCalledTimes(2);
  fireEvent.keyDown(document.body, { key: "Enter" });
  expect(onClose).toHaveBeenCalledTimes(2);
});

test("Escape is left to whatever took it first, and to an open dialog", () => {
  const onClose = vi.fn();
  render(
    <>
      <Pane label="The chosen issue" title="Disk nearly full" onClose={onClose}>
        <input
          aria-label="Reason"
          onKeyDown={(event) => {
            // A menu or a field that closes or clears itself on Escape.
            if (event.key === "Escape") event.preventDefault();
          }}
        />
      </Pane>
      <div role="dialog" aria-modal="true" aria-label="Jump to" hidden />
    </>,
  );
  fireEvent.keyDown(screen.getByLabelText("Reason"), { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
  // The box that jumps is open over the pane, and Escape is its own.
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
});

test("Escape closes nothing once the pane is gone", async () => {
  const onClose = vi.fn();
  const view = renderPane(onClose);
  await act(() => {
    view.unmount();
  });
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
});

test("beside the list the pane leaves the focus where it was", () => {
  stubOver(false);
  const list = document.createElement("button");
  document.body.appendChild(list);
  list.focus();
  renderPane();
  expect(document.activeElement).toBe(list);
  list.remove();
});

test("lying over the page the pane takes the focus, so that the keyboard is in what is shown", () => {
  stubOver(true);
  renderPane();
  const pane = screen.getByRole("complementary", { name: "The chosen issue" });
  expect(pane).toHaveAttribute("tabindex", "-1");
  expect(document.activeElement).toBe(pane);
});

test("the pane's head stays in view while its body scrolls within the pane", () => {
  expect(css).toMatch(/\.pane \{[^}]*overflow: auto;/);
  expect(css).toMatch(
    /\.pane > header\.top \{[^}]*position: sticky;[^}]*top: 0;[^}]*background: var\(--bg\);/,
  );
  expect(css).toMatch(
    /\.page\.split \{[^}]*grid-template-columns: minmax\(0, 1fr\) 500px;[^}]*grid-template-rows: minmax\(0, 1fr\);[^}]*height: 100vh;/,
  );
  expect(css).toMatch(/\.page\.split > \.list \{[^}]*overflow: auto;/);
});

test("under 1180 px the pane lies over the list, and on a phone over the whole screen", () => {
  const narrow = withinMedia("(max-width: 1180px)");
  expect(narrow).toMatch(
    /\.page\.split \{ grid-template-columns: minmax\(0, 1fr\); grid-template-rows: auto; height: auto; \}/,
  );
  expect(narrow).toMatch(
    /\.page\.split > \.pane \{[^}]*position: fixed;[^}]*inset: 0 0 0 auto;[^}]*width: min\(520px, 100vw\);/,
  );
  const phone = withinMedia("(max-width: 820px)");
  expect(phone).toMatch(/\.page\.split > \.pane \{[^}]*width: 100vw;/);
  // Above the phone's bar, which it covers.
  const z = (text: string, selector: string) =>
    Number(
      new RegExp(`${selector} \\{[^}]*z-index: (\\d+);`).exec(text)?.[1] ?? NaN,
    );
  expect(z(narrow, "\\.page\\.split > \\.pane")).toBeGreaterThan(
    z(phone, "\\.tabbar"),
  );
});

test("Close is a 44 px target on a touch screen", () => {
  expect(withinMedia("(pointer: coarse)")).toMatch(
    /\.pane \.close \{ min-height: 44px; \}/,
  );
});

test("the pane takes the focus without a ring of its own, and the first Tab from it lands on Close, which draws one", () => {
  stubOver(true);
  renderPane();
  const pane = screen.getByRole("complementary", { name: "The chosen issue" });
  expect(document.activeElement).toBe(pane);
  // A container that holds the focus only so that the keyboard starts in it.
  expect(css).toMatch(/\.pane:focus \{ outline: none; \}/);
  expect(css.match(/\.pane:focus \{/g)).toHaveLength(1);
  const tabbable = pane.querySelectorAll(
    "a[href], button, input, select, textarea, [tabindex]:not([tabindex='-1'])",
  );
  expect(tabbable[0]).toBe(screen.getByRole("button", { name: /Close/ }));
  // Close keeps the ring every control draws.
  expect(css).not.toMatch(/\.close[^{}]*\{[^}]*outline/);
  expect(css).toMatch(/:focus-visible \{ outline: 2px solid var\(--focus\);/);
});

test("under a forced palette the pane keeps a ring inside its edge, where the colours would not otherwise say where the focus went", () => {
  expect(withinMedia("(forced-colors: active)")).toMatch(
    /\.pane:focus-visible \{ outline: 2px solid Highlight; outline-offset: -2px; \}/,
  );
});

test("a body that holds something else is laid out anew, and the pane stays", () => {
  const pane = (holds: string) => (
    <Pane
      label="The chosen issue"
      title="Disk"
      holds={holds}
      onClose={() => undefined}
    >
      <p>{holds}</p>
    </Pane>
  );
  const view = render(pane("waiting"));
  const aside = screen.getByRole("complementary");
  const body = aside.querySelector(".body");
  view.rerender(pane("drawn"));
  expect(screen.getByRole("complementary")).toBe(aside);
  expect(aside.querySelector(".body")).not.toBe(body);
});

test("on a phone the hub's line is not laid out under a pane that covers the page", () => {
  expect(withinMedia("(max-width: 820px)")).toContain(
    ":root:has(.page.split > .pane) .hub-foot { display: none; }",
  );
});
