import type { ComponentChildren } from "preact";

import { Link, usePath } from "../router";
import { PageHead } from "../ui";
import { PAGES } from "./index";

// On a phone the list is hidden and the index page, a crumb away, serves.
export function SettingsLayout(props: {
  title: string;
  children: ComponentChildren;
}) {
  const path = usePath();
  return (
    <div class="settings-layout">
      <nav class="settings-nav" aria-label="Settings">
        {PAGES.map((page) => (
          <Link
            key={page.href}
            href={page.href}
            aria-current={page.href === path ? "page" : undefined}
          >
            {page.title}
          </Link>
        ))}
      </nav>
      <div class="settings-main">
        <PageHead title={props.title}>
          <nav class="crumbs" aria-label="Breadcrumb">
            <Link href="/settings">Settings</Link>
            <span aria-hidden="true">/</span>
            <span class="here">{props.title}</span>
          </nav>
        </PageHead>
        {props.children}
      </div>
    </div>
  );
}
