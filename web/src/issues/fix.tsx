// What the owner says fixed an issue: written where they resolved it, and
// said back to them where it has come back.

import { useEffect, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { count, dateOf, plural } from "../format";
import { Act } from "./acts";
import type { Fix, IssueRow } from "./issue";
import { MAX_REASON } from "./reason";

const pathOf = (id: number) => `/api/issues/${String(id)}/fix`;

// Kept with each of them, and the sentence that says so. One that had
// stopped by itself before the resolve has nothing to keep it with.
export async function keepFix(
  issues: Pick<IssueRow, "id">[],
  text: string,
): Promise<string> {
  let kept = 0;
  let refused: unknown = null;
  for (const issue of issues) {
    try {
      await api("PUT", pathOf(issue.id), { text });
      kept += 1;
    } catch (caught) {
      if (!(caught instanceof ApiError) || caught.status !== 409) throw caught;
      refused = caught;
    }
  }
  if (kept === 0 && refused !== null) throw refused as Error;
  return kept === issues.length
    ? "Note kept."
    : `Note kept with ${count(kept)} of ${count(issues.length)}.`;
}

export function FixPart(props: {
  issue: Pick<IssueRow, "id">;
  fix: Fix | null;
  busy: boolean;
  // Work the page reads itself again after, whose sentence it says.
  run: (work: () => Promise<string | null>) => void;
}) {
  const { fix } = props;
  const [writing, setWriting] = useState(false);
  const [text, setText] = useState("");
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (writing) field.current?.focus();
  }, [writing]);

  if (fix !== null && !writing) {
    return (
      <>
        <p>
          <q>{fix.text}</q>
        </p>
        <div class="iss-acts">
          <Act
            small
            busy={props.busy}
            onClick={() => {
              setText(fix.text);
              setWriting(true);
            }}
          >
            Change
          </Act>
          <Act
            small
            quiet
            busy={props.busy}
            onClick={() => {
              props.run(async () => {
                await api("DELETE", pathOf(props.issue.id));
                return "Note removed.";
              });
            }}
          >
            Remove
          </Act>
        </div>
      </>
    );
  }
  const said = text.trim();
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (said === "" || props.busy) return;
        props.run(async () => {
          const words = await keepFix([props.issue], said);
          setWriting(false);
          setText("");
          return words;
        });
      }}
    >
      <label class="iss-reason">
        <span>
          In your own words, for you alone. You see it again if this comes back.
        </span>
        <input
          ref={field}
          class="input"
          type="text"
          maxLength={MAX_REASON}
          value={text}
          onInput={(event) => {
            setText(event.currentTarget.value);
          }}
        />
      </label>
      <div class="iss-acts">
        <button type="submit" class="iss-btn sm">
          Keep note
        </button>
        {writing && (
          <Act
            small
            quiet
            onClick={() => {
              setWriting(false);
            }}
          >
            Cancel
          </Act>
        )}
      </div>
    </form>
  );
}

// How long, in words.
export function awayFor(ms: number): string {
  const minutes = Math.max(1, Math.floor(ms / 60_000));
  if (minutes < 60) return plural(minutes, "minute");
  const hours = Math.floor(minutes / 60);
  return hours < 48
    ? plural(hours, "hour")
    : plural(Math.floor(hours / 24), "day");
}

// What fixed the issue the last time the owner said, now that it is back.
export function LastFix(props: { fix: Fix & { last_time: boolean } }) {
  const { fix } = props;
  const when = dateOf(fix.resolved_ms);
  return (
    <p class="iss-note">
      {fix.last_time ? `Last time, ${when}. ` : `On ${when}. `}
      You wrote: <q>{fix.text}</q>
      {fix.returned_ms !== null &&
        ` It stayed away for ${awayFor(fix.returned_ms - fix.resolved_ms)}.`}
    </p>
  );
}
