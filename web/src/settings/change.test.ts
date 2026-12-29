import { expect, test, vi } from "vitest";

import { change, changeInTime } from "./change";

const CHANNELS = "/api/settings/notifications/channels";

test("only a change that takes its turn has an end, and what asked is told nothing", async () => {
  vi.useFakeTimers();
  const signals: (AbortSignal | null | undefined)[] = [];
  vi.stubGlobal("fetch", (_: string, init: RequestInit) => {
    signals.push(init.signal);
    return new Promise(() => undefined);
  });
  const told = vi.fn();
  change("POST", CHANNELS, {}).then(told, told);
  changeInTime("POST", CHANNELS, {}).then(told, told);
  await vi.advanceTimersByTimeAsync(600_000);
  expect(signals.map((signal) => signal?.aborted)).toEqual([undefined, true]);
  expect(told).not.toHaveBeenCalled();
});
