import { afterEach, expect, test, vi } from "vitest";

import { amberOrRedIn, inZone } from "./test-helpers";

afterEach(() => {
  vi.unstubAllEnvs();
});

test("a zone is used only while it is read, and the caller's own stubs stay", () => {
  vi.stubEnv("PANOPTES_EXAMPLE", "kept");
  vi.stubEnv("TZ", "Asia/Kolkata");
  const at = Date.UTC(2026, 11, 3, 22, 47);
  expect(inZone("Europe/London", () => new Date(at).getHours())).toBe(22);
  expect(import.meta.env.PANOPTES_EXAMPLE).toBe("kept");
  expect(import.meta.env.TZ).toBe("Asia/Kolkata");
  expect(new Date(at).getHours()).toBe(4);
});

test("what is painted in amber or red is found by the rules that paint it", () => {
  const root = document.createElement("div");
  document.body.append(root);
  root.innerHTML =
    '<span class="state s-quiet"><i class="mark"></i>Quiet</span>' +
    '<div class="cellstrip"><i class="v3"></i></div>' +
    '<input class="input" /><p class="sub"></p>';
  // A field's amber is only for one that was refused.
  expect(amberOrRedIn(root)).toEqual([]);
  root.innerHTML =
    '<span class="state s-needs"><i class="mark"></i>Needs you</span>' +
    '<div class="cellstrip"><i class="a2"></i><i class="down"></i></div>' +
    '<input class="input" aria-invalid="true" /><p class="gate-warn"></p>';
  expect(amberOrRedIn(root)).toEqual([
    '.input[aria-invalid="true"]',
    ".s-needs",
    ".s-needs > .mark",
    ".cellstrip .a2",
    ".cellstrip .down",
    ".gate-warn",
    ".gate-warn::before",
  ]);
  root.remove();
});
