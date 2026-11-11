import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import {
  CheckIcon,
  ChevronRightIcon,
  CloseIcon,
  ExternalIcon,
  MenuIcon,
} from "./icons";

test("icons are 16 px marks in the text colour that are hidden from assistive technology", () => {
  for (const Icon of [
    MenuIcon,
    CloseIcon,
    ChevronRightIcon,
    CheckIcon,
    ExternalIcon,
  ]) {
    const { container, unmount } = render(<Icon />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg).toHaveAttribute("width", "16");
    expect(svg).toHaveAttribute("stroke", "currentColor");
    unmount();
  }
});
