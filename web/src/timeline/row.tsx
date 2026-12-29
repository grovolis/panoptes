import { Link } from "../router";
import type { EventRow, RowLink } from "./model";

// What an event says beyond its row: the model's sentence of an issue, or the
// events of a window of maintenance.
export function RowWords(props: { row: EventRow }) {
  const { detail, steps } = props.row;
  return (
    <>
      {detail !== null && <p class="tl-words">{detail}</p>}
      {steps.length > 0 && (
        <ul class="tl-steps">
          {steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ul>
      )}
    </>
  );
}

// Where an event leads. The first of a row's own links is the one most likely
// wanted, so it is the filled one.
export function RowLinks(props: { row: EventRow; links: RowLink[] }) {
  const [first] = props.row.links;
  return (
    <>
      {props.links.map((link) => (
        <Link
          key={link.href}
          class={link === first ? "btn primary" : "btn"}
          href={link.href}
        >
          {link.words}
        </Link>
      ))}
    </>
  );
}
