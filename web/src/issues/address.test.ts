import { expect, test } from "vitest";

import {
  address,
  filterParams,
  filtersOf,
  narrowed,
  nextSort,
  openedBefore,
  reviewHref,
} from "./address";

function read(search: string) {
  return filtersOf(new URLSearchParams(search));
}

test("an address with nothing in it names no tab, sorts by what to do and is on the first page", () => {
  expect(read("")).toEqual({
    tab: null,
    source: "",
    stream: "",
    q: "",
    type: "",
    severity: "",
    topic: "",
    maintenance: "",
    sort: { key: "state", dir: "asc" },
    page: 1,
  });
  expect(address(read(""))).toBe("/issues");
});

test("the tab, the filters, the sort and the page go to the address and come back", () => {
  const search =
    "tab=quiet&source=2&stream=21&q=disk&type=warning&severity=digest&topic=Backups&maintenance=7&sort=seen&dir=asc&page=3";
  const filters = read(search);
  expect(filters.tab).toBe("quiet");
  expect(filters.sort).toEqual({ key: "seen", dir: "asc" });
  expect(filters.page).toBe(3);
  expect(address(filters)).toBe(`/issues?${search}`);
  expect(address(filters, 42)).toBe(`/issues/42?${search}`);
});

test("a sort keeps its direction out of the address while it is the column's first", () => {
  expect(address(read("sort=seen"))).toBe("/issues?sort=seen");
  expect(read("sort=seen").sort.dir).toBe("desc");
  expect(read("sort=host").sort.dir).toBe("asc");
  expect(address(read("sort=host&dir=desc"))).toBe(
    "/issues?sort=host&dir=desc",
  );
});

test("a column asked for again turns round, and another starts as it reads best", () => {
  expect(nextSort({ key: "state", dir: "asc" }, "state")).toEqual({
    key: "state",
    dir: "desc",
  });
  expect(nextSort({ key: "state", dir: "asc" }, "began")).toEqual({
    key: "began",
    dir: "desc",
  });
  expect(nextSort({ key: "began", dir: "desc" }, "issue")).toEqual({
    key: "issue",
    dir: "asc",
  });
});

test("what the hub would refuse is read as no filter", () => {
  const filters = read(
    `tab=every&source=abc&stream=-1&type=loud&severity=high&maintenance=0&sort=colour&dir=up&page=0&q=${"x".repeat(101)}&topic=${"t".repeat(61)}`,
  );
  expect(address(filters)).toBe("/issues");
});

test("an old address keeps what still means something and passes over the rest", () => {
  expect(read("status=resolved").tab).toBe("resolved");
  expect(read("status=all").tab).toBeNull();
  expect(read("kind=observation").type).toBe("observation");
  expect(
    address(read("view=table&group=host&range=168&maintenance=4&topic=Disk")),
  ).toBe("/issues?topic=Disk&maintenance=4");
});

test("an old address that opened a row or a story says which", () => {
  const opened = (search: string) => openedBefore(new URLSearchParams(search));
  expect(opened("view=table&row=12")).toEqual({ issue: "12" });
  expect(opened("open=9")).toEqual({ issue: "9" });
  expect(opened("open=s3")).toEqual({ story: "3" });
  expect(opened("story=5&row=12")).toEqual({ story: "5" });
  // A window of maintenance opened in place has no pane of its own.
  expect(opened("open=w2")).toBeNull();
  expect(opened("row=abc")).toBeNull();
  expect(opened("")).toBeNull();
});

test("the hub is sent the filters under its own names, and never the tab's", () => {
  expect(
    filterParams(
      read(
        "tab=aside&source=2&stream=21&q=disk&type=error&severity=alert&topic=Backups&maintenance=7&sort=seen&page=2",
      ),
    ).toString(),
  ).toBe(
    "source_id=2&stream_id=21&q=disk&type=error&severity=alert&topic=Backups&maintenance=7",
  );
});

test("narrowed is by more than the search and the type", () => {
  expect(narrowed(read("q=disk&type=error&tab=quiet"))).toBe(false);
  for (const one of [
    "source=1",
    "stream=2",
    "severity=alert",
    "topic=Disk",
    "maintenance=3",
  ]) {
    expect(narrowed(read(one)), one).toBe(true);
  }
});

test("the review is reached under the list's filters, without its tab or its window", () => {
  expect(reviewHref(read(""))).toBe("/issues/review");
  expect(
    reviewHref(read("tab=quiet&source=2&q=disk&type=error&maintenance=3")),
  ).toBe("/issues/review?source=2&q=disk&type=error");
});
