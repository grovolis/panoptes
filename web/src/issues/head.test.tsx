import { cleanup, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import {
  FilterAdder,
  FiltersToggle,
  IssuesHead,
  sinceSentence,
  SuggestBand,
} from "./head";

afterEach(cleanup);

const NOW = new Date(2026, 10, 20, 14, 55).getTime();
const YESTERDAY = new Date(2026, 10, 19, 18, 4).getTime();
const TODAY = new Date(2026, 10, 20, 9, 10).getTime();

test("the since sentence", () => {
  expect(sinceSentence({ needs: 2, new: 1, stopped: 2 }, YESTERDAY, NOW)).toBe(
    "Since you last looked, yesterday at 18:04: 2 need you, 1 is new and 2 have stopped.",
  );
  expect(sinceSentence({ needs: 0, new: 1, stopped: 0 }, YESTERDAY, NOW)).toBe(
    "Since you last looked, yesterday at 18:04: 1 is new.",
  );
  expect(sinceSentence({ needs: 1, new: 3, stopped: 1 }, YESTERDAY, NOW)).toBe(
    "Since you last looked, yesterday at 18:04: 1 needs you, 3 are new and 1 has stopped.",
  );
  expect(sinceSentence({ needs: 0, new: 0, stopped: 0 }, YESTERDAY, NOW)).toBe(
    "Since you last looked, yesterday at 18:04: nothing changed.",
  );
  expect(sinceSentence({ needs: 0, new: 0, stopped: 4 }, TODAY, NOW)).toBe(
    "Since you last looked, today at 09:10: 4 have stopped.",
  );
  const earlier = new Date(2026, 10, 17, 9, 12).getTime();
  expect(sinceSentence({ needs: 0, new: 2, stopped: 0 }, earlier, NOW)).toBe(
    "Since you last looked, on 17 November at 09:12: 2 are new.",
  );
});

test("the title is the verdict, with the amber dot only when something needs the owner", () => {
  const { rerender, container } = render(
    <IssuesHead
      verdict="Nothing needs you."
      needs={false}
      jumps={[]}
      since={null}
    >
      <span />
    </IssuesHead>,
  );
  const title = screen.getByRole("heading", { level: 1 });
  expect(title).toHaveTextContent(/^Nothing needs you\.$/);
  expect(container.querySelector(".ihead-dot")).toBeNull();
  rerender(
    <IssuesHead verdict="2 issues need you." needs jumps={[]} since={null}>
      <span />
    </IssuesHead>,
  );
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    /^2 issues need you\.$/,
  );
  expect(container.querySelector(".ihead-dot")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
});

test("the head shows the since line only when there is one", () => {
  const { rerender, container } = render(
    <IssuesHead
      verdict="Nothing needs you."
      needs={false}
      jumps={[]}
      since={null}
    >
      <span />
    </IssuesHead>,
  );
  expect(container.querySelector(".ihead-since")).toBeNull();
  rerender(
    <IssuesHead
      verdict="Nothing needs you."
      needs={false}
      jumps={[]}
      since="Since you last looked, today at 09:10: nothing changed."
    >
      <span />
    </IssuesHead>,
  );
  expect(container.querySelector(".ihead-since")).toHaveTextContent(
    "Since you last looked, today at 09:10: nothing changed.",
  );
});

test("the groups that hold anything are jump links in order", () => {
  render(
    <>
      <IssuesHead
        verdict="Nothing needs you."
        needs={false}
        jumps={[
          { bucket: "live", n: 5, words: "still happening" },
          { bucket: "aside", n: 3, words: "set aside" },
        ]}
        since={null}
      >
        <span />
      </IssuesHead>
      <section id="issues-aside">
        <h2 tabIndex={-1}>Set aside</h2>
      </section>
    </>,
  );
  const links = screen.getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual([
    "5 still happening",
    "3 set aside",
  ]);
  expect(links[0]).toHaveAttribute("href", "#issues-live");
  fireEvent.click(links[1] as HTMLElement);
  expect(document.activeElement).toBe(
    screen.getByRole("heading", { level: 2, name: "Set aside" }),
  );
});

test("the band says how many suggestions wait and links to their review", () => {
  const { rerender, container } = render(
    <SuggestBand n={3} href="/issues/review?source=3" />,
  );
  expect(container.querySelector(".suggest-band")).toHaveTextContent(
    "3 suggestions are waiting. Each takes one press here or in its row, and nothing is applied until you say so.",
  );
  expect(screen.getByRole("link", { name: "Review them" })).toHaveAttribute(
    "href",
    "/issues/review?source=3",
  );
  rerender(<SuggestBand n={1} href="/issues/review" />);
  expect(container.querySelector(".suggest-band b")).toHaveTextContent(
    /^1 suggestion is waiting\.$/,
  );
  rerender(<SuggestBand n={0} href="/issues/review" />);
  expect(container.querySelector(".suggest-band")).toBeNull();
});

test("the filter adder reads Add a filter, then Fewer filters, and is gone while a filter is set", () => {
  let toggled = 0;
  const toggle = () => {
    toggled += 1;
  };
  const { rerender, container } = render(
    <FilterAdder shown={false} set={false} onToggle={toggle} />,
  );
  const button = screen.getByRole("button", { name: "Add a filter" });
  expect(button).toHaveClass("add-filter");
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(button);
  expect(toggled).toBe(1);
  rerender(<FilterAdder shown set={false} onToggle={toggle} />);
  expect(screen.getByRole("button", { name: "Fewer filters" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  rerender(<FilterAdder shown set onToggle={toggle} />);
  expect(container.querySelector(".add-filter")).toBeNull();
});

// A phone's width, as the page reads it through matchMedia.
function onPhone() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 719px)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

test("Filters says whether the filters show, and is offered only on a phone", () => {
  const toggle = vi.fn();
  const desk = render(
    <FiltersToggle open={false} controls="tools" onToggle={toggle} />,
  );
  expect(desk.container.querySelector("button")).toBeNull();
  desk.unmount();
  onPhone();
  const { rerender } = render(
    <FiltersToggle open={false} controls="tools" onToggle={toggle} />,
  );
  const button = screen.getByRole("button", { name: "Filters" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  // Closed, the filters are not on the page to be named.
  expect(button).not.toHaveAttribute("aria-controls");
  fireEvent.click(button);
  expect(toggle).toHaveBeenCalledTimes(1);
  rerender(<FiltersToggle open controls="tools" onToggle={toggle} />);
  expect(button).toHaveAttribute("aria-expanded", "true");
  expect(button).toHaveAttribute("aria-controls", "tools");
});

test("on a phone the head stacks the verdict, the jumps and the since line, and the search goes under it", () => {
  onPhone();
  const { container } = render(
    <IssuesHead
      verdict="2 issues need you."
      needs
      jumps={[{ bucket: "live", n: 5, words: "still happening" }]}
      since="Since you last looked, yesterday at 18:04: nothing changed."
    >
      <input type="search" aria-label="Search issues" />
    </IssuesHead>,
  );
  const head = container.querySelector(".ihead") as HTMLElement;
  expect([...head.children].map((c) => c.tagName)).toEqual(["H1", "DIV", "P"]);
  const find = container.querySelector(".ifind") as HTMLElement;
  expect(find).toContainElement(screen.getByRole("searchbox"));
  // The count and the words stay apart for a screen reader.
  expect(head.querySelector(".ihead-jumps a")).toHaveTextContent(
    "5 still happening",
  );
});

test("on a phone the band is its title and its button", () => {
  onPhone();
  const { container } = render(<SuggestBand n={5} href="/issues/review" />);
  const band = container.querySelector(".suggest-band") as HTMLElement;
  expect(band).toHaveTextContent(/^5 suggestions are waiting\.Review them$/);
});

test("a jump to a group not drawn yet leaves the address as it is", () => {
  window.history.replaceState(null, "", "/issues?q=disk");
  render(
    <IssuesHead
      verdict="Nothing needs you."
      needs={false}
      jumps={[{ bucket: "live", n: 5, words: "still happening" }]}
      since={null}
    >
      <span />
    </IssuesHead>,
  );
  // Not followed, which would put the group's anchor in the address.
  expect(
    fireEvent.click(screen.getByRole("link", { name: "5 still happening" })),
  ).toBe(false);
  expect(window.location.search).toBe("?q=disk");
});
