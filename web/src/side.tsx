import { useId } from "preact/hooks";

import { useMedia } from "./media";
import { Link, navigate } from "./router";
import { count } from "./format";
import { Select } from "./fields";

export type Place = { href: string; label: string; count?: number };

// Places under one name, or under none where they stand apart from the rest.
export type Places = { name?: string; places: Place[] };

function current(href: string, now: string): "page" | undefined {
  return href === now ? "page" : undefined;
}

function Group(props: { group: Places; current: string }) {
  const id = useId();
  const { name, places } = props.group;
  return (
    <>
      {name !== undefined && (
        <p id={id} class="label side-group">
          {name}
        </p>
      )}
      <ul aria-labelledby={name === undefined ? undefined : id}>
        {places.map((place) => (
          <li key={place.href}>
            <Link
              href={place.href}
              aria-current={current(place.href, props.current)}
            >
              {place.label}
              {place.count !== undefined && (
                <span class="n">{count(place.count)}</span>
              )}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function options(places: Place[]) {
  return places.map((place) => (
    <option key={place.href} value={place.href}>
      {place.count === undefined
        ? place.label
        : `${place.label} (${count(place.count)})`}
    </option>
  ));
}

// The pages of a part of the app, in groups: a list at the page's left, or in
// a window that `narrow` matches one picker above it. One of the two is
// rendered, not both with one hidden, so that the pages are named once to a
// screen reader, as the frame's are.
export function SidePages(props: {
  label: string;
  groups: Places[];
  // The address of the page shown.
  current: string;
  narrow: string;
}) {
  if (useMedia(props.narrow)) {
    return (
      <div class="side-picker">
        <Select
          aria-label={`${props.label} page`}
          value={props.current}
          onChange={(event) => {
            navigate(event.currentTarget.value);
          }}
        >
          {props.groups.map((group) =>
            group.name === undefined ? (
              options(group.places)
            ) : (
              <optgroup key={group.name} label={group.name}>
                {options(group.places)}
              </optgroup>
            ),
          )}
        </Select>
      </div>
    );
  }
  return (
    <nav class="panel side-pages" aria-label={props.label}>
      {props.groups.map((group) => (
        <Group key={group.name ?? ""} group={group} current={props.current} />
      ))}
    </nav>
  );
}
