import type { TargetedKeyboardEvent } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "./api";
import { Link, navigate } from "./router";
import type { PickerSource } from "./streams";

// The pages of the frame, which the box always knows.
export const PAGES: readonly (readonly [string, string])[] = [
  ["Today", "/"],
  ["Issues", "/issues"],
  ["Hosts", "/hosts"],
  ["Logs", "/logs"],
  ["Tuning", "/tuning"],
  ["Settings", "/settings"],
];

// As many rows as fit without the list scrolling.
const MOST = 9;
// The fewest letters worth asking the hub about, and the pause in typing
// after which it is asked.
const FEWEST = 2;
const PAUSE_MS = 150;
const ISSUES = 6;

type Place = { label: string; kind: string; href: string };

type Found = {
  id: number;
  title: string;
  source: { name: string };
  stream: { name: string } | null;
};

function placesOf(sources: PickerSource[]): Place[] {
  return [
    ...sources.map((source) => ({
      label: source.name,
      kind: "Host",
      href: `/hosts/${String(source.id)}`,
    })),
    ...sources.flatMap((source) =>
      source.streams
        .filter((stream) => !stream.gone)
        .map((stream) => ({
          label: `${stream.name} on ${source.name}`,
          kind: "Service",
          // Its logs, until a service has a pane of its own on Hosts.
          href: `/logs?stream=${String(stream.id)}`,
        })),
    ),
  ];
}

function issuePlace(issue: Found): Place {
  return {
    label: issue.title,
    kind:
      issue.stream === null
        ? `Issue on ${issue.source.name}`
        : `Issue, ${issue.stream.name} on ${issue.source.name}`,
    href: `/issues/${String(issue.id)}`,
  };
}

// The box that jumps to a page, a host, a service or an issue by name. It
// reads the hosts and services once when it opens, and asks the hub for the
// open issues of a name as it is typed; a read that fails leaves the rest.
// The field keeps the focus throughout: the arrows choose a row and Enter
// opens it, as a combobox does.
export function JumpBox(props: { onClose: () => void }) {
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const [typed, setTyped] = useState("");
  const [places, setPlaces] = useState<Place[]>([]);
  // The issues the hub found, with the name they were found for.
  const [found, setFound] = useState<{ name: string; issues: Place[] }>({
    name: "",
    issues: [],
  });
  const [at, setAt] = useState(0);
  const name = typed.trim().toLowerCase();

  // Before the box is painted, so that what is typed straight after the key
  // that opened it lands in the field and not on the page behind.
  useLayoutEffect(() => {
    field.current?.focus();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    api<{ sources: PickerSource[] }>(
      "GET",
      "/api/sources/streams",
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setPlaces(placesOf(body.sources));
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, []);

  useEffect(() => {
    if (name.length < FEWEST) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      const query = new URLSearchParams({
        status: "open",
        q: name,
        limit: String(ISSUES),
        totals: "0",
      });
      api<{ issues: Found[] }>(
        "GET",
        `/api/issues?${query.toString()}`,
        undefined,
        controller.signal,
      ).then(
        (body) => {
          setFound({ name, issues: body.issues.map(issuePlace) });
        },
        () => undefined,
      );
    }, PAUSE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [name]);

  // Escape closes the box wherever the focus is, as after a press on its edge;
  // heard from the moment the box is there, as its field is focused.
  const close = useRef(props.onClose);
  close.current = props.onClose;
  useLayoutEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      close.current();
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const rows = [
    ...[
      ...PAGES.map(([label, href]) => ({ label, kind: "Page", href })),
      ...places,
    ].filter((place) => place.label.toLowerCase().includes(name)),
    // What the hub found for these letters, and not for earlier ones.
    ...(found.name === name ? found.issues : []),
  ].slice(0, MOST);
  const chosen = Math.min(at, rows.length - 1);
  const optionId = (index: number) => `${id}-row-${String(index)}`;

  function go(place: Place) {
    navigate(place.href);
    props.onClose();
  }

  function onKey(event: TargetedKeyboardEvent<HTMLInputElement>) {
    if (event.key === "Tab") {
      // The field is the box's one stop; the page behind is out of reach.
      event.preventDefault();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (rows.length === 0) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      const next = (chosen + step + rows.length) % rows.length;
      setAt(next);
      // Kept in view where the list is longer than its box. Asked for by
      // name, since the tests' document has no such method.
      const row = document.getElementById(optionId(next));
      if (row !== null && "scrollIntoView" in row) {
        row.scrollIntoView({ block: "nearest" });
      }
    } else if (event.key === "Enter") {
      event.preventDefault();
      const place = rows[chosen];
      if (place !== undefined) go(place);
    }
  }

  return (
    <div
      class="veil"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) props.onClose();
      }}
    >
      <div
        class="palette"
        role="dialog"
        aria-modal="true"
        aria-label="Jump to"
        onMouseDown={(event) => {
          // A press beside the field or on a row leaves the focus in the
          // field, which the keys are read from; the row's click still comes.
          if (event.target !== field.current) event.preventDefault();
        }}
      >
        <input
          ref={field}
          type="text"
          role="combobox"
          aria-label="Jump to a page, host, service or issue"
          aria-autocomplete="list"
          aria-expanded="true"
          aria-controls={`${id}-rows`}
          aria-activedescendant={
            rows.length === 0 ? undefined : optionId(chosen)
          }
          placeholder="Jump to a page, host, service or issue"
          autocomplete="off"
          autocapitalize="off"
          spellcheck={false}
          value={typed}
          onInput={(event) => {
            setTyped(event.currentTarget.value);
            setAt(0);
          }}
          onKeyDown={onKey}
        />
        <ul id={`${id}-rows`} role="listbox" aria-label="Places">
          {rows.map((place, index) => (
            <li
              key={place.href}
              id={optionId(index)}
              role="option"
              aria-selected={index === chosen}
            >
              <Link
                href={place.href}
                tabIndex={-1}
                onClick={(event) => {
                  // A press with a modifier opens a tab and leaves the box.
                  if (
                    event.metaKey ||
                    event.ctrlKey ||
                    event.shiftKey ||
                    event.altKey
                  ) {
                    return;
                  }
                  event.preventDefault();
                  go(place);
                }}
              >
                <span>{place.label}</span>
                <small>{place.kind}</small>
              </Link>
            </li>
          ))}
        </ul>
        {rows.length === 0 && (
          <p class="none" role="status">
            Nothing by that name.
          </p>
        )}
      </div>
    </div>
  );
}
