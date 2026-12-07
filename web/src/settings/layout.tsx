import type { ComponentChildren } from "preact";
import { useId } from "preact/hooks";

import { useMedia } from "../media";
import { Link, navigate, usePath } from "../router";
import { Select, useTitle } from "../ui";
import { GROUPS, type Group, PAGES, STATUS, pagesOf } from "./index";

// The width under which the frame gives up its sidebar, and this page its
// list with it.
const PHONE = "(max-width: 820px)";

function current(href: string, path: string): "page" | undefined {
  return href === path ? "page" : undefined;
}

function GroupList(props: { group: Group; path: string }) {
  const id = useId();
  return (
    <>
      <p id={id} class="set-group">
        {props.group}
      </p>
      <ul aria-labelledby={id}>
        {pagesOf(props.group).map((page) => (
          <li key={page.href}>
            <Link
              href={page.href}
              aria-current={current(page.href, props.path)}
            >
              {page.title}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function SideList(props: { path: string }) {
  return (
    <nav class="set-nav" aria-label="Settings">
      <ul>
        <li>
          <Link
            href={STATUS.href}
            aria-current={current(STATUS.href, props.path)}
          >
            {STATUS.name}
          </Link>
        </li>
      </ul>
      {GROUPS.map((group) => (
        <GroupList key={group} group={group} path={props.path} />
      ))}
    </nav>
  );
}

function Picker(props: { path: string }) {
  return (
    <div class="set-picker">
      <Select
        aria-label="Settings page"
        value={props.path}
        onChange={(event) => {
          navigate(event.currentTarget.value);
        }}
      >
        <option value={STATUS.href}>{STATUS.name}</option>
        {GROUPS.map((group) => (
          <optgroup key={group} label={group}>
            {pagesOf(group).map((page) => (
              <option key={page.href} value={page.href}>
                {page.title}
              </option>
            ))}
          </optgroup>
        ))}
      </Select>
    </div>
  );
}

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

// One of the list and the picker is rendered, not both with one hidden, so
// that the pages are named once to a screen reader, as the frame's are.
export function SettingsLayout(props: {
  title: string;
  // False for a page that words its own heading, as Status and Spending do.
  head?: boolean;
  children: ComponentChildren;
}) {
  const path = usePath();
  const phone = useMedia(PHONE);
  const page = PAGES.find((one) => one.title === props.title);
  return (
    <div class="set">
      {phone ? <Picker path={path} /> : <SideList path={path} />}
      <div class="set-main">
        {props.head !== false && (
          <SettingsHead title={props.title}>{page?.sentence}</SettingsHead>
        )}
        {props.children}
      </div>
    </div>
  );
}
