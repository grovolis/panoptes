import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { keep, kept } from "../kept";
import {
  fill,
  held,
  press,
  saveSentence,
  signedInRoutes,
  stubApi,
} from "../test-helpers";
import { inTurn } from "../unsaved";

type Routes = Parameters<typeof stubApi>[0];

const VALUES = {
  interval_seconds: 300,
  triage_min_level: 30,
  triage_samples: 3,
  samples_first: 3,
  samples_recent: 3,
  escalation_multiple: 5,
  triage_max_groups: 25,
  triage_first_sightings: false,
  triage_context_lines: 0,
  min_level: 30,
};

const pipeline = {
  values: VALUES,
  defaults: VALUES,
  bounds: {
    interval_seconds: [30, 86400],
    triage_min_level: [10, 50],
    triage_samples: [1, 20],
    samples_first: [1, 20],
    samples_recent: [1, 20],
    escalation_multiple: [1, 1000],
    triage_max_groups: [1, 500],
    triage_context_lines: [0, 5],
    min_level: [10, 50],
  },
  after_restart: [],
};

function preview(overrides: Record<string, unknown> = {}) {
  return {
    body: {
      window_hours: 24,
      recorded: {
        runs: 288,
        triaged: 4,
        cost_usd: "0.012000",
        cost_known: true,
      },
      current: { groups: 6, requests: 4, cost_usd: "0.000900" },
      presets: {
        frugal: { groups: 3, requests: 2, cost_usd: "0.000420" },
        balanced: { groups: 6, requests: 4, cost_usd: "0.000900" },
        thorough: { groups: 12, requests: 6, cost_usd: "0.004000" },
      },
      cost_unknown: null,
      ...overrides,
    },
  };
}

function model(privacy: "standard" | "strict" = "standard") {
  return { body: { privacy } };
}

async function open(routes: Routes = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/volume": { body: { preset: "balanced" } },
      "GET /api/settings/pipeline": { body: pipeline },
      "GET /api/settings/model": model(),
      "GET /api/settings/volume/preview": preview(),
      ...routes,
    }),
  );
  window.history.replaceState(null, "", "/settings/volume");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Volume and privacy" });
  await screen.findByRole("radio", { name: "Frugal" });
  return fetched;
}

test("shows the four choices with the current one selected", async () => {
  await open({ "GET /api/settings/volume": { body: { preset: "custom" } } });
  const names = screen
    .getAllByRole("radio")
    .slice(0, 4)
    .map((r) => r.getAttribute("aria-labelledby"))
    .map((id) => document.getElementById(id ?? "")?.textContent);
  expect(names).toEqual(["Frugal", "Balanced (default)", "Thorough", "Custom"]);
  expect(screen.getByRole("radio", { name: "Custom" })).toBeChecked();
  expect(screen.getByRole("radio", { name: "Frugal" })).not.toBeChecked();
  expect(
    screen.getByRole("radio", { name: "Frugal" }),
  ).toHaveAccessibleDescription(
    expect.stringContaining(
      "Errors and health problems, every 15 minutes. Warnings are counted in the digest only.",
    ) as string,
  );
  expect(screen.getByText("Your own values, below.")).toBeInTheDocument();
});

test("chooses a preset", async () => {
  const fetched = await open({
    "PUT /api/settings/volume": {
      body: {
        ...pipeline,
        preset: "frugal",
        values: { ...VALUES, interval_seconds: 900 },
      },
    },
  });
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  expect(await screen.findByText("Frugal is set.")).toBeInTheDocument();
  expect(screen.queryByText(/restarts/)).not.toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/volume")[0]?.body).toEqual({
    preset: "frugal",
  });
  expect(screen.getByRole("radio", { name: "Frugal" })).toBeChecked();
  expect(screen.getByLabelText("Seconds between runs")).toHaveValue(900);
  expect(
    screen.getByLabelText("Most issues sent to the model in a run"),
  ).toHaveValue(25);
});

test("says so when the hub reports a changed setting that waits for a restart", async () => {
  await open({
    "GET /api/settings/pipeline": {
      body: { ...pipeline, after_restart: ["triage_samples"] },
    },
    "PUT /api/settings/volume": {
      body: {
        ...pipeline,
        after_restart: ["triage_samples"],
        preset: "frugal",
        values: { ...VALUES, triage_samples: 1 },
      },
    },
  });
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  expect(
    await screen.findByText(
      "Frugal is set. The change to sample lines sent with each issue applies after the hub restarts.",
    ),
  ).toBeInTheDocument();
});

test("shows the preview for each preset", async () => {
  await open();
  expect(
    screen.getByText(
      "As set now, the last 24 hours sent 4 issues to the model in 288 runs, for $0.01.",
    ),
  ).toBeInTheDocument();
  const frugal = screen.getByRole("radio", { name: "Frugal" });
  expect(frugal).toHaveAccessibleDescription(
    expect.stringContaining(
      "Last 24 hours: about 3 sent in 2 requests, about $0.00042.",
    ) as string,
  );
  expect(
    screen.getByText(
      "Last 24 hours: about 12 sent in 6 requests, about $0.0040.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "An estimate from what the last 24 hours recorded. Estimates leave out the one-off triage of what a host's first read found.",
    ),
  ).toBeInTheDocument();
});

test("writes an estimate under a hundredth of a cent without about", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      presets: {
        frugal: { groups: 1, requests: 1, cost_usd: "0.000040" },
        balanced: { groups: 6, requests: 4, cost_usd: "0.000900" },
        thorough: { groups: 12, requests: 6, cost_usd: "0.004000" },
      },
    }),
  });
  expect(
    screen.getByText(
      "Last 24 hours: about 1 sent in 1 request, under $0.0001.",
    ),
  ).toBeInTheDocument();
});

test("says the cost is unknown and why", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      cost_unknown: "unpriced",
      presets: {
        frugal: { groups: 3, requests: 2, cost_usd: null },
        balanced: { groups: 6, requests: 4, cost_usd: null },
        thorough: { groups: 12, requests: 6, cost_usd: null },
      },
    }),
  });
  expect(
    await screen.findByText(
      "Last 24 hours: about 3 sent in 2 requests, cost unknown: the model has no known price.",
    ),
  ).toBeInTheDocument();
});

test("says when no provider is set up", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      cost_unknown: "no_provider",
      presets: {
        frugal: { groups: 1, requests: 1, cost_usd: null },
        balanced: { groups: 1, requests: 1, cost_usd: null },
        thorough: { groups: 1, requests: 1, cost_usd: null },
      },
    }),
  });
  expect(
    screen.getAllByText(
      "Last 24 hours: about 1 sent in 1 request, cost unknown: no model provider is set up.",
    ),
  ).toHaveLength(3);
});

test("a local model's estimate is free", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      presets: {
        frugal: { groups: 3, requests: 2, cost_usd: "0.000000" },
        balanced: { groups: 6, requests: 4, cost_usd: "0.000000" },
        thorough: { groups: 12, requests: 6, cost_usd: "0.000000" },
      },
    }),
  });
  expect(
    screen.getByText("Last 24 hours: about 3 sent in 2 requests, free."),
  ).toBeInTheDocument();
});

test("edits custom values through the pipeline route", async () => {
  const fetched = await open({
    "PATCH /api/settings/pipeline": {
      body: { ...pipeline, values: { ...VALUES, triage_samples: 5 } },
    },
    "GET /api/settings/volume": [
      { body: { preset: "balanced" } },
      { body: { preset: "custom" } },
    ],
  });
  fill("Sample lines sent with each issue", "5");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    triage_samples: 5,
  });
  expect(fetched.to("GET /api/settings/volume")).toHaveLength(2);
  expect(screen.getByRole("radio", { name: "Custom" })).toBeChecked();
});

test("the custom values' save bar says whether anything has changed", async () => {
  await open({
    "PATCH /api/settings/pipeline": {
      body: { ...pipeline, values: { ...VALUES, triage_samples: 5 } },
    },
  });
  expect(saveSentence()).toBe("");
  fill("Sample lines sent with each issue", "5");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  fill("Sample lines sent with each issue", "6");
  expect(saveSentence()).toBe("Changes are not saved yet");
});

test("Discard puts the custom values back", async () => {
  await open();
  const field = screen.getByLabelText<HTMLInputElement>(
    "Sample lines sent with each issue",
  );
  const was = field.value;
  fill("Sample lines sent with each issue", "19");
  press("Discard");
  expect(field.value).toBe(was);
  expect(saveSentence()).toBe("");
});

test("a custom value that waits for a restart is announced", async () => {
  await open({
    "GET /api/settings/pipeline": {
      body: { ...pipeline, after_restart: ["triage_samples"] },
    },
    "PATCH /api/settings/pipeline": {
      body: {
        ...pipeline,
        values: { ...VALUES, triage_samples: 5 },
        after_restart: ["triage_samples"],
      },
    },
  });
  const form = screen
    .getByLabelText("Sample lines sent with each issue")
    .closest("form") as HTMLElement;
  // The region is there before the note, so that a screen reader hears it.
  const note = within(form)
    .getAllByRole("status")
    .find((region) => region.classList.contains("set-said"));
  expect(note).toBeDefined();
  expect(note?.textContent).toBe("");
  fill("Sample lines sent with each issue", "5");
  press("Save");
  await waitFor(() => {
    expect(note).toHaveTextContent(
      "The change to sample lines sent with each issue applies after the hub restarts.",
    );
  });
  expect(note).toHaveAttribute("aria-live", "polite");
});

test("shows the hub's sentence under a custom field it refused", async () => {
  await open({
    "PATCH /api/settings/pipeline": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { triage_samples: "Must be a whole number from 1 to 20." },
      },
    },
  });
  fill("Sample lines sent with each issue", "50");
  press("Save");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Some settings are not valid.",
  );
  expect(
    screen.getByLabelText("Sample lines sent with each issue"),
  ).toHaveAttribute("aria-invalid", "true");
});

test("has a control for first sightings", async () => {
  const fetched = await open({
    "PATCH /api/settings/pipeline": {
      body: {
        ...pipeline,
        values: { ...VALUES, triage_first_sightings: true },
      },
    },
  });
  const box = screen.getByRole("checkbox", {
    name: "Also send anything a stream has never logged before",
  });
  expect(box).not.toBeChecked();
  fireEvent.click(box);
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/pipeline")[0]?.body).toEqual({
    triage_first_sightings: true,
  });
});

test("sets privacy and lists what strict does not hide", async () => {
  const fetched = await open({
    "PATCH /api/settings/model": model("strict"),
  });
  const privacy = screen.getByRole("group", { name: "Privacy" });
  expect(
    within(privacy).getByRole("radio", { name: "Standard" }),
  ).toBeChecked();
  expect(
    within(privacy).getByRole("radio", { name: "Strict" }),
  ).toHaveAccessibleDescription(
    "Secrets are removed, and addresses, hostnames, email addresses and MAC addresses are replaced with placeholders such as host-3 before a request is sent, and put back in the answer here.",
  );
  fireEvent.click(within(privacy).getByRole("radio", { name: "Strict" }));
  expect(await screen.findByText("Strict is set.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    privacy: "strict",
  });
  expect(within(privacy).getByRole("radio", { name: "Strict" })).toBeChecked();
  expect(screen.getByText("Strict does not hide:")).toBeInTheDocument();
  expect(screen.getByText(/container and image names/).textContent).toBe(
    "container and image names (web, nextcloud/server:29), except a registry host in an image's name, which is a hostname;",
  );
  expect(
    screen.getByText("Compose project and service names;"),
  ).toBeInTheDocument();
});

test("custom cannot be chosen, only made by editing", async () => {
  const fetched = await open();
  const custom = screen.getByRole("radio", { name: "Custom" });
  expect(custom).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(custom);
  expect(custom).not.toBeChecked();
  expect(fetched.to("PUT /api/settings/volume")).toHaveLength(0);
});

test("watching leaves out the preset settings", async () => {
  stubApi(signedInRoutes({ "GET /api/settings/pipeline": { body: pipeline } }));
  window.history.replaceState(null, "", "/settings/watching");
  render(<App />);
  await screen.findByLabelText("Lowest log level to look at");
  expect(
    screen.queryByLabelText("Sample lines sent with each issue"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByLabelText("Seconds between runs"),
  ).not.toBeInTheDocument();
  expect(
    within(
      screen.getByText(/The settings a volume preset sets are on/),
    ).getByRole("link", { name: "Volume and privacy" }),
  ).toHaveAttribute("href", "/settings/volume");
});

test("says one issue in one run in the singular", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      recorded: { runs: 1, triaged: 1, cost_usd: "0.012000", cost_known: true },
    }),
  });
  expect(
    screen.getByText(
      "As set now, the last 24 hours sent 1 issue to the model in 1 run, for $0.01.",
    ),
  ).toBeInTheDocument();
});

test("says the recorded cost is unknown rather than a figure", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      recorded: {
        runs: 288,
        triaged: 4,
        cost_usd: "0.000000",
        cost_known: false,
      },
    }),
  });
  expect(
    screen.getByText(
      "As set now, the last 24 hours sent 4 issues to the model in 288 runs, cost unknown.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/\$0\.00\./)).toBeNull();
});

test("says there is nothing to estimate from before the first runs", async () => {
  await open({
    "GET /api/settings/volume/preview": preview({
      recorded: { runs: 0, triaged: 0, cost_usd: "0.000000", cost_known: true },
      current: { groups: 0, requests: 0, cost_usd: "0.000000" },
      presets: {
        frugal: { groups: 0, requests: 0, cost_usd: "0.000000" },
        balanced: { groups: 0, requests: 0, cost_usd: "0.000000" },
        thorough: { groups: 0, requests: 0, cost_usd: "0.000000" },
      },
    }),
  });
  expect(
    screen.getByText(
      "Nothing recorded yet to estimate from; the estimate appears after the first runs.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/Last 24 hours/)).toBeNull();
  expect(screen.queryByText(/As set now/)).toBeNull();
  expect(
    screen.queryByText(/An estimate from what the last 24 hours recorded/),
  ).toBeNull();
});

test("shows the estimate for the settings as they are on Custom", async () => {
  await open({
    "GET /api/settings/volume": { body: { preset: "custom" } },
    "GET /api/settings/volume/preview": preview({
      current: { groups: 9, requests: 5, cost_usd: "0.002000" },
    }),
  });
  expect(
    screen.getByRole("radio", { name: "Custom" }),
  ).toHaveAccessibleDescription(
    expect.stringContaining(
      "Last 24 hours: about 9 sent in 5 requests, about $0.0020.",
    ) as string,
  );
});

test("draws the volume this session last read while it reads again", async () => {
  keep("/api/settings/volume", { preset: "balanced" });
  keep("/api/settings/pipeline", pipeline);
  keep("/api/settings/model", model().body);
  keep("/api/settings/volume/preview", preview().body);
  await open({
    "GET /api/settings/volume": { hang: true },
    "GET /api/settings/pipeline": { hang: true },
    "GET /api/settings/model": { hang: true },
    "GET /api/settings/volume/preview": { hang: true },
  });
  expect(screen.getByRole("radio", { name: /Balanced/ })).toBeChecked();
});

test("custom values nobody touched follow the hub's fresh answer, and one being edited is left", async () => {
  keep("/api/settings/volume", { preset: "balanced" });
  keep("/api/settings/pipeline", pipeline);
  keep("/api/settings/model", { privacy: "standard" });
  const late = held({
    body: {
      ...pipeline,
      values: { ...VALUES, triage_samples: 9, triage_first_sightings: true },
    },
  });
  await open({ "GET /api/settings/pipeline": late.reply });
  const samples = "Sample lines sent with each issue";
  fill(samples, "7");
  late.release();
  await waitFor(() => {
    expect(screen.getByRole("checkbox")).toBeChecked();
  });
  expect(screen.getByLabelText(samples)).toHaveValue(7);
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Discard");
  expect(screen.getByLabelText(samples)).toHaveValue(9);
});

test("a preset lets go of the answers it made old", async () => {
  await open({
    "PUT /api/settings/volume": { body: { ...pipeline, preset: "frugal" } },
  });
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await screen.findByText(/^Frugal is set\./);
  expect(kept("/api/settings/volume")).toBeUndefined();
  expect(kept("/api/settings/pipeline")).toBeUndefined();
});

test("a page the hub does not answer again behind an earlier change says that it may be old", async () => {
  const before = held({});
  void inTurn(() => before.reply.after as Promise<unknown>);
  let silent = false;
  await open({
    "GET /api/settings/pipeline": () =>
      silent ? { hang: true } : { body: pipeline },
  });
  const words = () => document.querySelector(".unsaved-place")?.textContent;
  expect(words()).toBe("Saving an earlier change…");
  vi.useFakeTimers();
  silent = true;
  before.release();
  await act(() => vi.advanceTimersByTimeAsync(30_001).then(() => undefined));
  expect(words()).toContain(
    "The hub did not answer, so this page may be out of date.",
  );
  silent = false;
  press("Try again");
  await act(() => vi.advanceTimersByTimeAsync(1).then(() => undefined));
  expect(words()).toBe("");
});

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a preset and a privacy level the hub never answered show none as chosen, so that the old one can be set", async () => {
  let silent = false;
  const read = (own: object) => () => (silent ? { hang: true } : { body: own });
  const fetched = await open({
    "GET /api/settings/volume": read({ preset: "balanced" }),
    "GET /api/settings/pipeline": read(pipeline),
    "GET /api/settings/model": read({ privacy: "standard" }),
    "PUT /api/settings/volume": [
      { hang: true },
      { body: { ...pipeline, preset: "balanced" } },
    ],
    "PATCH /api/settings/model": [
      { hang: true },
      { body: { privacy: "standard" } },
    ],
  });
  vi.useFakeTimers();
  silent = true;
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await pass(60_001);
  fireEvent.click(screen.getByRole("radio", { name: "Strict" }));
  await pass(60_001);
  for (const radio of screen.getAllByRole("radio")) {
    expect(radio).not.toBeChecked();
  }
  fireEvent.click(screen.getByRole("radio", { name: /Balanced/ }));
  await pass(1);
  fireEvent.click(screen.getByRole("radio", { name: "Standard" }));
  await pass(1);
  expect(fetched.to("PUT /api/settings/volume")[1]?.body).toEqual({
    preset: "balanced",
  });
  expect(fetched.to("PATCH /api/settings/model")[1]?.body).toEqual({
    privacy: "standard",
  });
  expect(screen.getByRole("radio", { name: /Balanced/ })).toBeChecked();
  expect(screen.getByRole("radio", { name: "Standard" })).toBeChecked();
});

test("a preset the hub is found to have taken is not told as perhaps not saved", async () => {
  let taken = false;
  await open({
    "GET /api/settings/volume": () => ({
      body: { preset: taken ? "frugal" : "balanced" },
    }),
    "PUT /api/settings/volume": () => {
      taken = true;
      return { hang: true };
    },
  });
  vi.useFakeTimers();
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await pass(30_001);
  expect(screen.getByRole("radio", { name: "Frugal" })).toBeChecked();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("custom values can be put back while what the hub has of them, or of the preset, is not known", async () => {
  let silent = false;
  const fetched = await open({
    "GET /api/settings/pipeline": () =>
      silent ? { hang: true } : { body: pipeline },
    "PUT /api/settings/volume": { hang: true },
    "PATCH /api/settings/pipeline": [{ hang: true }, { body: pipeline }],
  });
  const samples = "Sample lines sent with each issue";
  vi.useFakeTimers();
  silent = true;
  fill(samples, "7");
  press("Save");
  await pass(60_001);
  fill(samples, "3");
  press("Save");
  await pass(1);
  fireEvent.click(screen.getByRole("radio", { name: "Frugal" }));
  await pass(60_001);
  // Nothing typed is nothing to save, whatever the preset has set.
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  fill(samples, "7");
  fill(samples, "3");
  press("Save");
  await pass(1);
  expect(
    fetched.to("PATCH /api/settings/pipeline").map((call) => call.body),
  ).toEqual([
    { triage_samples: 7 },
    { triage_samples: 3 },
    { triage_samples: 3 },
  ]);
});
