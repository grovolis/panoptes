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
import { JobFields, OtherErrors, type Preset, shownFields } from "./model";
import {
  fill,
  held,
  press,
  saveSentence,
  signedInRoutes,
  selectsOutOfSystem,
  stubApi,
  type Reply,
} from "../test-helpers";

const KEY = "test-key-not-real";

function preset(overrides: Record<string, unknown>) {
  return {
    adapter: "openai",
    base_url: "https://api.example.org/v1",
    auth: "bearer",
    key_required: true,
    triage_model: null,
    digest_model: null,
    capability: "json_schema",
    prices: {},
    local: false,
    tested: false,
    ...overrides,
  };
}

const presets = [
  preset({
    id: "anthropic",
    name: "Anthropic",
    adapter: "anthropic",
    base_url: "https://api.anthropic.com",
    auth: "x_api_key",
    triage_model: "small-model",
    digest_model: "large-model",
    prices: {
      "small-model": {
        input: "1",
        output: "5",
        cache_read: "0.1",
        cache_write: "1.25",
      },
    },
    tested: true,
  }),
  preset({ id: "groq", name: "Groq", triage_model: "groq-model" }),
  preset({
    id: "openai",
    name: "OpenAI",
    triage_model: "openai-model",
    tested: true,
  }),
  preset({
    id: "ollama",
    name: "Ollama",
    base_url: "http://localhost:11434/v1",
    auth: "none",
    key_required: false,
    local: true,
    tested: true,
  }),
  preset({ id: "azure", name: "Azure OpenAI", base_url: null }),
];

function job(overrides: Record<string, unknown> = {}) {
  return {
    preset: null,
    model: null,
    base_url: null,
    capability: null,
    price: null,
    key_set: false,
    ...overrides,
  };
}

const TESTED = {
  ok: true,
  level: "ok",
  outcome: "ok",
  sentence: "Anthropic answered, and small-model is one of its models.",
};
const REFUSED_TEST = {
  ok: false,
  level: "fail",
  outcome: "auth",
  sentence: "The model provider refused the key.",
};

function settings(overrides: Record<string, unknown> = {}) {
  return {
    triage: job({ preset: "anthropic", key_set: true }),
    digest: job(),
    privacy: "standard",
    about_setup: "",
    dry_run: false,
    keep_request_bodies: false,
    timeout_seconds: 60,
    monthly_cap_usd: null,
    monthly_token_cap: null,
    digest_effort: "medium",
    digest_max_tokens: 2048,
    ...overrides,
  };
}

async function openModel(
  extra: Parameters<typeof stubApi>[0] = {},
  loaded: unknown = settings(),
) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/presets": { body: { presets } },
      "GET /api/settings/model": { body: loaded },
      // Saving a key tests it, so every test that saves one is answered.
      ...Object.fromEntries(
        ["anthropic", "groq", "openai", "ollama", "azure"].map((id) => [
          `POST /api/settings/model/keys/${id}/test`,
          { body: TESTED },
        ]),
      ),
      ...extra,
    }),
  );
  window.history.replaceState(null, "", "/settings/model");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Model providers" });
  await screen.findAllByLabelText("Provider");
  return fetched;
}

function panel(name: string) {
  return within(screen.getByRole("region", { name }));
}

function choose(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

test("shows each job's preset with its label", async () => {
  await openModel(
    {},
    settings({ digest: job({ preset: "groq", key_set: false }) }),
  );
  const triage = panel("Triage");
  const select = triage.getByLabelText("Provider");
  expect(select).toHaveValue("anthropic");
  expect(document.querySelectorAll("select.select").length).toBeGreaterThan(0);
  expect(selectsOutOfSystem()).toEqual([]);
  const options = Array.from(select.querySelectorAll("option")).map(
    (o) => o.textContent,
  );
  expect(options[0]).toBe("None (run without a model)");
  // Tested ones first, in the hub's order, then the rest.
  expect(options.slice(1)).toEqual([
    "Anthropic",
    "OpenAI",
    "Ollama",
    "Groq",
    "Azure OpenAI",
  ]);
  expect(triage.getByText("Tested")).toBeInTheDocument();
  expect(panel("Digest").getByText("Community")).toBeInTheDocument();
  expect(
    panel("Digest").queryByText(/written from a later version/),
  ).not.toBeInTheDocument();
  choose(select, "ollama");
  expect(triage.getByText("Local")).toBeInTheDocument();
});

test("shows the address only where the preset takes one", async () => {
  await openModel();
  const triage = panel("Triage");
  expect(triage.queryByLabelText("Address")).not.toBeInTheDocument();
  expect(triage.getByLabelText("Model")).toHaveAttribute(
    "placeholder",
    "small-model",
  );
  expect(triage.getByText("Leave empty for small-model.")).toBeInTheDocument();
  choose(triage.getByLabelText("Provider"), "ollama");
  expect(triage.getByLabelText("Address")).toHaveAttribute(
    "placeholder",
    "http://localhost:11434/v1",
  );
  // A local model costs nothing, so there is no price to set.
  expect(triage.queryByLabelText("Input")).not.toBeInTheDocument();
  choose(triage.getByLabelText("Provider"), "azure");
  expect(
    triage.getByText("Azure OpenAI needs your resource's https address."),
  ).toBeInTheDocument();
});

test("saves only what changed", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": {
      body: settings({
        triage: job({ preset: "anthropic", model: "x", key_set: true }),
      }),
    },
  });
  fill("Model", "x");
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { model: "x" },
  });
});

test("the save bar says whether anything has changed", async () => {
  await openModel({
    "PATCH /api/settings/model": { body: settings({ timeout_seconds: 90 }) },
  });
  expect(saveSentence()).toBe("");
  fill("Request time-out, in seconds", "90");
  expect(saveSentence()).toBe("Changes are not saved yet");
  fill("Request time-out, in seconds", "60");
  expect(saveSentence()).toBe("");
  fill("Request time-out, in seconds", "90");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  fill("Request time-out, in seconds", "95");
  expect(saveSentence()).toBe("Changes are not saved yet");
});

test("a key typed and not saved is an unsaved change", async () => {
  await openModel(
    {},
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  expect(saveSentence()).toBe("");
  fill("Key", KEY);
  expect(saveSentence()).toBe("Changes are not saved yet");
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("Discard puts the form back and empties a typed key", async () => {
  const fetched = await openModel(
    {},
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  fill("Request time-out, in seconds", "90");
  fireEvent.click(screen.getByLabelText("Keep request bodies"));
  press("Discard");
  expect(screen.getByLabelText("Key")).toHaveValue("");
  expect(screen.getByLabelText("Request time-out, in seconds")).toHaveValue(60);
  expect(screen.getByLabelText("Keep request bodies")).not.toBeChecked();
  expect(saveSentence()).toBe("");
  expect(fetched.calls.filter((c) => c.method !== "GET")).toEqual([]);
});

test("a stored key is a row with Replace key and Remove key", async () => {
  await openModel();
  const triage = panel("Triage");
  expect(triage.getByText("A key is stored.")).toBeInTheDocument();
  expect(
    triage.getByText("It is sealed on the hub and never shown again."),
  ).toBeInTheDocument();
  expect(
    triage.getByRole("button", { name: "Replace key" }),
  ).toBeInTheDocument();
  expect(
    triage.getByRole("button", { name: "Remove key" }),
  ).toBeInTheDocument();
  expect(triage.queryByLabelText("Key")).not.toBeInTheDocument();
});

test("saves the shared request settings", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": { body: settings({ timeout_seconds: 90 }) },
  });
  fill("Request time-out, in seconds", "90");
  fireEvent.click(screen.getByLabelText("Keep request bodies"));
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    timeout_seconds: 90,
    keep_request_bodies: true,
  });
});

test("sends a new preset alone", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": {
      body: settings({ triage: job({ preset: "openai" }) }),
    },
  });
  const triage = panel("Triage");
  fill("Model", "something-typed-before");
  choose(triage.getByLabelText("Provider"), "openai");
  // The hub starts the job again from the new preset, and so does the form.
  expect(triage.getByLabelText("Model")).toHaveValue("");
  press("Save");
  await screen.findByText("Saved.");
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "openai" },
  });
});

test("saves digest effort and longest answer", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": {
      body: settings({ digest_effort: "high" }),
    },
  });
  const digest = panel("Digest");
  const effort = digest.getByLabelText("Effort");
  expect(effort).toHaveValue("medium");
  expect(
    within(effort)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Low", "Medium", "High"]);
  expect(digest.getByText("Only Anthropic uses this.")).toBeInTheDocument();
  expect(digest.getByLabelText("Longest answer, in tokens")).toHaveValue(2048);
  choose(effort, "high");
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  // Only what changed goes.
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    digest_effort: "high",
  });
  fill("Longest answer, in tokens", "4096");
  press("Save");
  await vi.waitFor(() => {
    expect(fetched.to("PATCH /api/settings/model")).toHaveLength(2);
  });
  expect(fetched.to("PATCH /api/settings/model")[1]?.body).toEqual({
    digest_max_tokens: 4096,
  });
});

test("refuses a longest answer out of bounds with the hub's sentence", async () => {
  const sentence = "Must be a whole number from 512 to 8192.";
  await openModel({
    "PATCH /api/settings/model": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { digest_max_tokens: sentence },
      },
    },
  });
  fill("Longest answer, in tokens", "100000");
  press("Save");
  const message = await screen.findByText(sentence);
  const field = panel("Digest").getByLabelText("Longest answer, in tokens");
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(field.getAttribute("aria-describedby")).toContain(message.id);
  // Listed under the field only, not again among the unplaced refusals.
  expect(screen.getAllByText(sentence)).toHaveLength(1);
  expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
});

test("a preset that needs an address sends it with the preset", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": {
      body: settings({
        triage: job({
          preset: "azure",
          base_url: "https://resource.example.org",
        }),
      }),
    },
  });
  const triage = panel("Triage");
  choose(triage.getByLabelText("Provider"), "azure");
  fill("Address", "https://resource.example.org");
  fill("Model", "deployment-name");
  press("Save");
  await screen.findByText("Saved.");
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: {
      preset: "azure",
      model: "deployment-name",
      base_url: "https://resource.example.org",
    },
  });
});

test("shows a field's refusal under it", async () => {
  await openModel({
    "PATCH /api/settings/model": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: {
          "triage.base_url":
            "Needed for this preset, which has no address of its own.",
        },
      },
    },
  });
  const triage = panel("Triage");
  choose(triage.getByLabelText("Provider"), "azure");
  fill("Model", "deployment-name");
  press("Save");
  const message = await screen.findByText(
    "Needed for this preset, which has no address of its own.",
  );
  const address = triage.getByLabelText("Address");
  expect(address).toHaveAttribute("aria-invalid", "true");
  expect(address.getAttribute("aria-describedby")).toContain(message.id);
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Some settings are not valid.",
  );
  expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
});

test("test_key_never_rendered", async () => {
  const fetched = await openModel(
    { "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } } },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  const field = screen.getByLabelText("Key");
  expect(field).toHaveAttribute("type", "password");
  expect(field).toHaveAttribute("autocomplete", "off");
  fill("Key", KEY);
  press("Save key");
  expect(await screen.findByText("A key is stored.")).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[0]?.body).toEqual(
    { key: KEY },
  );
  press("Replace key");
  expect(screen.getByLabelText("Key")).toHaveValue("");
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a refused key is cleared and the reason shown under the field", async () => {
  await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": {
        status: 422,
        body: {
          detail: "Some settings are not valid.",
          fields: {
            key: "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
          },
        },
      },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  press("Save key");
  expect(
    await screen.findByText(
      "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Key")).toHaveValue("");
  expect(document.body.innerHTML).not.toContain(KEY);
});

const REFUSED_KEY: Reply = {
  status: 422,
  body: {
    detail: "Some settings are not valid.",
    fields: {
      key: "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
    },
  },
};
const KEY_REASON =
  "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.";

test("a refused key still counts as not saved, and Save with its field empty saves the rest without it", async () => {
  const fetched = await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": REFUSED_KEY,
      "PATCH /api/settings/model": {
        body: settings({
          triage: job({ preset: "anthropic", key_set: false }),
          timeout_seconds: 30,
        }),
      },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  expect(saveSentence()).toBe("");
  fill("Key", KEY);
  press("Save key");
  await screen.findByText(KEY_REASON);
  expect(saveSentence()).toBe("Changes are not saved yet");
  fill("Request time-out, in seconds", "30");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    timeout_seconds: 30,
  });
  // No empty key went after the refused one.
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(1);
  expect(screen.getByText(KEY_REASON)).toBeInTheDocument();
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a key typed again after a refusal is sent by Save before the rest", async () => {
  const fetched = await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": [
        REFUSED_KEY,
        { body: { key_set: true } },
      ],
      "PATCH /api/settings/model": {
        body: settings({
          triage: job({ preset: "anthropic", key_set: true }),
          timeout_seconds: 30,
        }),
      },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", "not a key");
  press("Save key");
  await screen.findByText(KEY_REASON);
  fill("Key", KEY);
  fill("Request time-out, in seconds", "30");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PUT /api/settings/model/keys/anthropic",
    "PUT /api/settings/model/keys/anthropic",
    "PATCH /api/settings/model",
  ]);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[1]?.body).toEqual(
    { key: KEY },
  );
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("Save waits while a key is on its way to the hub", async () => {
  const fetched = await openModel(
    { "PUT /api/settings/model/keys/anthropic": { hang: true } },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  fill("Request time-out, in seconds", "30");
  press("Save key");
  const save = screen.getByRole("button", { name: "Save" });
  await waitFor(() => {
    expect(save).toHaveAttribute("aria-disabled", "true");
  });
  fireEvent.click(save);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("says a key is set and removes it after confirming", async () => {
  const fetched = await openModel({
    "DELETE /api/settings/model/keys/anthropic": { body: { key_set: false } },
  });
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
  press("Remove key");
  expect(
    screen.getByText(
      "Remove the key? Triage stops using the model until a key is set again.",
    ),
  ).toBeInTheDocument();
  press("Cancel");
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
  expect(fetched.to("DELETE /api/settings/model/keys/anthropic")).toHaveLength(
    0,
  );
  press("Remove key");
  press("Remove");
  expect(
    await screen.findByRole("button", { name: "Save key" }),
  ).toBeInTheDocument();
  expect(fetched.to("DELETE /api/settings/model/keys/anthropic")).toHaveLength(
    1,
  );
});

test("a key shared by both jobs shows once", async () => {
  await openModel(
    {},
    settings({
      triage: job({ preset: "anthropic", key_set: true }),
      digest: job({ preset: "anthropic", key_set: true }),
    }),
  );
  expect(screen.getAllByText("A key is stored.")).toHaveLength(1);
  expect(panel("Triage").getByText("A key is stored.")).toBeInTheDocument();
});

test("a local provider takes no key", async () => {
  await openModel({}, settings({ triage: job({ preset: "ollama" }) }));
  expect(
    panel("Triage").getByText("This provider takes no key."),
  ).toBeInTheDocument();
  expect(screen.queryByLabelText("Key")).not.toBeInTheDocument();
});

test("switching preset shows that preset's key state", async () => {
  await openModel({
    "PATCH /api/settings/model": {
      body: settings({ triage: job({ preset: "openai", key_set: false }) }),
    },
  });
  const triage = panel("Triage");
  expect(triage.getByText("A key is stored.")).toBeInTheDocument();
  choose(triage.getByLabelText("Provider"), "openai");
  // Until the change is saved the key shown would be another preset's.
  expect(triage.queryByText("A key is stored.")).not.toBeInTheDocument();
  press("Save");
  await screen.findByText("Saved.");
  expect(triage.getByRole("button", { name: "Save key" })).toBeInTheDocument();
});

test("counts the notes", async () => {
  await openModel();
  expect(screen.getByText("0 / 2000")).toBeInTheDocument();
  fill("About my setup", "A small home server.");
  expect(screen.getByText("20 / 2000")).toBeInTheDocument();
  expect(
    screen.getByText(
      "Sent to the provider with every request. Do not put secrets here.",
    ),
  ).toBeInTheDocument();
});

test("says when the model has no known price", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": { body: settings() },
  });
  const triage = panel("Triage");
  expect(triage.getByLabelText("Input")).toHaveAttribute("placeholder", "1");
  expect(
    triage.queryByText(
      "No known price for this model. Enter one to use a cap in dollars.",
    ),
  ).not.toBeInTheDocument();
  fill("Model", "unpriced-model");
  expect(
    triage.getByText(
      "No known price for this model. Enter one to use a cap in dollars.",
    ),
  ).toBeInTheDocument();
  fireEvent.input(triage.getByLabelText("Input"), { target: { value: "2" } });
  fireEvent.input(triage.getByLabelText("Output"), { target: { value: "8" } });
  press("Save");
  await screen.findByText("Saved.");
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: {
      model: "unpriced-model",
      price: { input: "2", output: "8", cache_read: null, cache_write: null },
    },
  });
});

test("the page is in the settings list, with Status a link away", async () => {
  await openModel();
  const list = screen.getByRole("navigation", { name: "Settings" });
  expect(within(list).getByRole("link", { name: "Status" })).toHaveAttribute(
    "href",
    "/settings",
  );
  expect(within(list).getByRole("link", { current: "page" })).toHaveTextContent(
    "Model providers",
  );
  expect(
    screen.getByText(
      "The model that assesses issues and writes the digest, and its key.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Settings", current: "page" }),
  ).toBeInTheDocument();
});

test("Enter in the key field saves the key, not the page", async () => {
  const fetched = await openModel(
    { "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } } },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  fireEvent.keyDown(screen.getByLabelText("Key"), { key: "Enter" });
  expect(await screen.findByText("A key is stored.")).toBeInTheDocument();
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(1);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
});

test("the removal names the jobs that use the key", async () => {
  await openModel(
    {},
    settings({
      triage: job({ preset: "openai" }),
      digest: job({ preset: "anthropic", key_set: true }),
    }),
  );
  press("Remove key");
  expect(
    screen.getByText(
      "Remove the key? The digest stops using the model until a key is set again.",
    ),
  ).toBeInTheDocument();
});

test("the removal of a key both jobs use names both", async () => {
  await openModel(
    {},
    settings({
      triage: job({ preset: "anthropic", key_set: true }),
      digest: job({ preset: "anthropic", key_set: true }),
    }),
  );
  press("Remove key");
  expect(
    screen.getByText(
      "Remove the key? Triage and the digest stop using the model until a key is set again.",
    ),
  ).toBeInTheDocument();
});

test("a refusal for a field the page does not show is listed with the error", async () => {
  await openModel({
    "PATCH /api/settings/model": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { triage: "Must be an object.", "<b>x</b>": "Not a setting." },
      },
    },
  });
  fill("Model", "x");
  press("Save");
  expect(
    await screen.findByText("triage: Must be an object."),
  ).toBeInTheDocument();
  expect(screen.getByText("<b>x</b>: Not a setting.")).toBeInTheDocument();
});

test("a compact job lists the refusals of the fields it leaves out", () => {
  const errors = {
    "triage.preset": "Must be one of the presets.",
    "triage.model":
      "Must be a model name of 1 to 200 characters, without spaces.",
  };
  const value = {
    preset: "anthropic",
    model: "bad name",
    base_url: null,
    capability: null,
    price: null,
  };
  const list = presets as Preset[];
  render(
    <>
      <JobFields
        job="triage"
        presets={list}
        value={value}
        errors={errors}
        compact
        onChange={() => undefined}
      />
      <OtherErrors
        errors={errors}
        shown={shownFields("triage", list, value, true)}
      />
    </>,
  );
  expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
  expect(screen.getByText("Must be one of the presets.")).toBeInTheDocument();
  expect(
    screen.getByText(
      "triage.model: Must be a model name of 1 to 200 characters, without spaces.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/^triage\.preset:/)).not.toBeInTheDocument();
});

test("a preset with no default model needs one before it is saved", async () => {
  const fetched = await openModel({
    "PATCH /api/settings/model": {
      body: settings({
        triage: job({ preset: "ollama", model: "local-model" }),
      }),
    },
  });
  const triage = panel("Triage");
  choose(triage.getByLabelText("Provider"), "ollama");
  expect(
    triage.getByText("This preset has no default model, so enter one."),
  ).toBeInTheDocument();
  press("Save");
  expect(
    await triage.findByText("Enter the model's name."),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
  fill("Model", "local-model");
  press("Save");
  await screen.findByText("Saved.");
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    triage: { preset: "ollama", model: "local-model" },
  });
});

test("a local preset's address says what localhost is in the container", async () => {
  await openModel();
  const triage = panel("Triage");
  choose(triage.getByLabelText("Provider"), "ollama");
  expect(
    triage.getByText(
      "Inside the Panoptes container, localhost is the container itself. Use the address of the machine that runs the model.",
    ),
  ).toBeInTheDocument();
});

test("Save saves a key typed but not yet saved, before the settings", async () => {
  const fetched = await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
      "PATCH /api/settings/model": {
        body: settings({
          triage: job({ preset: "anthropic", model: "x", key_set: true }),
        }),
      },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  fill("Model", "x");
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PUT /api/settings/model/keys/anthropic",
    "PATCH /api/settings/model",
  ]);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")[0]?.body).toEqual(
    { key: KEY },
  );
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a refused key typed before Save stops the settings being saved", async () => {
  const fetched = await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": {
        status: 422,
        body: {
          detail: "Some settings are not valid.",
          fields: {
            key: "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
          },
        },
      },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  fill("Model", "x");
  press("Save");
  expect(
    await screen.findByText(
      "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
  expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a new address says the key goes, and a key typed with it is sent after it", async () => {
  const azure = (base_url: string, key_set: boolean) =>
    job({ preset: "azure", model: "deployment", base_url, key_set });
  const fetched = await openModel(
    {
      "PATCH /api/settings/model": {
        body: settings({
          triage: azure("https://two.example.test", false),
        }),
      },
      "PUT /api/settings/model/keys/azure": { body: { key_set: true } },
    },
    settings({ triage: azure("https://one.example.test", true) }),
  );
  const triage = panel("Triage");
  expect(
    screen.queryByText(/Saving the new address removes the stored key/),
  ).toBeNull();
  fill("Address", "https://two.example.test");
  expect(
    triage.getByText(
      "Saving the new address removes the stored key, so that it is never sent to another server. Type the key again for the new address.",
    ),
  ).toBeInTheDocument();
  press("Replace key");
  fill("Key", KEY);
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PATCH /api/settings/model",
    "PUT /api/settings/model/keys/azure",
  ]);
  await waitFor(() => {
    expect(triage.getByText("A key is stored.")).toBeInTheDocument();
  });
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a key typed with a new address is sent after it even when none was stored", async () => {
  const azure = (base_url: string, key_set: boolean) =>
    job({ preset: "azure", model: "deployment", base_url, key_set });
  const fetched = await openModel(
    {
      "PATCH /api/settings/model": {
        body: settings({ triage: azure("https://two.example.test", false) }),
      },
      "PUT /api/settings/model/keys/azure": { body: { key_set: true } },
    },
    settings({ triage: azure("https://one.example.test", false) }),
  );
  fill("Address", "https://two.example.test");
  // Nothing is stored, so there is nothing to say goes.
  expect(
    screen.queryByText(/Saving the new address removes the stored key/),
  ).toBeNull();
  fill("Key", KEY);
  press("Save");
  expect(await screen.findByText("Saved.")).toBeInTheDocument();
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((c) => c.startsWith("PUT") || c.startsWith("PATCH"));
  expect(order).toEqual([
    "PATCH /api/settings/model",
    "PUT /api/settings/model/keys/azure",
  ]);
  await waitFor(() => {
    expect(panel("Triage").getByText("A key is stored.")).toBeInTheDocument();
  });
});

test("draws the settings this session last read while it reads again", async () => {
  keep("/api/settings/presets", { presets });
  keep("/api/settings/model", settings());
  await openModel({
    "GET /api/settings/presets": { hang: true },
    "GET /api/settings/model": { hang: true },
  });
  expect(screen.getAllByLabelText("Provider").length).toBeGreaterThan(0);
});

test("saving a key tests it with the job's model", async () => {
  const fetched = await openModel(
    { "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } } },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  press("Save key");
  expect(
    await screen.findByText(
      "Anthropic answered, and small-model is one of its models.",
    ),
  ).toBeInTheDocument();
  expect(
    fetched.to("POST /api/settings/model/keys/anthropic/test")[0]?.body,
  ).toEqual({ model: "small-model" });
  expect(document.body.innerHTML).not.toContain(KEY);
});

test("a key the provider refuses stays saved, and the page says so", async () => {
  await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": { body: { key_set: true } },
      "POST /api/settings/model/keys/anthropic/test": { body: REFUSED_TEST },
    },
    settings({ triage: job({ preset: "anthropic", key_set: false }) }),
  );
  fill("Key", KEY);
  press("Save key");
  const said = await screen.findByText(
    "The model provider refused the key. The key is saved: replace it if it is wrong.",
  );
  expect(said).toHaveClass("warn");
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
});

test("a stored key can be tested again", async () => {
  const fetched = await openModel();
  press("Test key");
  expect(
    await screen.findByText(
      "Anthropic answered, and small-model is one of its models.",
    ),
  ).toBeInTheDocument();
  expect(
    fetched.to("POST /api/settings/model/keys/anthropic/test"),
  ).toHaveLength(1);
});

test("a provider that takes no key has its address tested", async () => {
  const fetched = await openModel(
    {
      "POST /api/settings/model/keys/ollama/test": {
        body: {
          ok: false,
          level: "warn",
          outcome: "model_unknown",
          sentence:
            "Ollama answered, but local-model is not among the models it lists.",
        },
      },
    },
    settings({ triage: job({ preset: "ollama", model: "local-model" }) }),
  );
  press("Test address");
  const said = await screen.findByText(
    "Ollama answered, but local-model is not among the models it lists.",
  );
  expect(said).toHaveClass("warn");
  expect(
    fetched.to("POST /api/settings/model/keys/ollama/test")[0]?.body,
  ).toEqual({ model: "local-model", base_url: null });
});

test("a test the hub refuses says why", async () => {
  await openModel({
    "POST /api/settings/model/keys/anthropic/test": {
      status: 409,
      body: {
        detail: "A test is already running. Try again when it has finished.",
      },
    },
  });
  press("Test key");
  expect(
    await screen.findByText(
      "A test is already running. Try again when it has finished.",
    ),
  ).toBeInTheDocument();
});

test("a result goes when the model it was for changes", async () => {
  await openModel(
    {},
    settings({ triage: job({ preset: "ollama", model: "local-model" }) }),
  );
  press("Test address");
  await screen.findByText(TESTED.sentence);
  fireEvent.input(panel("Triage").getByLabelText("Model"), {
    target: { value: "other-model" },
  });
  expect(screen.queryByText(TESTED.sentence)).not.toBeInTheDocument();
});

test("what nobody touched follows the hub's fresh answer, within a job too, and an edit is left", async () => {
  keep("/api/settings/presets", { presets });
  keep("/api/settings/model", settings());
  const late = held({
    body: settings({
      timeout_seconds: 90,
      about_setup: "A rack in the cellar",
      triage: job({
        preset: "anthropic",
        key_set: true,
        capability: "json_object",
      }),
    }),
  });
  const fetched = await openModel({
    "GET /api/settings/model": late.reply,
    "PATCH /api/settings/model": { body: settings() },
  });
  fill("About my setup", "Two hosts");
  fireEvent.input(panel("Triage").getByLabelText("Model"), {
    target: { value: "other-model" },
  });
  late.release();
  await waitFor(() => {
    expect(screen.getByLabelText("Request time-out, in seconds")).toHaveValue(
      90,
    );
  });
  expect(screen.getByLabelText("About my setup")).toHaveValue("Two hosts");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  // Neither the time-out nor the rest of the job, which the hub alone changed.
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    about_setup: "Two hosts",
    triage: { model: "other-model" },
  });
  expect(kept("/api/settings/model")).toBeUndefined();
});

const KEY_AGAIN =
  "The hub did not answer, so the key may not be saved. Type it again.";

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a key the hub never answers must be typed again before Save says that anything is saved", async () => {
  const fetched = await openModel(
    {
      "PUT /api/settings/model/keys/anthropic": [
        { hang: true },
        { body: { key_set: true } },
      ],
      "PATCH /api/settings/model": {
        body: settings({
          triage: job({ preset: "anthropic", key_set: true }),
          about_setup: "Two hosts.",
        }),
      },
    },
    settings({ triage: job({ preset: "anthropic" }) }),
  );
  const puts = () => fetched.to("PUT /api/settings/model/keys/anthropic");
  vi.useFakeTimers();
  fill("Key", "not-a-real-key");
  fill("About my setup", "Two hosts.");
  press("Save");
  await pass(30_001);
  for (let presses = 0; presses < 2; presses += 1) {
    expect(screen.getByLabelText("Key")).toHaveAccessibleDescription(KEY_AGAIN);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The key may not be saved, so nothing else was.",
    );
    expect(saveSentence()).toBe("Changes are not saved yet");
    expect(puts()).toHaveLength(1);
    expect(fetched.to("PATCH /api/settings/model")).toHaveLength(0);
    press("Save");
    await pass(1);
  }
  fill("Key", "not-a-real-key");
  press("Save");
  await pass(1);
  expect(puts()).toHaveLength(2);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(1);
  expect(saveSentence()).toBe("Saved.");
  expect(screen.queryByText(KEY_AGAIN)).toBeNull();
});

test("Save key does not go on without the key the hub never answered", async () => {
  const fetched = await openModel(
    { "PUT /api/settings/model/keys/anthropic": { hang: true } },
    settings({ triage: job({ preset: "anthropic" }) }),
  );
  vi.useFakeTimers();
  fill("Key", "not-a-real-key");
  press("Save key");
  await pass(30_001);
  press("Save key");
  await pass(1);
  expect(fetched.to("PUT /api/settings/model/keys/anthropic")).toHaveLength(1);
  expect(screen.getByLabelText("Key")).toHaveAccessibleDescription(KEY_AGAIN);
});

test("a key the hub is found to have taken is told as stored", async () => {
  await openModel(
    {
      "GET /api/settings/model": [
        { body: settings({ triage: job({ preset: "anthropic" }) }) },
        {
          body: settings({
            triage: job({ preset: "anthropic", key_set: true }),
          }),
        },
      ],
      "PUT /api/settings/model/keys/anthropic": { hang: true },
    },
    settings(),
  );
  vi.useFakeTimers();
  fill("Key", "not-a-real-key");
  press("Save key");
  await pass(30_001);
  expect(screen.getByText("A key is stored.")).toBeInTheDocument();
  expect(screen.queryByText(KEY_AGAIN)).toBeNull();
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
});

test("a key that goes after its new address and is not answered is not told as nothing saved", async () => {
  const at = (base_url: string) =>
    settings({ triage: job({ preset: "azure", model: "m", base_url }) });
  const fetched = await openModel(
    {
      "PATCH /api/settings/model": { body: at("https://b.example.org") },
      "PUT /api/settings/model/keys/azure": { hang: true },
    },
    at("https://a.example.org"),
  );
  vi.useFakeTimers();
  fill("Address", "https://b.example.org");
  fill("Key", "not-a-real-key");
  press("Save");
  await pass(30_001);
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(1);
  expect(screen.getByRole("alert")).toHaveTextContent(
    "The settings are saved, but the key may not be.",
  );
});

test("a provider and a note with no answer can be put back while what the hub has is not known", async () => {
  const was = settings({
    triage: job({ preset: "anthropic", model: "small-model", key_set: true }),
  });
  const fetched = await openModel(
    {
      "GET /api/settings/model": [{ body: was }, { hang: true }],
      "PATCH /api/settings/model": [{ hang: true }, { body: was }],
    },
    was,
  );
  const provider = panel("Triage").getByLabelText("Provider");
  vi.useFakeTimers();
  fireEvent.change(provider, { target: { value: "groq" } });
  fill("About my setup", "Two hosts.");
  press("Save");
  await pass(60_001);
  fireEvent.change(provider, { target: { value: "anthropic" } });
  fill("About my setup", was.about_setup);
  press("Save");
  await pass(1);
  expect(
    fetched.to("PATCH /api/settings/model").map((call) => call.body),
  ).toEqual([
    { triage: { preset: "groq" }, about_setup: "Two hosts." },
    // Whole, as the hub starts a job again with its provider.
    {
      triage: { preset: "anthropic", model: "small-model" },
      about_setup: was.about_setup,
    },
  ]);
  expect(saveSentence()).toBe("Saved.");
});
