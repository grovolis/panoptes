import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { Pane } from "./pane";
import style from "./style.css?raw";
import { ruleFor, rulesMatching } from "./test-helpers";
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
  // The state and the title at the left, Close at the right of the same row.
  const bar = head.querySelector(".pane-bar");
  expect(bar?.firstElementChild).toHaveClass("pane-name");
  expect(bar?.firstElementChild?.firstElementChild).toHaveClass("state");
  expect(bar?.lastElementChild).toBe(
    within(head).getByRole("button", { name: "Close" }),
  );
  const body = pane.querySelector(".body") as HTMLElement;
  expect(
    within(body).getByRole("heading", { level: 3, name: "Activity" }),
  ).toBeInTheDocument();
});

test("Close is a round button that names its key without reading it out", () => {
  const onClose = vi.fn();
  renderPane(onClose);
  const close = screen.getByRole("button", { name: "Close" });
  expect(close).toHaveAttribute("type", "button");
  expect(close).toHaveAttribute("aria-keyshortcuts", "Escape");
  expect(close).toHaveClass("round");
  fireEvent.click(close);
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("the pane folds only where the page gives it a way to", () => {
  renderPane();
  expect(screen.queryByRole("button", { name: "Fold the pane" })).toBeNull();
  cleanup();
  const onFold = vi.fn();
  render(
    <Pane
      label="The chosen issue"
      title="Disk nearly full"
      onFold={onFold}
      onClose={() => undefined}
    >
      <p>Body</p>
    </Pane>,
  );
  const fold = screen.getByRole("button", { name: "Fold the pane" });
  expect(fold).toHaveClass("round");
  fireEvent.click(fold);
  expect(onFold).toHaveBeenCalledTimes(1);
});

test("the pane's head starts with its emblem where it is given one", () => {
  const { container } = render(
    <Pane
      label="The chosen issue"
      title="Disk nearly full"
      emblem={<State kind="needs">New</State>}
      onClose={() => undefined}
    >
      <p>Body</p>
    </Pane>,
  );
  const first = container.querySelector(".pane-bar")?.firstElementChild;
  expect(first).toHaveClass("emblem");
  expect(first?.querySelector(".mark")).not.toBeNull();
  cleanup();
  renderPane();
  expect(document.querySelector(".emblem")).toBeNull();
});

test("the emblem takes the amber or the red of what it is of only where it is told to", () => {
  const pane = (tone?: "amber" | "red") => (
    <Pane
      label="The chosen issue"
      title="Disk nearly full"
      emblem={<State kind="needs" />}
      emblemTone={tone}
      onClose={() => undefined}
    >
      <p>Body</p>
    </Pane>
  );
  const view = render(pane("amber"));
  expect(view.container.querySelector(".emblem")).toHaveClass("amber");
  view.rerender(pane("red"));
  expect(view.container.querySelector(".emblem")).toHaveClass("red");
  expect(view.container.querySelector(".emblem")).not.toHaveClass("amber");
  view.rerender(pane());
  expect(view.container.querySelector(".emblem")).not.toHaveClass("amber");
});

test("what leads the body scrolls with it, and stays as it was when the body is laid out anew", () => {
  const pane = (holds: string) => (
    <Pane
      label="The chosen issue"
      title="Disk"
      holds={holds}
      lead={<button type="button">Resolve</button>}
      onClose={() => undefined}
    >
      <p>{holds}</p>
    </Pane>
  );
  const view = render(pane("waiting"));
  const button = screen.getByRole("button", { name: "Resolve" });
  expect(button.closest("header")).toBeNull();
  expect(button.closest(".pane-lead")?.nextElementSibling).toHaveClass("body");
  view.rerender(pane("drawn"));
  expect(screen.getByRole("button", { name: "Resolve" })).toBe(button);
  expect(ruleFor(".pane > .pane-lead")).toMatch(
    /background: var\(--bg-sunk\);/,
  );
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
    /\.page\.split \{[^}]*grid-template-columns: minmax\(0, 1fr\) 500px;[^}]*grid-template-rows: minmax\(0, 1fr\);[^}]*height: calc\(100vh - 64px/,
  );
  expect(css).toMatch(/\.page\.split > \.list \{[^}]*overflow: auto;/);
});

test("beside the list the pane has no ground of its own, only its parts have", () => {
  expect(css).toMatch(
    /@media \(min-width: 1181px\) \{ \.pane \{ background: transparent; \} \}/,
  );
  for (const part of ["> header.top", "> .pane-lead", "> .body"]) {
    expect(ruleFor(`.pane ${part}`), part).toMatch(/background: var\(--bg/);
  }
});

test("the pane's body is sunk to the panel's foot, and the places it holds show on it", () => {
  expect(ruleFor(".pane > .body")).toMatch(/background: var\(--bg-sunk\);/);
  expect(ruleFor(".pane > .body")).toMatch(/flex: 1 0 auto;/);
  for (const selector of [
    ".pane-wait",
    ".pane > .body .iss-wait",
    ".pane > .body .error",
    '.pane > .body .btn.quiet:not([aria-disabled="true"]):hover',
  ]) {
    expect(ruleFor(selector), selector).toMatch(
      /background: var\(--bg-card\);/,
    );
  }
});

test("the pane has no line down its side, floating or over the screen", () => {
  const own = rulesMatching(/^\.page\.split > \.pane$/);
  // One for each width: beside the list, over it, and over a phone's screen.
  expect(own).toHaveLength(3);
  for (const rule of own) expect(rule.body).not.toMatch(/border-left/);
});

test("under 1180 px the pane lies over the list and under the bar, and on a phone over the whole screen", () => {
  const narrow = withinMedia("(max-width: 1180px)");
  expect(narrow).toMatch(
    /\.page\.split \{ grid-template-columns: minmax\(0, 1fr\); grid-template-rows: auto; height: auto; \}/,
  );
  expect(narrow).toMatch(
    /\.page\.split > \.pane \{[^}]*position: fixed;[^}]*inset: calc\(64px \+ env\(safe-area-inset-top, 0px\)\) 0 0 auto;[^}]*width: min\(520px, 100vw\);/,
  );
  const phone = withinMedia("(max-width: 820px)");
  expect(phone).toMatch(
    /\.page\.split > \.pane \{[^}]*inset: 0;[^}]*width: 100vw;/,
  );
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
    /\.round \{ width: 44px; height: 44px; \}/,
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
  expect(css).not.toMatch(/\.round[^{}]*\{[^}]*outline/);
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
