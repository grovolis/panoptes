import type { ComponentChildren } from "preact";
import { useId } from "preact/hooks";

import { clock } from "../format";
import { ClockIcon } from "../icons";
import { Chip } from "../ui";

// One open suggestion: where it is from, its scope and when, its name, its
// words and its buttons, and at the right what it was drawn from, where that
// adds to the words.
export function Card(props: {
  title: string;
  from: string;
  // Where it applies and when it was suggested; several facts in one card
  // each have their own.
  where?: string | null;
  at?: number;
  acts?: ComponentChildren;
  evidence?: ComponentChildren;
  children: ComponentChildren;
}) {
  const id = useId();
  return (
    <li>
      <article class="panel tu-sugg" aria-labelledby={id}>
        <div class="tu-txt">
          <div class="tu-chips">
            <Chip>{props.from}</Chip>
            {(props.where ?? null) !== null && <Chip>{props.where}</Chip>}
            {props.at !== undefined && (
              <Chip>
                <ClockIcon />
                Suggested {clock(props.at)}
              </Chip>
            )}
          </div>
          <h2 id={id}>{props.title}</h2>
          {props.children}
          {props.acts !== undefined && <div class="tu-acts">{props.acts}</div>}
        </div>
        {props.evidence}
      </article>
    </li>
  );
}
