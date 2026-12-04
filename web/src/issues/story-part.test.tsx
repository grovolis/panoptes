import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { StoryPart } from "./story-part";

test("an issue of a story names it and leads to it", () => {
  render(
    <StoryPart
      story={{
        id: 5,
        shown: 3,
        title: "<b>Three</b> services lost the database",
      }}
    />,
  );
  const part = screen.getByText(/One of 3 issues that began together/);
  // A model's title is text, never markup.
  expect(part.textContent).toBe(
    "One of 3 issues that began together: <b>Three</b> services lost the database. Read the story",
  );
  expect(screen.getByRole("link", { name: "Read the story" })).toHaveAttribute(
    "href",
    "/issues?story=5",
  );
});

test("nothing is said of no story, or of one with a single issue shown", () => {
  const { container } = render(
    <>
      <StoryPart story={null} />
      <StoryPart story={{ id: 5, shown: 1, title: "Alone" }} />
    </>,
  );
  expect(container.textContent).toBe("");
});
