import { expect, test } from "vitest";

import { startsOpen } from "./views";

test("a host starts open when it needs the owner, or it or a service of it is chosen", () => {
  expect(startsOpen({ id: 1, needs: true }, null)).toBe(true);
  expect(startsOpen({ id: 1, needs: false }, 1)).toBe(true);
  expect(startsOpen({ id: 1, needs: true }, 1)).toBe(true);
});

test("a host that asks nothing starts folded, whichever other one is chosen", () => {
  expect(startsOpen({ id: 1, needs: false }, null)).toBe(false);
  expect(startsOpen({ id: 1, needs: false }, 2)).toBe(false);
});
