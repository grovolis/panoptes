import { Link } from "../router";
import type { EventRow } from "./model";

// What a row says once opened, and where it leads: the list opens it in place
// and the lanes show it for the mark chosen, so the two never say different
// things of one event.
export function RowBody(props: { row: EventRow }) {
  const { row } = props;
  return (
    <>
      {row.detail !== null && <p>{row.detail}</p>}
      {row.steps.length > 0 && (
        <ul class="evt-steps">
          {row.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ul>
      )}
      {row.links.length > 0 && (
        <p class="acts">
          {row.links.map((link, at) => (
            <Link
              key={link.href}
              class={at === 0 ? "btn primary" : "btn"}
              href={link.href}
            >
              {link.words}
            </Link>
          ))}
        </p>
      )}
    </>
  );
}
