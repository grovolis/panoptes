import { describe, expect, test } from "vitest";

import html from "../index.html?raw";
import poppinsLicence from "../public/fonts/OFL-Poppins.txt?raw";
import licence from "../public/fonts/OFL.txt?raw";
import regularLatinExt from "../public/fonts/poppins-400-latin-ext.woff2?inline";
import regularLatin from "../public/fonts/poppins-400-latin.woff2?inline";
import mediumLatinExt from "../public/fonts/poppins-500-latin-ext.woff2?inline";
import mediumLatin from "../public/fonts/poppins-500-latin.woff2?inline";
import semiboldLatinExt from "../public/fonts/poppins-600-latin-ext.woff2?inline";
import semiboldLatin from "../public/fonts/poppins-600-latin.woff2?inline";
import boldLatinExt from "../public/fonts/poppins-700-latin-ext.woff2?inline";
import boldLatin from "../public/fonts/poppins-700-latin.woff2?inline";
import monoLatinExt from "../public/fonts/red-hat-mono-latin-ext.woff2?inline";
import monoLatin from "../public/fonts/red-hat-mono-latin.woff2?inline";
import manifest from "../public/site.webmanifest?raw";
import css from "./style.css?raw";
import {
  DELETED_CLASSES,
  ruleFor,
  rules,
  rulesMatching,
  withoutBlocks,
} from "./test-helpers";

// The design's tokens, light and dark: neutral grounds and a grey
// ramp, so that the only hues are amber, red and green, and the blue of focus.
const TOKENS = {
  ground: ["#f1f2f4", "#0c0c0e"],
  bg: ["#ffffff", "#161618"],
  "bg-card": ["#ffffff", "#1d1d20"],
  "bg-raise": ["#ffffff", "#25252a"],
  "bg-sunk": ["#f4f5f7", "#202024"],
  tile: ["#f1f2f4", "#2a2a2f"],
  track: ["#e8e9ed", "#0c0c0e"],
  canvas: ["#e6e8ec", "#09090b"],
  line: ["#e4e5e9", "#2b2b30"],
  "line-2": ["#d9dae0", "#3b3b42"],
  // A field's edge, at 3:1 on every ground.
  rim: ["#8a8a90", "#6e6e74"],
  ink: ["#111113", "#ededee"],
  "on-ink": ["#ffffff", "#111113"],
  "ink-2": ["#45454a", "#b9b9bd"],
  "ink-3": ["#64646b", "#919197"],
  // The third ink where it stands on glass, which a bar may pass under.
  "ink-3-glass": ["#64646b", "#adadb2"],
  amber: ["#f5a524", "#f5a524"],
  "amber-ink": ["#8a4b00", "#ffc56e"],
  "amber-wash": ["#fff3d9", "#3a2a0a"],
  "amber-wash-2": ["#fff7e6", "#2a1f09"],
  "amber-line": ["#f0dcb0", "#5e4715"],
  "amber-sub": ["#6b5a3c", "#cdb98f"],
  // Words set on the amber itself.
  "amber-on": ["#2b1a00", "#2b1a00"],
  red: ["#c4281c", "#ff6f61"],
  "red-wash": ["#fdecea", "#3a1614"],
  green: ["#17724a", "#55c794"],
  "green-wash": ["#e6f4ec", "#10291e"],
  d0: ["#eceef1", "#232327"],
  d1: ["#dcdee3", "#313137"],
  d2: ["#b9bbc3", "#4a4a52"],
  d3: ["#84868f", "#7b7b84"],
  d4: ["#4d4e56", "#b3b3bb"],
  d5: ["#1f1f23", "#dcdce0"],
  // The one blue: a focus ring must not be mistaken for data.
  focus: ["#2b5fd9", "#7aa2ff"],
  select: ["#f1f2f4", "#2a2a2f"],
};

// Defined for both themes but not as a hex colour: the depths, the glass, what
// lies on the timeline's canvas and what dims the page behind the box that
// jumps. The deep shadow's second layer is taller in the dark, so each theme's
// layer is there in both and clear in the other.
const OTHER = {
  shadow:
    "0 1px 2px light-dark(rgba(0, 0, 0, 0.06), rgba(0, 0, 0, 0.4)), " +
    "0 8px 24px light-dark(rgba(0, 0, 0, 0.08), transparent), " +
    "0 12px 32px light-dark(transparent, rgba(0, 0, 0, 0.45))",
  "shadow-low":
    "0 1px 3px light-dark(rgba(17, 17, 19, 0.14), rgba(0, 0, 0, 0.5))",
  "shadow-panel":
    "0 0 0 1px light-dark(rgba(17, 17, 19, 0.06), rgba(255, 255, 255, 0.06)), " +
    "0 6px 28px light-dark(rgba(17, 17, 19, 0.07), rgba(0, 0, 0, 0.45))",
  "shadow-glass":
    "0 0 0 1px light-dark(rgba(17, 17, 19, 0.07), rgba(255, 255, 255, 0.08)), " +
    "0 8px 36px light-dark(rgba(17, 17, 19, 0.16), rgba(0, 0, 0, 0.6))",
  glass: "light-dark(rgba(250, 250, 251, 0.8), rgba(26, 26, 30, 0.74))",
  "canvas-track":
    "light-dark(rgba(255, 255, 255, 0.62), rgba(255, 255, 255, 0.045))",
  "canvas-line":
    "light-dark(rgba(17, 17, 19, 0.07), rgba(255, 255, 255, 0.07))",
  veil: "light-dark(rgba(0, 0, 0, 0.35), rgba(0, 0, 0, 0.55))",
};

// The names and scales of the designs before this one, some of which stood on
// these tokens as aliases while the pages were rebuilt. None is defined or used.
const GONE = [
  // The headings' own face, before one typeface set everything.
  "display",
  // The sidebar's ground.
  "bg-side",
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

// One theme's side of every token written as a pair of hex colours.
function colours(body: string, side: 0 | 1): Map<string, string> {
  const found = new Map<string, string>();
  for (const [, name, ...pair] of body.matchAll(
    /--([\w-]+):\s*light-dark\(\s*(#[0-9a-f]{6})\s*,\s*(#[0-9a-f]{6})\s*\)\s*;/gi,
  )) {
    const value = pair[side];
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
      // A long value is wrapped by the formatter, inside its parentheses too.
      found.set(
        name,
        value
          .replace(/\s+/g, " ")
          .replace(/\( | (?=\))/g, (gap) => gap.trim())
          .trim(),
      );
    }
  }
  return found;
}

// The stylesheet without its block of tokens: every rule of the app.
const tokensBody = block(css, /^:root\s*\{/m);
const sheet = css.replace(tokensBody, "");
const light = colours(tokensBody, 0);
const dark = colours(tokensBody, 1);
// The owner's choice in this browser, which the root carries.
const chosenLight = block(css, /^:root\[data-theme="light"\]\s*\{/m);
const chosenDark = block(css, /^:root\[data-theme="dark"\]\s*\{/m);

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

const GROUNDS = ["bg", "bg-sunk", "bg-raise"];

const FLOORS: [string, string, number][] = [
  // The three inks are all text, on every ground the pages have.
  ...["ink", "ink-2", "ink-3"].flatMap((fg): [string, string, number][] =>
    GROUNDS.map((bg) => [fg, bg, 4.5]),
  ),
  // A chosen row keeps its two darker inks.
  ["ink", "select", 4.5],
  ["ink-2", "select", 4.5],
  // And on the grounds of the panels: the page behind them, a card, an icon
  // tile and a well.
  ...["ink", "ink-2", "ink-3"].flatMap((fg): [string, string, number][] =>
    ["ground", "bg-card", "tile", "bg-sunk"].map((bg) => [fg, bg, 4.5]),
  ),
  // The track of a set of choices holds words and their counts.
  ["ink-2", "track", 4.5],
  ["ink-3", "track", 4.5],
  ["focus", "track", 3],
  ["on-ink", "ink", 4.5],
  // The count of suggestions in the bar.
  ["ink-2", "line", 4.5],
  // The card of what needs the owner, its head and its words.
  ["amber-ink", "amber-wash-2", 4.5],
  ["amber-sub", "amber-wash-2", 4.5],
  // A log line of an issue that needs the owner: its time and its level.
  ["ink-3", "amber-wash-2", 4.5],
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
  // Marks and edges that carry meaning need 3:1: the focus ring and a
  // field's edge on each ground, the mark of what is ongoing and the bars of
  // a chart, and the ramp's two darkest steps on its lightest. The amber mark
  // is not held to it in the light theme, where the design keeps the amber
  // bright: its word always stands beside it.
  ...GROUNDS.map((bg): [string, string, number] => ["focus", bg, 3]),
  ...GROUNDS.map((bg): [string, string, number] => ["rim", bg, 3]),
  // The same on the page behind the panels and on a card, where the colours
  // of a state, a field and the ring stand as well.
  ...["ground", "bg-card"].flatMap((bg): [string, string, number][] => [
    ["amber-ink", bg, 4.5],
    ["red", bg, 4.5],
    ["green", bg, 4.5],
    ["focus", bg, 3],
    ["rim", bg, 3],
  ]),
  ["d3", "bg", 3],
  ["d3", "bg-raise", 3],
  ["d4", "d0", 3],
  ["d5", "d0", 3],
];

// A colour with an alpha, laid over a solid one.
function over(rgb: number[], alpha: number, under: string): string {
  return rgb.reduce((hex, channel, i) => {
    const below = parseInt(under.slice(1 + i * 2, 3 + i * 2), 16);
    const mixed = Math.round(alpha * channel + (1 - alpha) * below);
    return hex + mixed.toString(16).padStart(2, "0");
  }, "#");
}

// Each theme's side of the glass, as its channels and its alpha.
const GLASS = [
  ...(properties(tokensBody).get("glass") ?? "").matchAll(/rgba\(([^)]+)\)/g),
].map(([, inside]) => (inside ?? "").split(",").map(Number));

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

  // Words on glass are read whatever passes under it: the canvas, a grey bar
  // or an amber one.
  test.each(
    ["ink", "ink-2", "ink-3-glass"].flatMap((fg) =>
      ["canvas", "d3", "amber"].map((under): [string, string] => [fg, under]),
    ),
  )("%s on the glass over %s reaches 4.5:1", (fg, under) => {
    const [r = 0, g = 0, b = 0, alpha = 0] = GLASS[index] ?? [];
    const ground = over([r, g, b], alpha, theme.get(under) ?? "");
    expect(contrast(theme.get(fg) ?? "", ground)).toBeGreaterThanOrEqual(4.5);
  });

  // The ring on glass is drawn over it, whatever passes under.
  test.each(["canvas", "d3", "amber"])(
    "the focus ring on the glass over %s reaches 3:1",
    (under) => {
      const [r = 0, g = 0, b = 0, alpha = 0] = GLASS[index] ?? [];
      const ground = over([r, g, b], alpha, theme.get(under) ?? "");
      expect(contrast(theme.get("focus") ?? "", ground)).toBeGreaterThanOrEqual(
        3,
      );
    },
  );

  // The ramp runs one way, so that a darker cell always says more.
  test("the data ramp moves steadily away from the page", () => {
    const steps = ["d0", "d1", "d2", "d3", "d4", "d5"].map((name) =>
      contrast(theme.get(name) ?? "", theme.get("bg") ?? ""),
    );
    expect([...steps].sort((a, b) => a - b)).toEqual(steps);
    expect(new Set(steps).size).toBe(steps.length);
  });
});

test("the depths, the glass and the veil are as the design has them", () => {
  const found = properties(tokensBody);
  for (const [name, value] of Object.entries(OTHER)) {
    expect(found.get(name), name).toBe(value);
  }
});

test("the block of tokens defines the colours, the depths, the glass, the veil and the typefaces", () => {
  expect([...properties(tokensBody).keys()].sort()).toEqual(
    [...Object.keys(TOKENS), ...Object.keys(OTHER), "sans", "mono"].sort(),
  );
});

// Each colour is written once, as its light and dark pair, and the root's
// colour scheme picks the side: the system's, unless the owner chose one in
// this browser. So there is no second copy of the dark values to drift.
describe("the theme", () => {
  test("follows the system when nothing is chosen", () => {
    expect(tokensBody).toMatch(/color-scheme:\s*light dark;/);
    expect(html).toMatch(/<meta name="color-scheme" content="light dark" \/>/);
  });

  test("is light or dark when the root says so, and nothing else changes", () => {
    expect(properties(chosenLight).size).toBe(0);
    expect(properties(chosenDark).size).toBe(0);
    expect(chosenLight.replace(/\s+/g, " ").trim()).toBe(
      "color-scheme: light;",
    );
    expect(chosenDark.replace(/\s+/g, " ").trim()).toBe("color-scheme: dark;");
  });

  test("has no other source of the dark values", () => {
    expect(css).not.toMatch(/prefers-color-scheme/);
    expect(css.match(/data-theme/g)).toHaveLength(2);
    expect(css.match(/color-scheme:/g)).toHaveLength(3);
    // Every colour token is a pair, so the theme cannot miss one.
    for (const name of Object.keys(TOKENS)) {
      expect(properties(tokensBody).get(name), name).toMatch(/^light-dark\(/);
    }
  });
});

describe("the names of the design before this one", () => {
  test("are neither defined nor used", () => {
    for (const name of GONE) {
      expect(Object.keys(TOKENS), name).not.toContain(name);
      expect(css, name).not.toMatch(new RegExp(`--${name}(?![\\w-])`));
    }
  });

  test("leave no property but the tokens, and no use of one that is not defined", () => {
    // The one exception is the third ink on the glass, tested by itself.
    const set = rules(sheet)
      .filter((rule) => properties(`${rule.body};`).size > 0)
      .map((rule) => [rule.selectors, [...properties(rule.body)]]);
    expect(set).toEqual([
      [[".glass", ".round.glass"], [["ink-3", "var(--ink-3-glass)"]]],
    ]);
    const defined = [...properties(tokensBody).keys()];
    for (const [, name] of sheet.matchAll(/var\(--([\w-]+)/g)) {
      expect(defined, name).toContain(name);
    }
  });
});

test("whatever stands on glass takes the third ink that is read there", () => {
  for (const selector of [".glass", ".round.glass"]) {
    expect(ruleFor(selector), selector).toMatch(
      /--ink-3:\s*var\(--ink-3-glass\);/,
    );
  }
});

test("glass is on the glass alone, and is solid where it cannot be seen through", () => {
  const glass = rules(css).filter((rule) => /backdrop-filter/.test(rule.body));
  expect(glass.length).toBeGreaterThan(0);
  for (const rule of glass) {
    for (const selector of rule.selectors) {
      expect(selector).toMatch(/^\.(glass|round\.glass)$/);
    }
  }
  expect(css).toMatch(
    /@media \(prefers-reduced-transparency: reduce\)\s*{\s*\.glass,\s*\.round\.glass\s*{[^}]*background:\s*var\(--bg\)/,
  );
  expect(css).toMatch(
    /@supports not \(backdrop-filter: blur\(1px\)\)\s*{\s*\.glass,\s*\.round\.glass\s*{[^}]*background:\s*var\(--bg\)/,
  );
});

test("the stylesheet writes no colour of its own", () => {
  const plain = sheet.replace(/\/\*[\s\S]*?\*\//g, "");
  expect(plain).not.toMatch(/#[0-9a-f]{3,8}\b/i);
  expect(plain).not.toMatch(/\b(rgba?|hsla?)\(/);
});

// The sizes the design sets type in.
const SIZES = [
  "11.5",
  "12",
  "12.5",
  "13",
  "13.5",
  "14",
  "15",
  "17",
  "18",
  "19",
  "20",
  "22",
  "26",
  "29",
  "36",
];

test("every font size is on the scale", () => {
  const found = rules(sheet);
  expect(found.length).toBeGreaterThan(0);
  for (const rule of found) {
    // A relative size would slip past the scale, so it is refused outright.
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(
      /font(-size)?:\s*[^;]*?\d(em|rem)\b/,
    );
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body)?.[1];
    if (size === undefined) continue;
    expect(SIZES, rule.selectors.join(", ")).toContain(size);
  }
});

test("text is never smaller than the design allows", () => {
  // Small text is 12 px, and only a chart's ticks, a key's name and a count
  // in the bar or on the amber go down to 11.5.
  const small = [
    "svg.bars text",
    ".key",
    ".iss-hours .hour",
    ".pillnav .n",
    ".pillnav .n.hot",
    ".tabs .n.hot",
    ".tl-hour",
  ];
  for (const rule of rules(sheet)) {
    const size = /font-size:\s*(\d+(?:\.\d+)?)px/.exec(rule.body);
    if (size === null || Number(size[1]) >= 12) continue;
    expect(Number(size[1])).toBe(11.5);
    for (const selector of rule.selectors) {
      expect(small, `${selector} at ${size[1] ?? ""} px`).toContain(selector);
    }
  }
});

// The font shorthand resets what it does not name, so only the root uses it.
// Poppins has no figures of one width to ask for.
test("type is set longhand", () => {
  for (const rule of rules(sheet)) {
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(/(^|[\s;])font:/);
  }
  expect(tokensBody).toMatch(/font:\s*400 14px\/1\.45 var\(--sans\);/);
  expect(css).not.toMatch(/font-variant-numeric:\s*tabular-nums/);
});

test("no uppercase labels", () => {
  expect(css).not.toMatch(/text-transform:\s*uppercase/);
});

test("a shadow is a depth token or a ring", () => {
  const colour =
    "(var\\(--[\\w-]+\\)|color-mix\\(in srgb, var\\(--[\\w-]+\\) \\d+%, transparent\\))";
  const allowed = new RegExp(
    `^(var\\(--(shadow|shadow-low|shadow-panel|shadow-glass)\\)|inset 0 0 0 [\\d.]+px [^,]+|0 0 0 [\\d.]+px ${colour}(, var\\(--shadow-low\\))?)$`,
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
describe("the shapes", () => {
  test("take their radius from the design's few", () => {
    const radii = [
      "0",
      "2px",
      "3px",
      "4px",
      "5px",
      "6px",
      "9px",
      "10px",
      "12px",
      "14px",
      "20px",
      "24px",
      "999px",
      "50%",
    ];
    let seen = 0;
    for (const rule of rules(sheet)) {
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
    // A mask paints nothing: it fades a row of tabs at the edge it goes on.
    const plain = sheet
      .replace(/repeating-linear-gradient/g, "hatch")
      .replace(/mask-image: linear-gradient\(/g, "mask-image: fade(");
    expect(plain).not.toMatch(/gradient/);
  });

  test("have no bar down one side of a box", () => {
    // A select's chevron is two borders of a small square, turned.
    const chevrons = [".select-box::after", ".pick-box::after"];
    for (const rule of rules(sheet)) {
      if (rule.selectors.every((s) => chevrons.includes(s))) continue;
      const side = /border-(left|right)(-width)?:\s*(\d+(?:\.\d+)?)px/.exec(
        rule.body,
      );
      if (side === null) continue;
      expect(Number(side[3]), rule.selectors.join(", ")).toBeLessThanOrEqual(1);
    }
  });
});

test("no rule is left for a class the redesign deleted", () => {
  for (const name of DELETED_CLASSES) {
    expect(css, name).not.toMatch(new RegExp(`\\.${name}(?![\\w-])`));
  }
});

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

test("no triangle is drawn with borders", () => {
  for (const rule of rules(css)) {
    // Two opposite sides left transparent: an underline has only one.
    const clear = (side: string) =>
      new RegExp(`border-${side}:\\s*[\\d.]+px solid transparent`).test(
        rule.body,
      );
    const triangle =
      (clear("top") && clear("bottom")) || (clear("left") && clear("right"));
    expect(triangle, rule.selectors.join(", ")).toBe(false);
  }
});

test("a pressed toggle keeps its state under a forced palette", () => {
  for (const selector of [
    '.seg button[aria-pressed="true"]',
    '.chat-scope button[aria-pressed="true"]',
    ".chip.on",
  ]) {
    const body = forcedRules()
      .filter((rule) => rule.selectors.includes(selector))
      .map((rule) => rule.body)
      .join(" ");
    expect(body, selector).toMatch(/forced-color-adjust: none;/);
    expect(body, selector).toMatch(/background: Highlight;/);
    expect(body, selector).toMatch(/color: HighlightText;/);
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

test("no later rule takes the selection's colours back under a forced palette", () => {
  // A rule in a block weighs what it weighs outside it, so the forced one must
  // come after the one that gives the ground.
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  let seen = 0;
  for (const { selectors, body } of forcedRules()) {
    if (!/background: Highlight;/.test(body)) continue;
    for (const selector of selectors) {
      seen += 1;
      const last = [...plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
        .filter(
          ([, list, inside]) =>
            /background: /.test(inside ?? "") &&
            (list ?? "").split(",").some((one) => one.trim() === selector),
        )
        .at(-1);
      expect(last?.[2], selector).toMatch(/background: Highlight;/);
    }
  }
  expect(seen).toBeGreaterThan(0);
});

test("a chosen row's state, chip and wash are read on the selection's ground", () => {
  const found = (selector: string) =>
    forcedRules()
      .filter((rule) => rule.selectors.includes(selector))
      .map((rule) => rule.body)
      .join(" ");
  // The amber wash is the more specific, and would stay under the white words.
  expect(found('.tl-event[aria-current="true"]:has(.s-needs)')).toMatch(
    /background: Highlight;/,
  );
  // A pressed choice's count is in the third ink otherwise.
  expect(found('.seg button[aria-pressed="true"] *')).toMatch(
    /color: HighlightText;/,
  );
  for (const row of [".issues tr.sel", '.tl-event[aria-current="true"]']) {
    expect(found(`${row} .state`), row).toMatch(/color: HighlightText;/);
    expect(found(`${row} .chip`), row).toMatch(
      /border-color: HighlightText; background: Highlight; color: HighlightText;/,
    );
  }
});

test("what the keyboard reaches in the split view is not cut at an edge nor hidden", () => {
  // The ring is 4 px outside what holds the focus, and the pane's head and a
  // table's stay over what scrolls under them.
  expect(ruleFor(".page.split > .list")).toMatch(/scroll-padding: 48px 0 8px;/);
  expect(ruleFor(".pane")).toMatch(/scroll-padding: 96px 0 8px;/);
  const phone = [
    ...css.matchAll(/@media \(max-width: 820px\) \{([\s\S]*?)\n\}/g),
  ]
    .map((found) => found[1] ?? "")
    .join("\n");
  // Under a pane that covers the whole screen nothing takes the focus unseen.
  for (const part of [".masthead", ".tabbar", ".page.split > :not(.pane)"]) {
    const rule = rules(phone).find((one) =>
      one.selectors.includes(`:root:has(.page.split > .pane) ${part}`),
    );
    expect(rule?.body, part).toMatch(/visibility: hidden;/);
  }
  // But what the page says there is still said: a status line is no Tab stop,
  // and what is hidden is not announced.
  const said = rules(phone.replace(/\s+/g, " ")).find((one) =>
    one.selectors.includes(
      ':root:has(.page.split > .pane) .page.split > :not(.pane) :is([aria-live], [role="status"])',
    ),
  );
  expect(said?.body).toMatch(/visibility: visible;/);
});

test("on a phone the verdict, which has no panel there, is given no edge under a forced palette", () => {
  const phone = block(
    css,
    /@media \(forced-colors: active\) and \(max-width: 820px\)\s*\{/,
  );
  const [told] = rules(phone).filter((rule) =>
    rule.selectors.includes(".today .told"),
  );
  expect(told?.body).toMatch(/border: 0;/);
});

test("on the narrowest phones the digests' cells give their room to their words", () => {
  const narrowest = [...css.matchAll(/@media \(max-width: 359px\)\s*\{/g)]
    .map((found) => block(css.slice(found.index), /@media[^{]*\{/))
    .join("\n");
  const [cell] = rules(narrowest).filter((rule) =>
    rule.selectors.includes(".dg-table :is(th, td)"),
  );
  expect(cell?.body).toMatch(/padding-right: 6px;\s*padding-left: 6px;/);
});

test("on a touch screen a link that stands by itself is a 44 px target", () => {
  const coarse = [...css.matchAll(/@media \(pointer: coarse\) \{/g)]
    .map((found) => block(css.slice(found.index), /@media[^{]*\{/))
    .join("\n");
  const said = (selector: string) =>
    rules(coarse)
      .filter((rule) => rule.selectors.includes(selector))
      .map((rule) => rule.body)
      .join(" ");
  expect(said(".masthead .brand")).toMatch(/min-height: 44px;/);
  // The room is taken from around the words, so that nothing moves.
  for (const selector of [
    ".today .need h3 a",
    ".pane dd > a",
    ".hs-host h3 > .hs-name",
    ".hs-open",
    ".hs-issues a",
    ".tuning :is(th, td, li) > a:not(.btn, .chip)",
  ]) {
    const [, room] = /padding: (\d+)px 0;/.exec(said(selector)) ?? [];
    expect(Number(room), selector).toBeGreaterThanOrEqual(9);
    expect(said(selector), selector).toMatch(
      new RegExp(`margin: -${room ?? ""}px 0;`),
    );
  }
});

test("what is told from the page by its ground alone has an edge under a forced palette", () => {
  const edged = forcedRules()
    .filter((rule) => /border: 1px solid CanvasText;/.test(rule.body))
    .flatMap((rule) => rule.selectors);
  for (const selector of [
    ".panel",
    ".well",
    ".emblem",
    ".glass",
    ".toast",
    ".tip",
    ".error",
    ".gate-warn",
    ".gate-note",
  ]) {
    expect(edged, selector).toContain(selector);
  }
});

test("marks drawn in colour alone keep it under a forced palette", () => {
  // Each says it where it is drawn.
  for (const selector of [
    ".state > .mark",
    ".tl-mark",
    ".tl-swatch",
    ".cellstrip > *",
    "svg.bars",
    ".bullet",
  ]) {
    const [rule] = rules(sheet).filter((r) => r.selectors.includes(selector));
    expect(rule?.body, selector).toMatch(/forced-color-adjust:\s*none;/);
  }
});

test("nothing is fetched from another site", () => {
  expect(css).not.toMatch(/url\(\s*["']?\s*(https?:)?\/\//i);
  expect(html).not.toMatch(/(href|src)\s*=\s*["']?\s*(https?:)?\/\//i);
});

const FACES: [string, string, string, string][] = [
  ["Poppins", "poppins-400", "400", regularLatin],
  ["Poppins", "poppins-400", "400", regularLatinExt],
  ["Poppins", "poppins-500", "500", mediumLatin],
  ["Poppins", "poppins-500", "500", mediumLatinExt],
  ["Poppins", "poppins-600", "600", semiboldLatin],
  ["Poppins", "poppins-600", "600", semiboldLatinExt],
  ["Poppins", "poppins-700", "700", boldLatin],
  ["Poppins", "poppins-700", "700", boldLatinExt],
  ["Red Hat Mono", "red-hat-mono", "300 700", monoLatin],
  ["Red Hat Mono", "red-hat-mono", "300 700", monoLatinExt],
];

const declared = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map(
  (m) => m[1] ?? "",
);

test("the two typefaces are declared as bundled, and no other", () => {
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
  for (const rule of rules(sheet)) {
    // A face declares what it holds; the rules are what asks for it.
    if (rule.selectors.includes("@font-face")) continue;
    const weight = /font-weight:\s*(\d+)/.exec(rule.body)?.[1];
    if (weight === undefined) continue;
    expect(["400", "500", "600", "700"], rule.selectors.join(", ")).toContain(
      weight,
    );
  }
});

test("text is set in Poppins and log text in Red Hat Mono", () => {
  expect(tokensBody).toMatch(/--sans:\s*"Poppins", system-ui, sans-serif;/);
  expect(tokensBody).toMatch(
    /--mono:\s*"Red Hat Mono", ui-monospace, "SF Mono", monospace;/,
  );
  expect(css).not.toMatch(/geist/i);
  expect(html).not.toMatch(/geist/i);
  // Geist's stylistic set, which neither face has.
  expect(css).not.toMatch(/ss01/);
});

test("the page preloads the regular and semibold faces and names each theme's page colour", () => {
  for (const file of ["poppins-400-latin", "poppins-600-latin"]) {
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
  // The page behind the panels, shown while an installed app opens.
  expect(app.background_color).toBe(TOKENS.ground[1]);
});

test.each(FACES)("%s is a WOFF2 of at most 40 KB (%s, %s)", (...face) => {
  const file = face[3];
  const bytes = atob(file.slice(file.indexOf(",") + 1));
  expect(bytes.slice(0, 4)).toBe("wOF2");
  expect(bytes.length).toBeLessThanOrEqual(40 * 1024);
});

test("the fonts' licence ships with them", () => {
  for (const text of [licence, poppinsLicence]) {
    expect(text).toMatch(/SIL OPEN FONT LICENSE Version 1\.1/i);
    expect(text).not.toMatch(/Vercel|Geist/);
  }
  expect(licence).toContain("The Red Hat Project Authors");
  expect(licence).toContain("Red Hat Mono");
  expect(poppinsLicence).toContain("The Poppins Project Authors");
});

test("controls take their type longhand", () => {
  // The font shorthand resets what it does not name.
  for (const rule of rules(css)) {
    if (!rule.selectors.some((s) => /^(\.btn|\.input|\.tok)$/.test(s)))
      continue;
    expect(rule.body, rule.selectors.join(", ")).not.toMatch(/(^|[\s;])font:/);
  }
  // Neither face has figures or a set to ask for.
  expect(css).not.toMatch(/font-(feature-settings|variant-numeric)/);
});

describe("the select", () => {
  const own = rulesMatching(/^\.select$/);
  const base = own.find((rule) => /min-height:\s*38px/.test(rule.body));

  test("is the text field's box with its chevron drawn by the CSS", () => {
    expect(base).toBeDefined();
    const body = base?.body ?? "";
    expect(body).toMatch(/appearance:\s*none;/);
    expect(body).toMatch(/border:\s*1px solid var\(--rim\);/);
    expect(body).toMatch(/border-radius:\s*12px;/);
    expect(body).toMatch(/background:\s*var\(--bg-raise\);/);
    expect(body).not.toMatch(/box-shadow/);
    // Room at the right for the chevron.
    expect(body).toMatch(/padding:\s*0 36px 0 14px;/);
  });

  test("has the text field's focus ring and disabled look", () => {
    const focus = rulesMatching(/^\.select:focus$/);
    expect(focus.map((r) => r.body).join(" ")).toMatch(
      /outline:\s*2px solid var\(--focus\);/,
    );
    const disabled = rulesMatching(/^\.select:disabled$/);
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
    const box = rulesMatching(/^\.select-box::after$/);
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
    expect(supports).toMatch(/var\(--shadow\)/);
    expect(supports).toMatch(/var\(--bg-raise\)/);
    expect(supports).toMatch(/::picker-icon[^{]*\{[^}]*display:\s*none;/);
  });
});

describe("the sentence's select", () => {
  test("has a chevron after the value and no box", () => {
    const chevron = rulesMatching(/^\.pick-box::after$/);
    expect(chevron.length).toBeGreaterThan(0);
    const body = chevron.map((r) => r.body).join(" ");
    expect(body).toMatch(/border-right:\s*[\d.]+px solid currentcolor;/i);
    expect(body).toMatch(/border-bottom:\s*[\d.]+px solid currentcolor;/i);
    const pick = rulesMatching(/^\.pick$/).find((r) =>
      /appearance/.test(r.body),
    );
    expect(pick?.body).toMatch(/border:\s*0;/);
    // Room for the chevron after the value and none before it.
    expect(pick?.body).toMatch(/padding:\s*0 16px 0 0;/);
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

describe("nothing moves down as a pane opens beside a list", () => {
  test("the pane has its width from the first frame: no width is animated, and any motion of the pane waits on the owner's leave", () => {
    for (const rule of rules(css)) {
      expect(rule.body, rule.selectors.join(", ")).not.toMatch(
        /transition(-property)?\s*:[^;]*\b(width|all|grid-template-columns)\b/,
      );
    }
    for (const frames of css.matchAll(
      /@keyframes[^{]+\{((?:[^{}]*\{[^}]*\})*)/g,
    )) {
      expect(frames[1]).not.toMatch(/\bwidth\s*:/);
    }
    // The pane moves only where the system has not asked for less motion.
    const still = withoutBlocks(
      css,
      "@media (prefers-reduced-motion: no-preference)",
    );
    for (const rule of rules(still)) {
      if (!rule.selectors.some((s) => /\.pane(?![\w-])/.test(subject(s)))) {
        continue;
      }
      expect(rule.body, rule.selectors.join(", ")).not.toMatch(
        /\b(animation|transition)\s*:/,
      );
    }
  });

  test("the Issues list keeps one line for its search and filters and cuts what does not fit", () => {
    const tools = rulesMatching(/^\.iss-tools$/)[0]?.body ?? "";
    expect(tools).not.toMatch(/flex-wrap:\s*wrap/);
    expect(rulesMatching(/^\.iss-cut$/)[0]?.body).toMatch(
      /overflow: hidden;[\s\S]*text-overflow: ellipsis;[\s\S]*white-space: nowrap;/,
    );
    expect(rulesMatching(/^\.issues td\.iss-name$/)[0]?.body).toMatch(
      /max-width: 0;/,
    );
    // The folded filters open over the rows, never in their way.
    expect(rulesMatching(/^\.iss-fold-panel$/)[0]?.body).toMatch(
      /position: absolute;/,
    );
  });

  test("a host's services keep each row to one line, and what stands over the hosts spans the pane beside them", () => {
    expect(rulesMatching(/^\.hs-table \.hs-cut$/)[0]?.body).toMatch(
      /white-space: nowrap;/,
    );
    // An ellipsis is drawn for a block's own words, never for a flex box's,
    // so in a chip a state is a block and its mark is spaced by a margin.
    const state = ruleFor(".hs .chip > .state");
    expect(state).toMatch(/display: block;/);
    expect(state).not.toMatch(/white-space|overflow/);
    expect(ruleFor(".hs .chip > .state > .mark")).toMatch(/margin-right: 6px;/);
    expect(ruleFor(".chip > :not(.icon, .mark)")).toMatch(
      /overflow: hidden;[\s\S]*text-overflow: ellipsis;[\s\S]*white-space: nowrap;/,
    );
    // Empty cells would be lost on the chosen row's ground.
    expect(ruleFor(":where(.hs-sel) .cellstrip > *")).toMatch(
      /background: var\(--bg-card\);/,
    );
    // Opening a pane then moves nothing of the heading and its choices.
    expect(rulesMatching(/^\.hs-top$/)[0]?.body).toMatch(
      /grid-column: 1 \/ -1;/,
    );
  });
});
