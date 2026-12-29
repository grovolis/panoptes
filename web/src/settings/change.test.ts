import { expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import { change, changeInTime } from "./change";

const CHANNELS = "/api/settings/notifications/channels";

test("only a change that takes its turn has an end", async () => {
  vi.useFakeTimers();
  const fetched = stubApi({ [`POST ${CHANNELS}`]: { hang: true } });
  const ended: string[] = [];
  void change("POST", CHANNELS, {}).catch(() => ended.push("change"));
  void changeInTime("POST", CHANNELS, {}).catch(() => ended.push("in time"));
  await vi.advanceTimersByTimeAsync(600_000);
  expect(ended).toEqual(["in time"]);
  expect(fetched.calls).toHaveLength(2);
});
