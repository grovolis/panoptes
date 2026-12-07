import { expect, test } from "vitest";

import { statusWord } from "./states";

test.each([
  ["new", "New"],
  ["untriaged", "Not assessed yet"],
  ["open", "Open"],
  ["worse", "Worse"],
  ["returned", "Returned"],
  ["resolved", "Resolved"],
])("an issue that is %s is said as %s", (status, word) => {
  expect(statusWord(status)).toBe(word);
});

test("a status the page does not know is shown as it came", () => {
  expect(statusWord("later")).toBe("later");
});
