import { fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { useState } from "preact/hooks";
import { expect, test } from "vitest";

import { ApiError } from "../api";
import { MiniBar, Scroll, Section, Tag, Waiting, useRead } from "./parts";
import { ruleFor } from "../test-helpers";

test("a section is a region named by its heading, with what the heading carries beside it", () => {
  render(
    <Section title="Caps" aside={<span>Within the caps</span>}>
      <p>The form</p>
    </Section>,
  );
  const region = screen.getByRole("region", { name: "Caps" });
  expect(region).toHaveClass("panel");
  expect(region).toHaveTextContent("CapsWithin the capsThe form");
  expect(
    screen.getByRole("heading", { level: 2, name: "Caps" }),
  ).toBeInTheDocument();
});

test("a part's heading is a panel's, and its fields stand in columns", () => {
  expect(ruleFor(".set-section > header h2")).toMatch(/font-size:\s*17px;/);
  expect(ruleFor(".set-fields")).toMatch(/minmax\(min\(260px, 100%\), 1fr\)/);
});

test("waiting says what is read, then why it could not be with a way to ask again", () => {
  let asked = 0;
  const view = render(
    <Waiting words="Loading the spend." error={null} onRetry={() => asked++} />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Loading the spend.");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  view.rerender(
    <Waiting
      words="Loading the spend."
      error="The hub is busy."
      onRetry={() => asked++}
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("The hub is busy.");
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(asked).toBe(1);
});

function Reader(props: { read: () => Promise<string> }) {
  const [found, setFound] = useState("nothing");
  const first = useRead(props.read, setFound);
  return (
    <>
      <p>{found}</p>
      <p>{first.error ?? "no error"}</p>
      <button type="button" onClick={first.again}>
        Again
      </button>
    </>
  );
}

test("a first read is made on arrival and again when asked, the error gone while it is", async () => {
  const answers: (() => Promise<string>)[] = [
    () => Promise.reject(new ApiError(503, "The hub is busy.")),
    () => Promise.resolve("the spend"),
  ];
  let reads = 0;
  render(
    <Reader
      read={() => (answers[reads++] ?? answers[1])?.() as Promise<string>}
    />,
  );
  await screen.findByText("The hub is busy.");
  expect(screen.getByText("nothing")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Again" }));
  await screen.findByText("the spend");
  expect(screen.getByText("no error")).toBeInTheDocument();
  expect(reads).toBe(2);
});

test("a slower answer to an earlier try never replaces a later one", async () => {
  let release: (value: string) => void = () => undefined;
  const slow = new Promise<string>((resolve) => {
    release = resolve;
  });
  let reads = 0;
  render(
    <Reader
      read={() => (reads++ === 0 ? slow : Promise.resolve("the later one"))}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Again" }));
  await screen.findByText("the later one");
  release("the earlier one");
  await waitFor(() => {
    expect(reads).toBe(2);
  });
  expect(screen.queryByText("the earlier one")).not.toBeInTheDocument();
});

test("a table's scrolling region can be reached by the keyboard and is named", () => {
  render(
    <Scroll label="Recent runs, a table">
      <table />
    </Scroll>,
  );
  const region = screen.getByRole("region", { name: "Recent runs, a table" });
  expect(region).toHaveAttribute("tabindex", "0");
});

test("a small bar is as long as its figure's share of the most, and says nothing", () => {
  const { container } = render(
    <>
      <MiniBar value={25} most={100} />
      <MiniBar value={300} most={100} />
      <MiniBar value={5} most={0} />
    </>,
  );
  const bars = [...container.querySelectorAll<HTMLElement>(".set-bar")];
  expect(bars.map((bar) => bar.getAttribute("aria-hidden"))).toEqual([
    "true",
    "true",
    "true",
  ]);
  expect(bars.map((bar) => bar.querySelector("i")?.style.width)).toEqual([
    "25%",
    "100%",
    "0%",
  ]);
});

test("a tag is a few plain words", () => {
  render(<Tag>Pushover</Tag>);
  expect(screen.getByText("Pushover")).toHaveClass("set-tag");
});
