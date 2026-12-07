import { describe, expect, test } from "vitest";

import html from "../index.html?raw";
import licence from "../public/fonts/OFL.txt?raw";
import displayLatinExt from "../public/fonts/red-hat-display-latin-ext.woff2?inline";
import displayLatin from "../public/fonts/red-hat-display-latin.woff2?inline";
import monoLatinExt from "../public/fonts/red-hat-mono-latin-ext.woff2?inline";
import monoLatin from "../public/fonts/red-hat-mono-latin.woff2?inline";
import textLatinExt from "../public/fonts/red-hat-text-latin-ext.woff2?inline";
import textLatin from "../public/fonts/red-hat-text-latin.woff2?inline";
import manifest from "../public/site.webmanifest?raw";
import css from "./style.css?raw";
import { DELETED_CLASSES } from "./test-helpers";

// The design's tokens, light and dark, as its prototype has them.
const TOKENS = {
  bg: ["#ffffff", "#0e1219"],
  "bg-side": ["#f3f4f7", "#0a0d13"],
  "bg-sunk": ["#f6f7f9", "#131924"],
  "bg-raise": ["#ffffff", "#161c28"],
  line: ["#e3e6eb", "#222a38"],
  "line-2": ["#cfd4dc", "#323c4e"],
  rim: ["#8a93a2", "#5d6779"],
  ink: ["#0f1728", "#e9edf3"],
  "ink-2": ["#414b5c", "#b3bdcc"],
  "ink-3": ["#647084", "#8a96a9"],
  amber: ["#f5a524", "#f5a524"],
  "amber-ink": ["#8a4b00", "#ffc56e"],
  "amber-wash": ["#fff3d9", "#33260b"],
  // The prototype's colour for words on the amber, which it wrote where it
  // used it.
  "amber-on": ["#2b1a00", "#2b1a00"],
  red: ["#c4281c", "#ff6f61"],
  "red-wash": ["#fdecea", "#3a1614"],
  green: ["#17724a", "#55c794"],
  "green-wash": ["#e6f4ec", "#10291e"],
  d0: ["#eef1f5", "#171e2a"],
  d1: ["#d5deeb", "#22304a"],
  d2: ["#a9bbd6", "#33496f"],
  d3: ["#7089b3", "#5271a6"],
  d4: ["#3c5688", "#86a3d6"],
  d5: ["#1b2f57", "#c3d4f2"],
  focus: ["#2b5fd9", "#7aa2ff"],
  select: ["#e4ebfa", "#1c2843"],
};

// Defined in both themes but not as a hex colour: the two depths, and what
// dims the page behind the box that jumps.
const OTHER = {
  shadow: [
    "0 1px 2px rgba(15, 23, 40, 0.06), 0 8px 24px rgba(15, 23, 40, 0.08)",
    "0 1px 2px rgba(0, 0, 0, 0.4), 0 12px 32px rgba(0, 0, 0, 0.45)",
  ],
  "shadow-low": [
    "0 1px 2px rgba(15, 23, 40, 0.06)",
    "0 1px 2px rgba(0, 0, 0, 0.4)",
  ],
  veil: ["rgba(10, 14, 22, 0.35)", "rgba(0, 0, 0, 0.55)"],
};

// The names of the design of 4 December, which the pages not yet rebuilt are
// written in. Each stands on the new tokens until the sweep removes it.
const ALIASES = [
  "page",
  "surface",
  "raised",
  "sunk",
  "line2",
  "edge",
  "ink2",
  "ink3",
  "link",
  "amber-mark",
  "amber-edge",
  "type-obs",
  "type-obs-wash",
  "type-error",
  "type-error-wash",
  "type-warning",
  "type-warning-wash",
  "type-info",
  "cell",
  "sh-1",
  "sh-2",
  "sh-pop",
];

// The scales of that design, kept beside the aliases for the same pages.
const OLD_SCALES = [
  ...["13", "14", "16", "20", "28", "44"].map((n) => `t-${n}`),
  ...["window", "card", "control", "tag"].map((n) => `r-${n}`),
  ...["1", "2", "3", "4", "5", "6", "7"].map((n) => `s${n}`),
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

// Every custom property a block defines, its value on one line.
function properties(body: string): Map<string, string> {
  const found = new Map<string, string>();
  for (const [, name, value] of body
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .matchAll(/--([\w-]+):\s*([^;]+);/g)) {
    if (name !== undefined && value !== undefined) {
      found.set(name, value.replace(/\s+/g, " ").trim());
    }
  }
  return found;
}

const DARK = /@media \(prefers-color-scheme: dark\)\s*\{/;
const ALIASES_OPEN = "/* Temporary aliases, removed in the sweep.";
const ALIASES_CLOSE = "/* End of the temporary aliases. */";
const FRESH_OPEN = "/* The fresh design.";

// The stylesheet in its three parts: the tokens, the one block of aliases,
// and everything after it; the last is again the pages not yet rebuilt and,
// from its own line down, the fresh design.
const tokensPart = css.slice(0, css.indexOf(ALIASES_OPEN));
const aliasPart = css.slice(
  css.indexOf(ALIASES_OPEN),
  css.indexOf(ALIASES_CLOSE),
);
const afterAliases = css.slice(css.indexOf(ALIASES_CLOSE));
const fresh = css.slice(css.indexOf(FRESH_OPEN));
const notRebuilt = css.slice(
  css.indexOf(ALIASES_CLOSE),
  css.indexOf(FRESH_OPEN),
);

const lightBody = block(tokensPart, /^:root\s*\{/m);
const darkBody = block(block(tokensPart, DARK), /:root\s*\{/);
const light = colours(lightBody);
const dark = colours(darkBody);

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

const GROUNDS = ["bg", "bg-side", "bg-sunk", "bg-raise"];

const FLOORS: [string, string, number][] = [
  // The three inks are all text, on every ground the pages have.
  ...["ink", "ink-2", "ink-3"].flatMap((fg): [string, string, number][] =>
    GROUNDS.map((bg) => [fg, bg, 4.5]),
  ),
  // A chosen row keeps its two darker inks.
  ["ink", "select", 4.5],
  ["ink-2", "select", 4.5],
  // What a state says in colour, on the page, a raised panel and its wash.
  ...["bg", "bg-raise", "bg-sunk", "amber-wash"].map(
    (bg): [string, string, number] => ["amber-ink", bg, 4.5],
  ),
  ...["bg", "bg-raise", "bg-sunk", "red-wash"].map(
    (bg): [string, string, number] => ["red", bg, 4.5],
  ),
  ...["bg", "bg-raise", "bg-sunk", "green-wash"].map(
    (bg): [string, string, number] => ["green", bg, 4.5],
  ),
  // The count on the amber, and the words of a filled button, a tooltip and a
  // toast, which are the page's colour on the ink.
  ["amber-on", "amber", 4.5],
  ["bg", "ink", 4.5],
  // Marks and edges that carry meaning need 3:1: the focus ring on each
  // ground, the mark of what is ongoing and the bars of a chart, and the
  // ramp's two darkest steps on its lightest. The amber mark is not held to
  // it in the light theme, where the design keeps the amber bright: its word
  // always stands beside it.
  ...GROUNDS.map((bg): [string, string, number] => ["focus", bg, 3]),
  ["d3", "bg", 3],
  ["d3", "bg-raise", 3],
  ["d4", "d0", 3],
  ["d5", "d0", 3],
];

describe.each([
  ["light", light, lightBody, 0],
  ["dark", dark, darkBody, 1],
] as const)("the %s theme", (_, theme, body, index) => {
  test("defines exactly the design's colour tokens", () => {
    expect([...theme.keys()].sort()).toEqual(Object.keys(TOKENS).sort());
    for (const [name, values] of Object.entries(TOKENS)) {
      expect(theme.get(name), name).toBe(values[index]);
    }
  });

  test("defines the depths and the veil as the design has them", () => {
    const found = properties(body);
    for (const [name, values] of Object.entries(OTHER)) {
      expect(found.get(name), name).toBe(values[index]);
    }
  });

  test.each(FLOORS)("%s on %s reaches %d:1", (fg, bg, floor) => {
    const ratio = contrast(theme.get(fg) ?? "", theme.get(bg) ?? "");
    expect(ratio).toBeGreaterThanOrEqual(floor);
  });

  // The ramp runs one way, so that a darker cell always says more.
  test("the data ramp moves steadily away from the page", () => {
    const steps = ["d0", "d1", "d2", "d3", "d4", "d5"].map((name) =>
      contrast(theme.get(name) ?? "", theme.get("bg") ?? ""),
    );
    expect([...steps].sort((a, b) => a - b)).toEqual(steps);
    expect(new Set(steps).size).toBe(steps.length);
  });
});

test("the dark block defines nothing but the colours, the depths and the veil", () => {
  expect([...properties(darkBody).keys()].sort()).toEqual(
    [...Object.keys(TOKENS), ...Object.keys(OTHER)].sort(),
  );
  // The light block has the three typefaces besides.
  expect([...properties(lightBody).keys()].sort()).toEqual(
    [
      ...Object.keys(TOKENS),
      ...Object.keys(OTHER),
      "sans",
      "display",
      "mono",
    ].sort(),
  );
});

test("the theme follows the system and nothing else", () => {
  expect(lightBody).toMatch(/color-scheme:\s*light dark;/);
  expect(css).not.toMatch(/data-theme/);
  expect(html).toMatch(/<meta name="color-scheme" content="light dark" \/>/);
});

describe("the temporary aliases", () => {
  const body = block(aliasPart, /^:root\s*\{/m);
  const darkAliases = block(block(aliasPart, DARK), /:root\s*\{/);
  const found = properties(body);

  test("are one marked block that defines the old names and scales, and no other", () => {
    expect(css.split(ALIASES_OPEN)).toHaveLength(2);
    expect(css.split(ALIASES_CLOSE)).toHaveLength(2);
    expect(css.indexOf(ALIASES_OPEN)).toBeLessThan(css.indexOf(ALIASES_CLOSE));
    expect([...found.keys()].sort()).toEqual(
      [...ALIASES, ...OLD_SCALES].sort(),
    );
  });

  test("define no name of the design, and are defined nowhere else", () => {
    const names = [...ALIASES, ...OLD_SCALES];
    for (const name of names) {
      expect(Object.keys(TOKENS), name).not.toContain(name);
      expect(Object.keys(OTHER), name).not.toContain(name);
    }
    for (const part of [tokensPart, afterAliases]) {
      for (const name of properties(part).keys()) {
        expect(names, name).not.toContain(name);
      }
    }
  });

  test("stand on the new tokens, with no colour of their own", () => {
    const token = `var\\(--(${[...Object.keys(TOKENS), ...Object.keys(OTHER)].join("|")})\\)`;
    const allowed = new RegExp(
      `^(${token}|color-mix\\(in srgb, ${token} \\d+%, ${token}\\))$`,
    );
    for (const name of ALIASES) {
      if (name === "cell") continue;
      expect(found.get(name), name).toMatch(allowed);
    }
  });

  // The old cells take their colour as an rgb triple, which no var() of a hex
  // colour can give: the triple is the ink's, in each theme.
  test("give the cells the ink as an rgb triple, in both themes", () => {
    const triple = (hex: string) =>
      [1, 3, 5]
        .map((i) => String(parseInt(hex.slice(i, i + 2), 16)))
        .join(", ");
    expect(found.get("cell")).toBe(triple(TOKENS.ink[0] ?? ""));
    expect([...properties(darkAliases).entries()]).toEqual([
      ["cell", triple(TOKENS.ink[1] ?? "")],
    ]);
  });

  test("are used by nothing in the fresh design", () => {
    expect(css.split(FRESH_OPEN)).toHaveLength(2);
    for (const name of [...ALIASES, ...OLD_SCALES]) {
      expect(fresh, name).not.toMatch(new RegExp(`--${name}(?![\\w-])`));
    }
  });
});

test("the fresh design writes no colour of its own", () => {
  const plain = fresh.replace(/\/\*[\s\S]*?\*\//g, "");
  expect(plain).not.toMatch(/#[0-9a-f]{3,8}\b/i);
  expect(plain).not.toMatch(/\b(rgba?|hsla?)\(/);
});

// The sizes the design sets type in. The pages not yet rebuilt keep the scale
// of 4 December until the sweep.
const SIZES = [
  "11",
  "12",
  "12.5",
  "13",
  "13.5",
  "14",
  "15",
  "16",
  "17",
  "19",
  "20",
  "24",
  "27",
  "34",
];
const OLD_SIZES = ["13", "14", "16", "20", "28", "44"];

test("every font size is on the scale", () => {
  // The number inside a setup step's 22 px circle is a mark, not text.
  const allowed = [".steps .n"];
  for (const [part, scale] of [
    [notRebuilt, OLD_SIZES],
    [fresh, SIZES],
  ] as const) {
    const found = rules(part);
    expect(found.length).toBeGreaterThan(0);
    for (const rule of found) {
      // A relative size would slip past the scale, so it is refused outright.
      expect(rule.body, rule.selectors.join(", ")).not.toMatch(
        /font(-size)?:\s*[^;]*?\d(em|rem)\b/,
      );
      const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body)?.[1];
      if (size === undefined) continue;
      if (rule.selectors.every((s) => allowed.includes(s))) continue;
      expect(scale, rule.selectors.join(", ")).toContain(size);
    }
  }
});

test("text is never smaller than the design allows", () => {
  // The number inside a setup step's 22 px circle is a mark, not text.
  for (const rule of rules(notRebuilt)) {
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body);
    if (size === null || Number(size[1]) >= 13) continue;
    for (const selector of rule.selectors) {
      expect([".steps .n"], `${selector} at ${size[1] ?? ""} px`).toContain(
        selector,
      );
    }
  }
  // In the fresh design small text is 12 px, and only a chart's ticks, a
  // key's name and the labels of the phone's bar go down to 11.
  const small = ["svg.bars text", ".key", ".tabbar a"];
  for (const rule of rules(fresh)) {
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body);
    if (size === null || Number(size[1]) >= 12) continue;
    expect(Number(size[1])).toBe(11);
    for (const selector of rule.selectors) {
      expect(small, `${selector} at ${size[1] ?? ""} px`).toContain(selector);
    }
  }
});

// The font shorthand sets the variants back to normal, the tabular figures of
// :root among them.
test("the fresh design sets its type longhand, so that figures stay tabular", () => {
  for (const rule of rules(fresh)) {
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(/(^|[\s;])font:/);
  }
  expect(lightBody).toMatch(
    /font:\s*400 14px\/1\.45 var\(--sans\);\s*font-variant-numeric:\s*tabular-nums;/,
  );
});

test("no uppercase labels", () => {
  expect(css).not.toMatch(/text-transform:\s*uppercase/);
});

test("a shadow is a depth token or a ring", () => {
  const colour =
    "(var\\(--[\\w-]+\\)|color-mix\\(in srgb, var\\(--[\\w-]+\\) \\d+%, transparent\\))";
  const allowed = new RegExp(
    `^(var\\(--(sh-1|sh-2|sh-pop|shadow|shadow-low)\\)|inset 0 0 0 [\\d.]+px [^,]+|0 0 0 [\\d.]+px ${colour}(, var\\(--shadow-low\\))?)$`,
  );
  for (const rule of rules(css)) {
    const shadow = /box-shadow:\s*([^;]+);/
      .exec(rule.body)?.[1]
      ?.replace(/\s+/g, " ")
      .trim();
    if (shadow === undefined || shadow === "none") continue;
    expect(shadow, rule.selectors.join(", ")).toMatch(allowed);
  }
});

// Hairlines and space before boxes: the radii are the design's few, no wash
// is a gradient (a hatch is drawn with a repeating one), and no box has a bar
// down one side.
describe("the fresh design's shapes", () => {
  test("take their radius from the design's few", () => {
    const radii = [
      "0",
      "1px",
      "2px",
      "4px",
      "6px",
      "7px",
      "8px",
      "9px",
      "12px",
      "50%",
    ];
    let seen = 0;
    for (const rule of rules(fresh)) {
      const radius = /border-radius:\s*([^;]+);/.exec(rule.body)?.[1];
      if (radius === undefined) continue;
      seen += 1;
      for (const part of radius.trim().split(/\s+/)) {
        expect(radii, rule.selectors.join(", ")).toContain(part);
      }
    }
    expect(seen).toBeGreaterThan(0);
  });

  test("have no gradient but a hatch", () => {
    const plain = fresh.replace(/repeating-linear-gradient/g, "hatch");
    expect(plain).not.toMatch(/gradient/);
  });

  test("have no bar down one side of a box", () => {
    for (const rule of rules(fresh)) {
      const side = /border-(left|right)(-width)?:\s*(\d+(?:\.\d+)?)px/.exec(
        rule.body,
      );
      if (side === null) continue;
      expect(Number(side[3]), rule.selectors.join(", ")).toBeLessThanOrEqual(1);
    }
  });
});

// The review's small buttons are 32 px for a fine pointer; a finger gets 44.
test("the review's small buttons are touch-sized on a touch screen", () => {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const starts = [...text.matchAll(/@media \(pointer: coarse\) \{/g)].map(
    (m) => m.index,
  );
  const coarse = starts
    .map((at) => text.slice(at, text.indexOf("\n}", at)))
    .join("\n");
  expect(coarse).toMatch(/\.lopen-btn\s*\{[^}]*min-height:\s*44px;/);
  expect(coarse).toMatch(
    /\.lrow-under > a\s*\{[^}]*display:\s*block;[^}]*min-height:\s*44px;/,
  );
});

// Below 860 px the Issues page's rows drop their words at the end and keep
// to the window, as its reference does.
test("on a phone the issues' rows drop their tail and wrap their track's words", () => {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const narrow = [...text.matchAll(/@media \(max-width: 860px\) \{/g)]
    .map((m) => block(text.slice(m.index), /@media \(max-width: 860px\) \{/))
    .join("\n");
  expect(narrow).toMatch(
    /\.il-grid3 > \.il-tail(,[^{]*)?\s*\{[^}]*display:\s*none;/,
  );
  expect(narrow).toMatch(/\.il-earlier\s*\{[^}]*white-space:\s*normal;/);
  expect(narrow).toMatch(/\.il-keys\s*\{[^}]*display:\s*none;/);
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
  const page = /^(html|body|main)(?![\w-])|^\.(page|main|frame)(?![\w-])/;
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
  expect(found).toContain(".main");
  expect(found).toContain(".frame");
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
    '.hp-h[aria-pressed="true"]',
    '.hp-chip[aria-pressed="true"]',
    '.lg-chip[aria-pressed="true"]',
    '.lg-cols button[aria-pressed="true"]',
  ]) {
    const rule = new RegExp(
      `${selector.replace(/[\\.[\]"]/g, "\\$&")}[^{]*\\{([^}]*)\\}`,
    ).exec(forced);
    expect(rule, selector).not.toBeNull();
    expect(rule?.[1]).toMatch(/forced-color-adjust: none;/);
    expect(rule?.[1]).toMatch(/background: Highlight;/);
    expect(rule?.[1]).toMatch(/color: HighlightText;/);
  }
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

test("marks drawn in colour alone keep it under a forced palette", () => {
  for (const selector of [".pulse", ".tl-bar", ".hp-gap", ".hp-mnt"]) {
    expect(forcedAdjust(selector), selector).toBe("none");
  }
  const plain = css.replace(/\s+/g, " ");
  expect(plain).toMatch(/\.mark \{[^}]*forced-color-adjust: none;/);
  // The fresh design's charts say it where they are drawn.
  for (const selector of [".cellstrip > *", "svg.bars", ".bullet"]) {
    const [rule] = rules(fresh).filter((r) => r.selectors.includes(selector));
    expect(rule?.body, selector).toMatch(/forced-color-adjust:\s*none;/);
  }
});

test("nothing is fetched from another site", () => {
  expect(css).not.toMatch(/url\(\s*["']?\s*(https?:)?\/\//i);
  expect(html).not.toMatch(/(href|src)\s*=\s*["']?\s*(https?:)?\/\//i);
});

const FACES: [string, string, string, string][] = [
  ["Red Hat Text", "red-hat-text", "300 700", textLatin],
  ["Red Hat Text", "red-hat-text", "300 700", textLatinExt],
  ["Red Hat Display", "red-hat-display", "300 900", displayLatin],
  ["Red Hat Display", "red-hat-display", "300 900", displayLatinExt],
  ["Red Hat Mono", "red-hat-mono", "300 700", monoLatin],
  ["Red Hat Mono", "red-hat-mono", "300 700", monoLatinExt],
];

const declared = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map(
  (m) => m[1] ?? "",
);

test("the three typefaces are declared as bundled, and no other", () => {
  expect(declared).toHaveLength(FACES.length);
  for (const [at, [family, file, weights]] of FACES.entries()) {
    const part = at % 2 === 0 ? "latin" : "latin-ext";
    const face = declared.find((f) =>
      f.includes(`src: url("/fonts/${file}-${part}.woff2") format("woff2");`),
    );
    expect(face, `${file}-${part}`).toBeDefined();
    expect(face).toContain(`font-family: "${family}";`);
    expect(face).toMatch(new RegExp(`font-weight:\\s*${weights};`));
    expect(face).toMatch(/font-style:\s*normal;/);
    expect(face).toMatch(/font-display:\s*swap;/);
    // Basic Latin belongs to the first file of each, and the wider Latin to
    // the second, so that a page fetches only what it sets.
    expect(/unicode-range:[^;]*U\+0000-00FF/.test(face ?? "")).toBe(
      part === "latin",
    );
    expect(/unicode-range:[^;]*U\+0100-02BA/.test(face ?? "")).toBe(
      part === "latin-ext",
    );
  }
});

test("no weight is asked of a typeface that does not have it", () => {
  for (const rule of rules(css)) {
    const weight = /font-weight:\s*(\d+)/.exec(rule.body)?.[1];
    if (weight === undefined) continue;
    expect(Number(weight), rule.selectors.join(", ")).toBeGreaterThanOrEqual(
      300,
    );
    expect(Number(weight), rule.selectors.join(", ")).toBeLessThanOrEqual(900);
    // Red Hat Text and Mono stop at 700; only the display face goes on.
    if (Number(weight) > 700) {
      expect(rule.body, rule.selectors.join(", ")).toMatch(
        /font-family:\s*var\(--display\)/,
      );
    }
  }
});

test("text is set in Red Hat Text, headings in Display and log text in Mono", () => {
  expect(lightBody).toMatch(/--sans:\s*"Red Hat Text", system-ui, sans-serif;/);
  expect(lightBody).toMatch(
    /--display:\s*"Red Hat Display", "Red Hat Text", system-ui, sans-serif;/,
  );
  expect(lightBody).toMatch(
    /--mono:\s*"Red Hat Mono", ui-monospace, "SF Mono", monospace;/,
  );
  expect(css).not.toMatch(/geist/i);
  expect(html).not.toMatch(/geist/i);
  // Geist's stylistic set, which Red Hat has none of.
  expect(css).not.toMatch(/ss01/);
});

test("the page preloads the text and display faces and names each theme's page colour", () => {
  for (const file of ["red-hat-text-latin", "red-hat-display-latin"]) {
    expect(html).toMatch(
      new RegExp(
        `<link\\s+rel="preload"\\s+href="/fonts/${file}\\.woff2"\\s+as="font"\\s+type="font/woff2"\\s+crossorigin\\s*/>`,
      ),
    );
  }
  expect(html.match(/rel="preload"/g)).toHaveLength(2);
  expect(html).toMatch(
    new RegExp(
      `content="${TOKENS.bg[0] ?? ""}"\\s+media="\\(prefers-color-scheme: light\\)"`,
    ),
  );
  expect(html).toMatch(
    new RegExp(
      `content="${TOKENS.bg[1] ?? ""}"\\s+media="\\(prefers-color-scheme: dark\\)"`,
    ),
  );
  const app = JSON.parse(manifest) as Record<string, string>;
  expect(app.theme_color).toBe(TOKENS.bg[1]);
  expect(app.background_color).toBe(TOKENS.bg[1]);
});

test.each(FACES)("%s is a WOFF2 of at most 40 KB (%s, %s)", (...face) => {
  const file = face[3];
  const bytes = atob(file.slice(file.indexOf(",") + 1));
  expect(bytes.slice(0, 4)).toBe("wOF2");
  expect(bytes.length).toBeLessThanOrEqual(40 * 1024);
});

test("the fonts' licence ships with them", () => {
  expect(licence).toContain("SIL OPEN FONT LICENSE Version 1.1");
  expect(licence).toContain("The Red Hat Project Authors");
  for (const family of ["Red Hat Display", "Red Hat Text", "Red Hat Mono"]) {
    expect(licence).toContain(family);
  }
  expect(licence).not.toMatch(/Vercel|Geist/);
});

test("controls take their type longhand and inherit the root's features", () => {
  // The font shorthand, the browsers' own for buttons and inputs included,
  // sets the tabular figures back to normal.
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

describe("the logs", () => {
  test("wrap a long line within its own column, never past it", () => {
    const text = rulesFor(/^\.lg-txt$/)
      .map((r) => r.body)
      .join(" ");
    expect(text).toMatch(/white-space:\s*pre-wrap;/);
    expect(text).toMatch(/overflow-wrap:\s*anywhere;/);
    const line = rulesFor(/^\.lg-ln$/)
      .map((r) => r.body)
      .join(" ");
    expect(line).toMatch(/minmax\(0, 1fr\)/);
  });

  test("set Info's level in the second ink, since its grey is a mark's", () => {
    const info = rulesFor(/^\.lg-lv\.lv-info$/)
      .map((r) => r.body)
      .join(" ");
    expect(info).toMatch(/color:\s*var\(--ink2\);/);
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
