import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import { Strip, sumHours } from "./strip";

function cells(container: Element): string[] {
  return [...container.querySelectorAll(".strip .h")].map((c) =>
    c.className.replace(/^h ?/, ""),
  );
}

const zeros = (n: number) => Array<number>(n).fill(0);

test("shades each hour in thirds of the busiest", () => {
  const { container } = render(
    <Strip hours={[...zeros(20), 1, 2, 3, 0]} present={null} live={false} />,
  );
  const got = cells(container);
  expect(got).toHaveLength(24);
  expect(got.slice(20)).toEqual(["s1", "s2", "s3", ""]);
  expect(container.querySelector(".strip")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(container.querySelector(".sr")).toHaveTextContent(
    "6 in the last 24 hours",
  );
});

test("an observation is a band where its condition held", () => {
  const present = [...Array<boolean>(20).fill(false), true, true, true, true];
  const { container } = render(
    <Strip hours={zeros(24)} present={present} live />,
  );
  expect(cells(container).slice(19)).toEqual([
    "",
    "band",
    "band",
    "band",
    "band",
  ]);
  expect(container.querySelector(".strip")).toHaveClass("live");
  expect(container.querySelector(".sr")).toHaveTextContent(
    "present in 4 of the last 24 hours",
  );
});

test("a quiet day is 24 empty cells", () => {
  const { container } = render(
    <Strip hours={zeros(24)} present={null} live={false} />,
  );
  expect(cells(container)).toEqual(Array<string>(24).fill(""));
  expect(container.querySelector(".sr")).toHaveTextContent(
    "0 in the last 24 hours",
  );
});

test("a fold's strip is its members' together", () => {
  const a = { hours: [1, 0, ...zeros(22)], present: null };
  const b = { hours: [2, 3, ...zeros(22)], present: null };
  expect(sumHours([a, b]).hours.slice(0, 3)).toEqual([3, 3, 0]);
  expect(sumHours([a, b]).present).toBeNull();
  const p = [true, ...Array<boolean>(23).fill(false)];
  const q = [false, true, ...Array<boolean>(22).fill(false)];
  const both = sumHours([
    { hours: zeros(24), present: p },
    { hours: zeros(24), present: q },
  ]);
  expect(both.present?.slice(0, 3)).toEqual([true, true, false]);
  expect(
    sumHours([
      { hours: zeros(24), present: p },
      { hours: zeros(24), present: null },
    ]).present,
  ).toBeNull();
});
