import { render } from "@testing-library/preact";
import { expect, test } from "vitest";

import {
  CheckIcon,
  ChevronRightIcon,
  CloseIcon,
  FoldIcon,
  HostsIcon,
  IssuesIcon,
  LogsIcon,
  SearchIcon,
  SettingsIcon,
  TodayIcon,
  TuningIcon,
} from "./icons";

test("icons are 16 px marks in the text colour that are hidden from assistive technology", () => {
  for (const Icon of [
    ChevronRightIcon,
    CheckIcon,
    CloseIcon,
    FoldIcon,
    TodayIcon,
    IssuesIcon,
    HostsIcon,
    LogsIcon,
    TuningIcon,
    SettingsIcon,
    SearchIcon,
  ]) {
    const { container, unmount } = render(<Icon />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg).toHaveAttribute("width", "16");
    expect(svg).toHaveAttribute("stroke", "currentColor");
    expect(svg).toHaveAttribute("stroke-width", "1.6");
    unmount();
  }
});
