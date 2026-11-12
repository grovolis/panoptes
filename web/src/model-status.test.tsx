import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { ModelLine, type ModelStatus } from "./model-status";

function status(overrides: Partial<ModelStatus> = {}): ModelStatus {
  return {
    state: "off",
    reason: "no_provider",
    sentence: "No model provider is set up, so issues are judged by rules.",
    preset: null,
    model: null,
    priced: false,
    last_error: null,
    ...overrides,
  };
}

test("says nothing while the model is on", () => {
  const { container } = render(
    <ModelLine
      status={status({ state: "on", reason: null, sentence: null })}
    />,
  );
  expect(container).toBeEmptyDOMElement();
});

test.each([
  ["no_provider", "off", "Model providers", "/settings/model"],
  ["no_key", "off", "Model providers", "/settings/model"],
  ["unreadable_key", "off", "Model providers", "/settings/model"],
  [null, "failing", "Model providers", "/settings/model"],
  ["capped", "off", "Spending", "/settings/spending"],
  ["needs_price", "off", "Spending", "/settings/spending"],
  ["dry_run", "dry_run", "Dry run", "/settings/dry-run"],
] as const)("links %s (%s) to %s", (reason, state, name, href) => {
  render(
    <ModelLine status={status({ state, reason, sentence: "The hub says." })} />,
  );
  expect(screen.getByText(/The hub says\./)).toBeInTheDocument();
  expect(screen.getByRole("link", { name })).toHaveAttribute("href", href);
});

test("shows the hub's sentence as text", () => {
  const hostile = "<b>bold</b>";
  render(<ModelLine status={status({ sentence: hostile })} />);
  expect(
    screen.getByText(new RegExp(hostile.replace(/[<>/]/g, "."))),
  ).toBeInTheDocument();
  expect(document.querySelector("b")).toBeNull();
});

test("links a refused reservation to Spending", () => {
  render(
    <ModelLine
      status={status({
        state: "failing",
        reason: null,
        sentence: "The next request would have passed this month's cap.",
        last_error: { kind: "capped", sentence: "Capped.", at_ms: 1 },
      })}
    />,
  );
  expect(screen.getByRole("link", { name: "Spending" })).toHaveAttribute(
    "href",
    "/settings/spending",
  );
});
