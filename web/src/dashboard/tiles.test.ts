import { expect, test } from "vitest";

import { hostInitials } from "./tiles";

test.each([
  ["Home Assistant", "HA"],
  ["web-1", "W1"],
  ["web-2", "W2"],
  ["db-primary", "DP"],
  ["db-replica", "DR"],
  ["edge", "ED"],
  ["7", "7"],
  ["---", "?"],
  ["", "?"],
  ["nas_backup.local", "NB"],
  ["  spaced   out  ", "SO"],
  ["élan", "ÉL"],
  ["x".repeat(80), "XX"],
  // A numbered host takes the last digit of its number, so that a row of
  // them tells apart.
  ["web-10", "W0"],
  ["web-11", "W1"],
  ["docker-host-01", "D1"],
  ["docker-host-02", "D2"],
  ["production-web-2", "P2"],
])("%s is %s", (name, tile) => {
  expect(hostInitials(name)).toBe(tile);
});
