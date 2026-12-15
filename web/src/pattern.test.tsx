import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { Pattern, patternParts } from "./pattern";

test("splits placeholders out of a pattern title", () => {
  expect(patternParts("WARN [server-<n>-<hex>] from <ip>")).toEqual([
    "WARN [server-",
    { slot: "n" },
    "-",
    { slot: "hex" },
    "] from ",
    { slot: "ip" },
  ]);
});

test("reads an identifier placeholder as a slot", () => {
  expect(patternParts("session <id> opened")).toEqual([
    "session ",
    { slot: "id" },
    " opened",
  ]);
});

test("reads a place a stream's lines vary in as a slot", () => {
  expect(patternParts("unit of <*> failed")).toEqual([
    "unit of ",
    { slot: "*" },
    " failed",
  ]);
});

test("keeps a numbered privacy placeholder whole", () => {
  expect(patternParts("login by <email-2>")).toEqual([
    "login by ",
    { slot: "email-2" },
  ]);
});

test("leaves angle brackets that are not placeholders as text", () => {
  expect(patternParts("a <b> c <script>")).toEqual(["a <b> c <script>"]);
});

test("knows every placeholder the fingerprint masks with", () => {
  for (const slot of [
    "n",
    "str",
    "key",
    "ip",
    "hex",
    "uuid",
    "ts",
    "mac",
    "email",
  ]) {
    expect(patternParts(`<${slot}>`)).toEqual([{ slot }]);
  }
});

test("renders chips as text, never as markup", () => {
  render(<Pattern text={'<n> "<img src=x onerror=alert(1)>"'} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText("n")).toHaveClass("tok");
  expect(document.body).toHaveTextContent('"<img src=x onerror=alert(1)>"');
});
