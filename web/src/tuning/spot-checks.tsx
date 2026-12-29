import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { Link } from "../router";
import { ErrorAlert, messageOf } from "../ui";
import { Act, Failed, Head, on, Panel, Reading } from "./parts";

export type Check = {
  id: number;
  issue_id: number;
  // The issue's title and where it is from: text from a log, shown as text.
  title: string;
  source: string;
  stream: string | null;
  // What the owner said of it, once they have: `right` or `missed`.
  answer: string | null;
  answered_ms: number | null;
};

type Body = {
  // The Monday the week began on, in the digest's time zone.
  week_start_ms: number;
  checks: Check[];
  // The checks answered in the last 90 days, and those of them that should
  // have reached the owner.
  checked: number;
  missed: number;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; body: Body };

// How the answered checks have gone, in one sentence.
export function tallyWords(checked: number, missed: number): string {
  if (checked === 0) return "";
  const said =
    missed === 0
      ? "none"
      : missed === checked && checked > 1
        ? "all"
        : count(missed);
  return checked === 1
    ? `The one silence you have checked in the last 90 days ${missed === 1 ? "should have reached you" : "was right"}.`
    : `Of the ${plural(checked, "silence")} you have checked in the last 90 days, ${said} should have reached you.`;
}

const SAID: Record<string, string> = {
  right: "You said this was right.",
  missed:
    "You said this should have reached you. It is pinned to the digest from now on.",
};

function Framed(props: { children: ComponentChildren }) {
  return (
    <>
      <Head
        title="Kept from you"
        note="Each week Panoptes shows three things it judged noise and never told you of, so that a wrong silence is found. Saying one should have reached you pins it to the digest."
      />
      <Panel>{props.children}</Panel>
    </>
  );
}

// The week's spot check: three things a model judged noise and never told
// the owner of, each to be called right or wrong. `through`, on a digest's
// page, is the end of the digest's period: the checks are shown there only
// for a digest of the week they were drawn in, and nothing is shown at all
// where there is nothing to check.
export function SpotChecks(props: { through?: number }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [asked, setAsked] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const beside = props.through !== undefined;

  useEffect(() => {
    let current = true;
    api<Body>("GET", "/api/tuning/spot-checks").then(
      (body) => {
        if (current) setShown({ kind: "shown", body });
      },
      (caught: unknown) => {
        if (current) setShown({ kind: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      current = false;
    };
  }, [asked]);

  function answer(check: Check, said: "right" | "missed") {
    if (busy) return;
    setBusy(true);
    setError(null);
    api<Check>("POST", `/api/tuning/spot-checks/${String(check.id)}`, {
      answer: said,
    })
      .then(
        () => undefined,
        (caught: unknown) => {
          setError(messageOf(caught));
        },
      )
      .finally(() => {
        setBusy(false);
        // Read again whatever the hub said: a refusal means another tab
        // answered first.
        setAsked((was) => was + 1);
      });
  }

  if (shown.kind !== "shown") {
    // A digest's page says nothing of a check it could not read.
    if (beside) return null;
    return (
      <Framed>
        {shown.kind === "loading" ? (
          <Reading>Reading the week's check.</Reading>
        ) : (
          <Failed
            message={shown.message}
            onRetry={() => {
              setShown({ kind: "loading" });
              setAsked((was) => was + 1);
            }}
          />
        )}
      </Framed>
    );
  }
  const { body } = shown;
  const ofThisWeek =
    props.through === undefined || props.through >= body.week_start_ms;
  if (beside && (!ofThisWeek || body.checks.length === 0)) return null;
  const tally = tallyWords(body.checked, body.missed);
  const list = (
    <Framed>
      {body.checks.length === 0 ? (
        <p class="tu-note">Nothing to check this week.</p>
      ) : (
        <ul class="tu-done" aria-label="Kept from you this week">
          {body.checks.map((check) => (
            <li key={check.id}>
              <div>
                <h3>
                  <Link href={`/issues/${String(check.issue_id)}`}>
                    {check.title}
                  </Link>
                </h3>
                <p>
                  {on(
                    check.stream ?? check.source,
                    check.stream === null ? null : check.source,
                  )}
                </p>
                {check.answer !== null && (
                  <p class="tu-quiet">{SAID[check.answer] ?? ""}</p>
                )}
              </div>
              {check.answer === null && (
                <div class="tu-acts">
                  <Act
                    small
                    label={`That was right: ${check.title}`}
                    busy={busy}
                    onClick={() => {
                      answer(check, "right");
                    }}
                  >
                    That was right
                  </Act>
                  <Act
                    small
                    label={`Should have reached me: ${check.title}`}
                    busy={busy}
                    onClick={() => {
                      answer(check, "missed");
                    }}
                  >
                    Should have reached me
                  </Act>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <ErrorAlert message={error} />
      {tally !== "" && <p class="tu-note">{tally}</p>}
    </Framed>
  );
  if (!beside) return list;
  return (
    <section class="tuning" aria-label="Kept from you">
      {list}
    </section>
  );
}
