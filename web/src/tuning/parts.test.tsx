import { render, screen } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { daysAgo, on, originWords, Table } from "./parts";

const DAY = 86_400_000;

afterEach(() => {
  vi.restoreAllMocks();
});

function widths(scroll: number, client: number) {
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(scroll);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(client);
}

function body() {
  return (
    <tbody>
      <tr>
        <td>One</td>
      </tr>
    </tbody>
  );
}

test("a table that fits is named and is no stop of its own", () => {
  widths(600, 600);
  render(<Table label="Facts">{body()}</Table>);
  const table = screen.getByRole("table", { name: "Facts" });
  expect(table).toHaveClass("tu-table");
  const box = table.parentElement as HTMLElement;
  expect(box).toHaveClass("tu-scroll");
  expect(box).not.toHaveAttribute("tabindex");
  expect(screen.queryByRole("region")).toBeNull();
});

test("a table wider than its box scrolls in a region the keyboard can reach", () => {
  widths(680, 358);
  render(
    <Table label="Ignore rules" class="tu-rules">
      {body()}
    </Table>,
  );
  const box = screen.getByRole("region", { name: "Ignore rules table" });
  expect(box).toHaveAttribute("tabindex", "0");
  expect(screen.getByRole("table", { name: "Ignore rules" })).toHaveClass(
    "tu-table",
    "tu-rules",
  );
});

test("says who set a thing, where a stream is and how long ago in days", () => {
  expect(originWords("suggestion")).toBe("A suggestion you accepted");
  expect(originWords("owner")).toBe("You");
  expect(originWords("trial")).toBe("Panoptes, on trial");
  expect(originWords(null)).toBe("You");
  expect(on("app", "nas")).toBe("app on nas");
  expect(on("app", null)).toBe("app");
  const now = new Date(2026, 11, 3, 15, 30).getTime();
  expect(daysAgo(now - 3_600_000, now)).toBe("today");
  // By the calendar: late last evening was yesterday, though under a day ago.
  expect(daysAgo(now - 16 * 3_600_000, now)).toBe("yesterday");
  expect(daysAgo(now - 31 * DAY, now)).toBe("31 days ago");
});
