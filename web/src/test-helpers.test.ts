import { afterEach, expect, test, vi } from "vitest";

import { inZone } from "./test-helpers";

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
