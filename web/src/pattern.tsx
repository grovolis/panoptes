import type { JSX } from "preact";

// What fingerprint.py masks a varying part with, the place a stream's lines
// showed to vary (clusters.py's <*>), and what Strict privacy numbers its own
// placeholders as (email-2).
const SLOT = /<((?:n|str|key|ip|hex|id|uuid|ts|mac|email)(?:-\d+)?|\*)>/g;

export type PatternPart = string | { slot: string };

export function patternParts(title: string): PatternPart[] {
  const parts: PatternPart[] = [];
  let from = 0;
  for (const match of title.matchAll(SLOT)) {
    if (match.index > from) parts.push(title.slice(from, match.index));
    parts.push({ slot: match[1] ?? "" });
    from = match.index + match[0].length;
  }
  if (from < title.length) parts.push(title.slice(from));
  return parts;
}

// The title comes from the logs, so every part is a text node.
export function Pattern(props: { text: string }): JSX.Element {
  return (
    <>
      {patternParts(props.text).map((part, index) =>
        typeof part === "string" ? (
          part
        ) : (
          <span key={index} class="tok">
            {part.slot}
          </span>
        ),
      )}
    </>
  );
}
