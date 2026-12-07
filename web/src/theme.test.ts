import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import html from "../index.html?raw";
import script from "../public/theme.js?raw";
import { THEME_KEY, type Theme, chooseTheme, storedTheme } from "./theme";

const head = /<head>([\s\S]*?)<\/head>/.exec(html)?.[1] ?? "";

// The page's head as the browser has it before anything runs.
function freshHead() {
  document.documentElement.removeAttribute("data-theme");
  document.head.innerHTML = head;
}

function runScript() {
  // The file as the page loads it, in the page's own scope.
  globalThis.eval(script);
}

// What the theme leaves on the page: the root's mark, the colour scheme the
// browser draws its own parts in, and which page colour the browser's frame
// takes.
function onPage() {
  const metas = [
    ...document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]'),
  ];
  return {
    root: document.documentElement.getAttribute("data-theme"),
    scheme: document
      .querySelector('meta[name="color-scheme"]')
      ?.getAttribute("content"),
    frame: metas.map((meta) => [meta.content, meta.getAttribute("media")]),
  };
}

beforeEach(freshHead);

afterEach(() => {
  vi.restoreAllMocks();
  freshHead();
});

test("the page loads the script from its own file in the head, after the colours it changes", () => {
  expect(head).toMatch(/<script src="\/theme\.js"><\/script>/);
  // A classic script, so that it runs before the first paint; not a module,
  // which waits for the whole page.
  expect(head).not.toMatch(/<script[^>]*type="module"[^>]*theme/);
  // Nothing inline.
  expect(html).not.toMatch(/<script(?![^>]*\bsrc=)[^>]*>/);
  expect(head.indexOf("/theme.js")).toBeGreaterThan(
    head.lastIndexOf('name="theme-color"'),
  );
  expect(head.indexOf("/theme.js")).toBeGreaterThan(
    head.indexOf('name="color-scheme"'),
  );
});

test("the script fetches nothing and sends nothing", () => {
  expect(script).not.toMatch(/fetch|XMLHttpRequest|sendBeacon|import|http/);
});

describe("with nothing chosen", () => {
  test("the page follows the system", () => {
    runScript();
    expect(onPage()).toEqual({
      root: null,
      scheme: "light dark",
      frame: [
        ["#ffffff", "(prefers-color-scheme: light)"],
        ["#0f0f10", "(prefers-color-scheme: dark)"],
      ],
    });
    expect(storedTheme()).toBe("auto");
  });
});

describe.each(["light", "dark"] as const)("with %s chosen", (theme) => {
  test("the script marks the root and the frame takes that theme's colour", () => {
    window.localStorage.setItem(THEME_KEY, theme);
    runScript();
    expect(onPage()).toEqual({
      root: theme,
      scheme: theme,
      frame: [
        ["#ffffff", theme === "light" ? "all" : "not all"],
        ["#0f0f10", theme === "dark" ? "all" : "not all"],
      ],
    });
    expect(storedTheme()).toBe(theme);
  });
});

test("a value the script does not know is Automatic", () => {
  window.localStorage.setItem(THEME_KEY, "sepia");
  runScript();
  expect(onPage().root).toBeNull();
  expect(storedTheme()).toBe("auto");
});

test("where storage is refused, the script and the page carry on as Automatic", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  expect(runScript).not.toThrow();
  expect(onPage().root).toBeNull();
  expect(storedTheme()).toBe("auto");
  // The choice still applies to this page, though it cannot be kept.
  expect(() => {
    chooseTheme("dark");
  }).not.toThrow();
  expect(onPage().root).toBe("dark");
});

describe("choosing in Settings", () => {
  const themes: Theme[] = ["light", "dark", "auto"];

  test.each(themes)(
    "%s is kept under one key, Automatic by its absence, and applied at once",
    (theme) => {
      chooseTheme(theme === "auto" ? "dark" : "auto");
      chooseTheme(theme);
      expect(window.localStorage.getItem(THEME_KEY)).toBe(
        theme === "auto" ? null : theme,
      );
      expect(window.localStorage.length).toBe(theme === "auto" ? 0 : 1);
      const now = onPage();
      // The page as the script would leave it on the next load.
      freshHead();
      runScript();
      expect(now).toEqual(onPage());
    },
  );
});
