import type { ComponentChildren } from "preact";

import { usePath } from "../router";
import { type Places, SidePages } from "../side";
import { useTitle } from "../ui";
import { UnsavedProvider } from "../unsaved";
import { GROUPS, PAGES, STATUS, pagesOf } from "./index";

// The width under which the frame is a phone's, and this page's list a
// picker.
const PHONE = "(max-width: 820px)";

const PLACES: Places[] = [
  { places: [{ href: STATUS.href, label: STATUS.name }] },
  ...GROUPS.map((group) => ({
    name: group,
    places: pagesOf(group).map((page) => ({
      href: page.href,
      label: page.title,
    })),
  })),
];

// A page's heading: its title, or a sentence in its place while the title
// still names the tab, and under it what the page is for.
export function SettingsHead(props: {
  title: string;
  heading?: string;
  children?: ComponentChildren;
}) {
  useTitle(props.title);
  return (
    <header class="set-head">
      <h1>{props.heading ?? props.title}</h1>
      {props.children !== undefined && <p class="set-lede">{props.children}</p>}
    </header>
  );
}

export function SettingsLayout(props: {
  title: string;
  // False for a page that words its own heading, as Status and Spending do.
  head?: boolean;
  children: ComponentChildren;
}) {
  const path = usePath();
  const page = PAGES.find((one) => one.title === props.title);
  return (
    <div class="set">
      <SidePages
        label="Settings"
        groups={PLACES}
        current={path}
        narrow={PHONE}
      />
      <div class="set-main">
        {props.head !== false && (
          <SettingsHead title={props.title}>{page?.sentence}</SettingsHead>
        )}
        <UnsavedProvider>{props.children}</UnsavedProvider>
      </div>
    </div>
  );
}
