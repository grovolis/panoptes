import { type ComponentChildren, createContext } from "preact";
import { useContext } from "preact/hooks";

import { Link } from "../router";

// How the page opens an issue's pane: in place when a pane is already open,
// keeping the list's place and the way back to it.
export const OpenIssue = createContext<((id: number) => void) | null>(null);

// A link to an issue's pane over the list as it is. A plain press is the
// page's to open; a modified one opens a tab or a window, as on any link.
export function IssueLink(props: {
  id: number;
  href: string;
  class?: string;
  // The issue the pane is on.
  current?: boolean;
  // The link is a row's name, which the keys move between.
  row?: boolean;
  // The whole name, where the link's own text may be cut.
  title?: string;
  children: ComponentChildren;
}) {
  const open = useContext(OpenIssue);
  return (
    <Link
      class={props.class}
      href={props.href}
      title={props.title}
      data-row={props.row === true ? String(props.id) : undefined}
      aria-current={props.current === true ? "true" : undefined}
      onClick={(event) => {
        if (
          open === null ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        ) {
          return;
        }
        event.preventDefault();
        open(props.id);
      }}
    >
      {props.children}
    </Link>
  );
}
