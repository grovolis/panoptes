import { describe, expect, test } from "vitest";

import html from "../index.html?raw";
import licence from "../public/fonts/OFL.txt?raw";
import mono from "../public/fonts/geist-mono.woff2?inline";
import sans from "../public/fonts/geist.woff2?inline";
import css from "./style.css?raw";
import { DELETED_CLASSES } from "./test-helpers";

const TOKENS = {
  page: ["#f6f6f7", "#0a0b0d"],
  // The sidebar's ground, a step off the page's.
  rail: ["#f0f1f3", "#0d0e10"],
  surface: ["#ffffff", "#121316"],
  raised: ["#ffffff", "#181a1e"],
  sunk: ["#f0f1f3", "#0e0f12"],
  line: ["#e8e9eb", "#1d1f23"],
  line2: ["#dcdee1", "#2a2d32"],
  edge: ["#868b94", "#5f646c"],
  ink: ["#121417", "#eef0f2"],
  ink2: ["#585d66", "#a2a7af"],
  ink3: ["#868b94", "#6c7179"],
  link: ["#1f5fd1", "#8fb2ff"],
  focus: ["#2f6fed", "#7aa5ff"],
  amber: ["#8a4b00", "#ffc266"],
  "amber-mark": ["#c47a00", "#f5a524"],
  "amber-wash": ["#fdf3e1", "#2a2010"],
  // The edge of what needs the owner where it is a pill.
  "amber-edge": ["#e9c98b", "#5a3d0c"],
  red: ["#b93026", "#ff6b5e"],
  win: ["#ffffff", "#0f1013"],
  "win-edge": ["#e6e7ea", "#1f2125"],
  "win-ink2": ["#6a6f78", "#8d929a"],
  // An issue's type, in soft hues that are neither amber nor red, so that
  // types are told apart without reading as attention.
  "type-obs": ["#2d5b8a", "#8fb4dd"],
  "type-obs-wash": ["#eaf1f8", "#16202b"],
  "type-error": ["#6b3fa0", "#c4a6f0"],
  "type-error-wash": ["#f2ecf9", "#221a2e"],
  "type-warning": ["#1d6763", "#7fcfc8"],
  "type-warning-wash": ["#e5f2f1", "#132624"],
  // Info's mark on the timeline, which is never set as words.
  "type-info": ["#868b94", "#80868f"],
};

// Defined in both blocks but not as a hex colour: the cells' rgb, the window's
// top highlight and the three depths.
const OTHER = ["cell", "win-top", "sh-1", "sh-2", "sh-pop"];

const OLD = [
  "wash",
  "rule",
  "rule2",
  "blue",
  "amber-dim",
  "cell2",
  "cell3",
  "band",
  "bg",
  "panel",
  "border",
  "strong",
  "muted",
  "neu",
  "neu-bg",
  "accent",
  "accent-bg",
  "on-accent",
  "code-bg",
  "att",
  "att-bg",
  "att-bar",
  "ser",
  "ser-bg",
  "ok",
  "ok-bg",
  "bar",
];

// The body of the first block that opens with this selector, braces balanced.
function block(text: string, opening: RegExp): string {
  const found = opening.exec(text);
  if (found === null) return "";
  let depth = 1;
  const start = found.index + found[0].length;
  for (let i = start; i < text.length; i += 1) {
    if (text[i] === "{") depth += 1;
    if (text[i] === "}") depth -= 1;
    if (depth === 0) return text.slice(start, i);
  }
  return "";
}

function colours(body: string): Map<string, string> {
  const found = new Map<string, string>();
  for (const [, name, value] of body.matchAll(
    /--([\w-]+):\s*(#[0-9a-f]{6})\s*;/gi,
  )) {
    if (name !== undefined && value !== undefined) {
      found.set(name, value.toLowerCase());
    }
  }
  return found;
}

const light = colours(block(css, /^:root\s*\{/m));
const dark = colours(
  block(block(css, /@media \(prefers-color-scheme: dark\)\s*\{/), /:root\s*\{/),
);

function luminance(hex: string): number {
  const channel = (i: number) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

function contrast(a: string, b: string): number {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((high ?? 0) + 0.05) / ((low ?? 0) + 0.05);
}

const FLOORS: [string, string, number][] = [
  ...["ink", "ink2", "link", "amber", "red"].flatMap(
    (fg): [string, string, number][] => [
      [fg, "page", 4.5],
      [fg, "surface", 4.5],
      [fg, "sunk", 4.5],
    ],
  ),
  // The sidebar: its words, the current page's on its raised ground, and the
  // count of what needs the owner.
  ["ink", "rail", 4.5],
  ["ink2", "rail", 4.5],
  ["ink", "raised", 4.5],
  ["amber", "amber-wash", 4.5],
  ...["obs", "error", "warning"].flatMap((type): [string, string, number][] => [
    [`type-${type}`, "surface", 4.5],
    [`type-${type}`, `type-${type}-wash`, 4.5],
  ]),
  ["win-ink2", "win", 4.5],
  // The timeline's bars are marks on the overview's surface.
  ...["type-obs", "type-error", "type-warning", "type-info", "amber-mark"].map(
    (fg): [string, string, number] => [fg, "surface", 3],
  ),
  ["page", "ink", 4.5],
  ...["edge", "ink3", "amber-mark", "red"].flatMap(
    (fg): [string, string, number][] => [
      [fg, "page", 3],
      [fg, "win", 3],
    ],
  ),
];

describe.each([
  ["light", light, 0],
  ["dark", dark, 1],
] as const)("the %s theme", (_, theme, index) => {
  test("defines exactly the design's colour tokens", () => {
    expect([...theme.keys()].sort()).toEqual(Object.keys(TOKENS).sort());
    for (const [name, values] of Object.entries(TOKENS)) {
      expect(theme.get(name), name).toBe(values[index]);
    }
  });

  test.each(FLOORS)("%s on %s reaches %d:1", (fg, bg, floor) => {
    const ratio = contrast(theme.get(fg) ?? "", theme.get(bg) ?? "");
    expect(ratio).toBeGreaterThanOrEqual(floor);
  });
});

test("the dark block defines nothing but the colour tokens", () => {
  const body = block(
    block(css, /@media \(prefers-color-scheme: dark\)\s*\{/),
    /:root\s*\{/,
  );
  const names = [...body.matchAll(/--([\w-]+)\s*:/g)].map((m) => m[1]);
  expect(names.sort()).toEqual([...Object.keys(TOKENS), ...OTHER].sort());
});

test("the cells' colour is an rgb triple in both themes", () => {
  const triple = /--cell:\s*\d+, \d+, \d+;/;
  expect(block(css, /^:root\s*\{/m)).toMatch(triple);
  expect(
    block(
      block(css, /@media \(prefers-color-scheme: dark\)\s*\{/),
      /:root\s*\{/,
    ),
  ).toMatch(triple);
});

test("every font size is on the scale", () => {
  // The number inside a setup step's 22 px circle is a mark, not text.
  const allowed = [".steps .n"];
  for (const rule of rules(css)) {
    // A relative size would slip past the scale, so it is refused outright.
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(
      /font(-size)?:\s*[^;]*?\d(em|rem)\b/,
    );
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body)?.[1];
    if (size === undefined) continue;
    if (rule.selectors.every((s) => allowed.includes(s))) continue;
    expect(
      ["13", "14", "16", "20", "28", "44"],
      rule.selectors.join(", "),
    ).toContain(size);
  }
});

test("no old token name is left", () => {
  for (const name of OLD) {
    expect(css, name).not.toMatch(new RegExp(`--${name}(?![\\w-])`));
  }
});

test("no uppercase labels", () => {
  expect(css).not.toMatch(/text-transform:\s*uppercase/);
});

test("a shadow is a depth token, an inset ring or the window's highlight", () => {
  for (const rule of rules(css)) {
    const shadow = /box-shadow:\s*([^;]+);/.exec(rule.body)?.[1]?.trim();
    if (shadow === undefined || shadow === "none") continue;
    expect(shadow, rule.selectors.join(", ")).toMatch(
      /^(var\(--sh-(1|2|pop)\)|inset 0 0 0 [\d.]+px [^,]+|inset 0 1px 0 var\(--win-top\), var\(--sh-2\))$/,
    );
  }
});

test("no rule sets text in Info's grey, which is a mark", () => {
  for (const rule of rules(css)) {
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(
      /(^|[;\s])color:\s*var\(--type-info\)/,
    );
  }
});

// The third ink reaches 3:1 for a mark and no more, so text is never set in it.
test("no rule sets text in the third ink", () => {
  for (const rule of rules(css)) {
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(
      /(^|[;\s])color:\s*var\(--ink3\)/,
    );
  }
});

test("below 720 px the list drops its tick boxes, its counts and its hint line", () => {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const phone = [...text.matchAll(/@media \(max-width: 719px\) \{/g)]
    .map((m) => block(text.slice(m.index), /@media \(max-width: 719px\) \{/))
    .join("\n");
  for (const selector of ["\\.row-check", "\\.lrow-aside", "\\.keys-hint"]) {
    expect(phone).toMatch(
      new RegExp(`${selector}(,[^{]*)?\\s*\\{[^}]*display:\\s*none;`),
    );
  }
});

test("on a phone a row cuts its stream first and keeps a few characters of its host, and the narrowest wrap its strip under", () => {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // Every phone width, not only the narrowest: a long host name never runs
  // under the strip.
  const phone = [...text.matchAll(/@media \(max-width: 719px\) \{/g)]
    .map((m) => block(text.slice(m.index), /@media \(max-width: 719px\) \{/))
    .join("\n");
  expect(phone).toMatch(
    /\.lrow-what > \.lrow-stream\s*\{[^}]*flex-shrink:\s*100000;/,
  );
  const host = /\.lrow-what > \.lrow-host\s*\{([^}]*)\}/.exec(phone)?.[1];
  expect(host).toMatch(/flex:\s*0 1 auto;/);
  expect(host).toMatch(/min-width:\s*[3-9]ch;/);
  expect(host).toMatch(
    /min-width:\s*calc-size\(max-content, min\(size, [3-9]ch\)\);/,
  );
  expect(host).toMatch(/text-overflow:\s*ellipsis;/);
  expect(host).toMatch(/(^|[^-])overflow:\s*hidden;/);
  expect(host).toMatch(/white-space:\s*nowrap;/);
  // Only below 360 px do the strip and the rate wrap under.
  expect(phone).not.toMatch(/\.lrow-meta\s*\{[^}]*flex-wrap:\s*wrap;/);
  const narrow = block(text, /@media \(max-width: 359px\) \{/);
  expect(narrow).toMatch(/\.lrow-meta\s*\{[^}]*flex-wrap:\s*wrap;/);
});

// The board's 32 px controls are for a fine pointer; a finger gets 44.
test("the ledger's row and group buttons are touch-sized on a touch screen that nothing more specific undoes", () => {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const starts = [...text.matchAll(/@media \(pointer: coarse\) \{/g)].map(
    (m) => m.index,
  );
  const coarse = starts
    .map((at) => text.slice(at, text.indexOf("\n}", at)))
    .join("\n");
  expect(coarse).toMatch(
    /\.lrow-suggest,\s*\.lhead > \.btn,\s*\.lopen-btn\s*\{[^}]*min-height:\s*44px;/,
  );
  expect(coarse).toMatch(
    /\.lrow-chev\s*\{[^}]*width:\s*44px;[^}]*height:\s*44px;/,
  );
  expect(coarse).toMatch(/\.lopen-open\s*\{[^}]*min-height:\s*44px;/);
  // Undo, beside what a row says was done.
  expect(coarse).toMatch(
    /\.lrow-undo\s*\{[^}]*min-width:\s*44px;[^}]*min-height:\s*44px;/,
  );
  // A fold's member names and the link to its rest, which keep the name's
  // ellipsis.
  expect(coarse).toMatch(
    /\.lfold-name,\s*\.lrow-under > a\s*\{[^}]*display:\s*block;[^}]*min-height:\s*44px;/,
  );
  // The touch rules come after the rules they override.
  const touch = text.lastIndexOf("  .lrow-chev {");
  for (const base of [
    "\n.lrow-suggest {",
    "\n.lrow-chev {",
    "\n.lrow-undo {",
    "\n.lhead > .btn {",
    "\n.lopen-btn {",
    "\n.lopen-open {",
    "\n.lfold-name {",
    "\n.lrow-under {",
  ]) {
    expect(text.indexOf(base), base).toBeGreaterThan(0);
    expect(touch, base).toBeGreaterThan(text.indexOf(base));
  }
  // No more specific rule sets their size.
  for (const rule of rules(css)) {
    for (const selector of rule.selectors) {
      if (
        !/\.lrow-suggest|\.lrow-chev|\.lrow-undo|\.lhead > \.btn|\.lopen-btn|\.lopen-open|\.lfold-name|\.lrow-under > a/.test(
          selector,
        )
      )
        continue;
      if (
        /^(\.lrow-suggest|\.lrow-chev|\.lrow-undo|\.lhead > \.btn|\.lopen-btn|\.lopen-open|\.lfold-name|\.lrow-under > a)$/.test(
          selector,
        )
      ) {
        continue;
      }
      expect(rule.body, selector).not.toMatch(
        /(^|[\s;])(min-)?(height|width):/,
      );
    }
  }
});

// Inside an opened row the small buttons are 32 px, edged in the second line
// colour, 13 px at 550, and lie flat.
test("the opened row's small buttons follow the board", () => {
  const [base] = rules(css).filter((r) => r.selectors.includes(".lopen-btn"));
  expect(base).toBeDefined();
  const body = base?.body ?? "";
  expect(body).toMatch(/min-height:\s*32px;/);
  expect(body).toMatch(/border:\s*1px solid var\(--line2\);/);
  expect(body).toMatch(/font-size:\s*var\(--t-13\);/);
  expect(body).toMatch(/font-weight:\s*550;/);
  expect(body).not.toMatch(/box-shadow/);
});

test("no rule is left for a class the redesign deleted", () => {
  for (const name of DELETED_CLASSES) {
    expect(css, name).not.toMatch(new RegExp(`\\.${name}(?![\\w-])`));
  }
});

// Every rule as its selectors and body, the comments left out; a rule inside
// an at-rule is listed on its own.
function rules(text: string): { selectors: string[]; body: string }[] {
  const plain = text.replace(/\/\*[\s\S]*?\*\//g, "");
  return [...plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
    selectors: (m[1] ?? "").split(",").map((s) => s.trim()),
    body: m[2] ?? "",
  }));
}

// The last compound of a selector: what the rule styles.
function subject(selector: string): string {
  return (
    selector
      .split(/\s+|>|\+|~/)
      .filter(Boolean)
      .at(-1) ?? ""
  );
}

test("the page itself never scrolls sideways", () => {
  const page = /^(html|body|main)(?![\w-])|^\.page(?![\w-])/;
  const found = new Set<string>();
  for (const rule of rules(css)) {
    for (const selector of rule.selectors) {
      const root = page.exec(subject(selector));
      if (root === null) continue;
      found.add(root[0]);
      expect(rule.body, selector).not.toMatch(
        /overflow(-x)?\s*:\s*(scroll|auto)/,
      );
    }
  }
  // A test that matched nothing would pass whatever the stylesheet says.
  expect(found).toContain("body");
  expect(found).toContain(".page");
});

test("secondary text is never smaller than 13 px", () => {
  // The number inside a setup step's 22 px circle is a mark, not text.
  const allowed = [".steps .n"];
  for (const rule of rules(css)) {
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body);
    if (size === null || Number(size[1]) >= 13) continue;
    for (const selector of rule.selectors) {
      expect(allowed, `${selector} at ${size[1] ?? ""} px`).toContain(selector);
    }
  }
});

test("no width is asked of a typeface that has none", () => {
  expect(css).not.toMatch(/font-stretch/);
});

test("no triangle is drawn with borders but the worse mark", () => {
  for (const rule of rules(css)) {
    // Two opposite sides left transparent: an underline has only one.
    const clear = (side: string) =>
      new RegExp(`border-${side}:\\s*[\\d.]+px solid transparent`).test(
        rule.body,
      );
    const triangle =
      (clear("top") && clear("bottom")) || (clear("left") && clear("right"));
    if (triangle) expect(rule.selectors).toEqual([".mark.worse"]);
  }
});

test("a pressed toggle keeps its state under a forced palette", () => {
  const forced = block(css, /@media \(forced-colors: active\)\s*\{/).replace(
    /\s+/g,
    " ",
  );
  for (const selector of [
    '.seg button[aria-pressed="true"]',
    '.btn[aria-pressed="true"]',
  ]) {
    const rule = new RegExp(
      `${selector.replace(/[\\.[\]"]/g, "\\$&")}[^{]*\\{([^}]*)\\}`,
    ).exec(forced);
    expect(rule, selector).not.toBeNull();
    expect(rule?.[1]).toMatch(/forced-color-adjust: none;/);
    expect(rule?.[1]).toMatch(/background: Highlight;/);
    expect(rule?.[1]).toMatch(/color: HighlightText;/);
  }
  expect(forced).toMatch(
    /\.btn\[aria-pressed="true"\]::before \{[^}]*background: HighlightText;/,
  );
});

// Every rule inside the forced-colours blocks, whitespace folded.
function forcedRules(): { selectors: string[]; body: string }[] {
  const found: { selectors: string[]; body: string }[] = [];
  const opening = /@media \(forced-colors: active\)\s*\{/g;
  for (const match of css.matchAll(opening)) {
    const body = block(css.slice(match.index), /@media[^{]*\{/);
    for (const rule of body.matchAll(/([^{}]+)\{([^}]*)\}/g)) {
      found.push({
        selectors: (rule[1] ?? "")
          .replace(/\/\*[\s\S]*?\*\//g, "")
          .split(",")
          .map((part) => part.replace(/\s+/g, " ").trim()),
        body: (rule[2] ?? "").replace(/\s+/g, " "),
      });
    }
  }
  return found;
}

function forcedAdjust(selector: string): string | null {
  let value: string | null = null;
  for (const rule of forcedRules()) {
    if (!rule.selectors.includes(selector)) continue;
    const said = /forced-color-adjust: (\w+)/.exec(rule.body)?.[1];
    if (said !== undefined) value = said;
  }
  return value;
}

test("a window keeps its own colours for its ground and drawings, not its controls", () => {
  // The window's ground and what is drawn on it keep their colours ...
  expect(forcedAdjust(".window")).toBe("none");
  expect(forcedAdjust(".window .tile")).toBe("none");
  // ... while what is inside it takes the system's palette, at no weight, so
  // that the rules for the cells and marks still win.
  expect(forcedAdjust(":where(.window) *")).toBe("auto");
  const plain = css.replace(/\s+/g, " ");
  expect(plain).toMatch(/\.cells i,[^{]*\{ forced-color-adjust: none;/);
  expect(plain).toMatch(/\.mark \{[^}]*forced-color-adjust: none;/);
});

test("nothing is fetched from another site", () => {
  expect(css).not.toMatch(/url\(\s*["']?\s*(https?:)?\/\//i);
  expect(html).not.toMatch(/(href|src)\s*=\s*["']?\s*(https?:)?\/\//i);
});

test.each([
  ["Geist", "geist"],
  ["Geist Mono", "geist-mono"],
])("%s is declared as bundled", (family, file) => {
  const faces = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map(
    (m) => m[1] ?? "",
  );
  const face = faces.find((f) => f.includes(`font-family: "${family}";`));
  expect(face, family).toBeDefined();
  expect(face).toMatch(/font-weight:\s*100 900;/);
  expect(face).toMatch(/font-display:\s*swap;/);
  expect(face).toContain(`src: url("/fonts/${file}.woff2") format("woff2");`);
});

test("text is set in Geist and log text in Geist Mono", () => {
  expect(css).toMatch(/--sans:\s*"Geist", system-ui, sans-serif;/);
  expect(css).toMatch(
    /--mono:\s*"Geist Mono", ui-monospace, Menlo, Consolas, monospace;/,
  );
});

test("the page preloads the text face and names the dark page colour", () => {
  expect(html).toMatch(
    /<link\s+rel="preload"\s+href="\/fonts\/geist\.woff2"\s+as="font"\s+type="font\/woff2"\s+crossorigin\s*\/>/,
  );
  expect(html).not.toMatch(/archivo/);
  expect(html).toMatch(
    /content="#0a0b0d"\s+media="\(prefers-color-scheme: dark\)"/,
  );
});

test.each([
  ["geist", sans],
  ["geist-mono", mono],
])("%s is a WOFF2 of at most 200 KB", (_, file) => {
  const bytes = atob(file.slice(file.indexOf(",") + 1));
  expect(bytes.slice(0, 4)).toBe("wOF2");
  expect(bytes.length).toBeLessThanOrEqual(200 * 1024);
});

test("the fonts' licence ships with them", () => {
  expect(licence).toContain("SIL OPEN FONT LICENSE Version 1.1");
  expect(licence).toContain("Vercel");
});

test("controls take their type longhand and inherit the root's features", () => {
  // The font shorthand, the browsers' own for buttons and inputs included,
  // sets ss01 and the tabular figures back to normal.
  for (const rule of rules(css)) {
    if (!rule.selectors.some((s) => /^(\.btn|\.input|\.tok)$/.test(s)))
      continue;
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(/(^|[\s;])font:/);
  }
  const reset = rules(css).find((rule) =>
    ["button", "input", "select", "textarea"].every((tag) =>
      rule.selectors.includes(tag),
    ),
  );
  expect(reset?.body).toMatch(/font-feature-settings:\s*inherit/);
  expect(reset?.body).toMatch(/font-variant-numeric:\s*inherit/);
});

// The rules of a stylesheet whose selectors include one that matches.
function rulesFor(match: RegExp): { selectors: string[]; body: string }[] {
  return rules(css).filter((rule) => rule.selectors.some((s) => match.test(s)));
}

describe("the select", () => {
  const own = rulesFor(/^\.select$/);
  const base = own.find((rule) => /min-height:\s*36px/.test(rule.body));

  test("is the text field's box with its chevron drawn by the CSS", () => {
    expect(base).toBeDefined();
    const body = base?.body ?? "";
    expect(body).toMatch(/appearance:\s*none;/);
    expect(body).toMatch(/border:\s*1px solid var\(--edge\);/);
    expect(body).toMatch(/border-radius:\s*var\(--r-control\);/);
    expect(body).toMatch(/background:\s*var\(--surface\);/);
    expect(body).toMatch(/box-shadow:\s*var\(--sh-1\);/);
    // Room at the right for the chevron.
    expect(body).toMatch(/padding:\s*0 (var\(--s7\)|3\dpx) 0 var\(--s3\);/);
  });

  test("has the text field's focus ring and disabled look", () => {
    const focus = rulesFor(/^\.select:focus$/);
    expect(focus.map((r) => r.body).join(" ")).toMatch(
      /outline:\s*2px solid var\(--focus\);/,
    );
    const disabled = rulesFor(/^\.select:disabled$/);
    expect(disabled.map((r) => r.body).join(" ")).toMatch(
      /border-style:\s*dashed;/,
    );
  });

  test("is a 44 px target on a touch screen that no later rule undoes", () => {
    const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
    const coarse = [...text.matchAll(/@media \(pointer: coarse\) \{/g)].map(
      (m) => block(text.slice(m.index), /@media[^{]*\{/),
    );
    expect(
      coarse.some((b) => /\.select\s*\{[^}]*min-height:\s*44px;/.test(b)),
    ).toBe(true);
    // Nothing more specific than the class sets the height again.
    for (const rule of rules(css)) {
      for (const selector of rule.selectors) {
        // An option of the open list is a row, not the select.
        if (!/^\.select(?![\w-])/.test(subject(selector))) continue;
        if (selector === ".select") continue;
        expect(rule.body, selector).not.toMatch(/min-height|(^|[\s;])height:/);
      }
    }
  });

  test("draws its chevron with borders in the text colour, not an image", () => {
    const box = rulesFor(/^\.select-box::after$/);
    expect(box.length).toBeGreaterThan(0);
    const body = box.map((r) => r.body).join(" ");
    expect(body).toMatch(/border-right:\s*[\d.]+px solid currentcolor;/i);
    expect(body).toMatch(/border-bottom:\s*[\d.]+px solid currentcolor;/i);
    expect(body).toMatch(/pointer-events:\s*none;/);
    expect(css).not.toMatch(/url\(\s*["']?data:/i);
  });

  test("offers the browsers' own picker only where it is supported", () => {
    const supports = block(css, /@supports \(appearance: base-select\)\s*\{/);
    expect(supports).toMatch(/\.select,[^{]*\{[^}]*appearance:\s*base-select;/);
    expect(supports).toMatch(/::picker\(select\)/);
    expect(supports).toMatch(/var\(--sh-pop\)/);
    expect(supports).toMatch(/var\(--raised\)/);
    expect(supports).toMatch(/::picker-icon[^{]*\{[^}]*display:\s*none;/);
  });
});

describe("the sentence's select", () => {
  test("has a chevron after the value and no box", () => {
    const chevron = rulesFor(/^\.pick-box::after$/);
    expect(chevron.length).toBeGreaterThan(0);
    const body = chevron.map((r) => r.body).join(" ");
    expect(body).toMatch(/border-right:\s*[\d.]+px solid currentcolor;/i);
    expect(body).toMatch(/border-bottom:\s*[\d.]+px solid currentcolor;/i);
    const pick = rulesFor(/^\.pick$/).find((r) => /appearance/.test(r.body));
    expect(pick?.body).toMatch(/border:\s*0;/);
    // Room for the chevron after the value and none before it, as the board draws a pick.
    expect(pick?.body).toMatch(/padding:\s*0 16px 0 0;/);
  });
});

describe("the logs' toolbar", () => {
  test("lines every control up by its bottom edge", () => {
    const tools = rulesFor(/^\.log-tools$/);
    expect(tools.map((r) => r.body).join(" ")).toMatch(
      /align-items:\s*(flex-)?end;/,
    );
  });

  test("makes its buttons as tall as its fields, on a fine pointer only", () => {
    const fine = [...css.matchAll(/@media \(pointer: fine\)\s*\{/g)]
      .map((m) => block(css.slice(m.index), /@media[^{]*\{/))
      .join("\n");
    expect(fine).toMatch(/\.log-tools \.btn\s*\{[^}]*min-height:\s*36px;/);
    for (const rule of rulesFor(/^\.log-tools \.btn/)) {
      if (/min-height/.test(rule.body)) {
        expect(fine).toContain(rule.body.trim());
      }
    }
  });
});

describe("the open list", () => {
  test("has touch-sized rows on a touch screen that nothing more specific undoes", () => {
    const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
    const coarse = [...text.matchAll(/@media \(pointer: coarse\) \{/g)]
      .map((m) => block(text.slice(m.index), /@media[^{]*\{/))
      .join("\n");
    expect(coarse).toMatch(
      /\.select option,\s*\.pick option\s*\{[^}]*min-height:\s*44px;/,
    );
    // The rows are set where the lists are, with the same two selectors.
    const supports = block(css, /@supports \(appearance: base-select\)\s*\{/);
    expect(supports).toMatch(
      /\.select option,\s*\.pick option\s*\{[^}]*min-height:\s*32px;/,
    );
    // The touch rule comes after the one it overrides.
    expect(css.lastIndexOf(".select option,\n  .pick option")).toBeGreaterThan(
      css.indexOf("@supports (appearance: base-select)"),
    );
    for (const rule of rules(css)) {
      for (const selector of rule.selectors) {
        if (!/option/.test(selector) || !/\.(select|pick)/.test(selector))
          continue;
        if (/^\.(select|pick) option$/.test(selector)) continue;
        expect(rule.body, selector).not.toMatch(/min-height/);
      }
    }
  });

  test("shows hover, focus and the checked row under a forced palette", () => {
    const forced = forcedRules();
    for (const state of [":hover", ":focus-visible", ":checked"]) {
      const found = forced.filter((rule) =>
        rule.selectors.some(
          (s) => s === `.select option${state}` || s === `.pick option${state}`,
        ),
      );
      expect(found.length, state).toBeGreaterThan(0);
      const body = found.map((r) => r.body).join(" ");
      expect(body, state).toMatch(/forced-color-adjust: none;/);
      expect(body, state).toMatch(/background: Highlight;/);
      expect(body, state).toMatch(/color: HighlightText;/);
    }
  });
});
