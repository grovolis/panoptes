import { useContext, useEffect, useId, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { clock, count, lasting } from "../format";
import { useHealth } from "../health";
import { RunContext } from "../tab";
import { Chip, Emblem, Held, State, messageOf } from "../ui";
import { PAGES } from "./index";
import { DOCTOR, RUNS } from "./paths";
import { SettingsHead } from "./layout";
import { Waiting } from "./parts";

export type Check = {
  name: string;
  status: "ok" | "warn" | "fail";
  summary: string;
  fix: string | null;
};

type Doctor = { checked_ms: number; ok: boolean; checks: Check[] };

type LastRun = { started_ms: number; finished_ms: number | null };

type Shown =
  | { kind: "reading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; doctor: Doctor };

// What comes first of the checks that ask something of the owner.
const ORDER: Check["status"][] = ["fail", "warn"];

const HOSTS = { title: "Hosts", href: "/hosts" };

// How the hub's sentences name a settings page.
const NAMED = "Settings, ";

// The page a check without a fix belongs to, by how the doctor names it. A
// check of the hub's own files and environment has none: nothing in the web
// app mends those.
const OWN: [string, string][] = [
  ["source ", HOSTS.title],
  ["model ", "Model providers"],
  ["channel ", "Notifications"],
  ["heartbeat", "Heartbeat"],
  ["registration", "Access"],
  ["addresses", "Access"],
  ["database size", "Watching"],
];

function titled(title: string): { title: string; href: string } | undefined {
  if (title === HOSTS.title) return HOSTS;
  return PAGES.find((page) => page.title === title);
}

// Where a check is mended: the page its fix names ("in Settings, Spending"),
// which for a model stopped by a cap is not the model's own, or else the page
// the check is about.
export function pageOf(
  check: Check,
): { title: string; href: string } | undefined {
  // The doctor wraps its sentences, and a title may straddle the break.
  const fix = (check.fix ?? "").replace(/\s+/g, " ");
  const at = fix.indexOf(NAMED);
  const rest = at < 0 ? null : fix.slice(at + NAMED.length);
  const fromFix =
    rest === null
      ? undefined
      : PAGES.find((page) => rest.startsWith(page.title));
  if (fromFix !== undefined) return fromFix;
  const own = OWN.find(([prefix]) => check.name.startsWith(prefix));
  return own === undefined ? undefined : titled(own[1]);
}

function capital(name: string): string {
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function listed(names: string[]): string {
  const shown = names.slice(0, 3);
  const more = names.length - shown.length;
  if (more > 0) return `${shown.join(", ")} and ${count(more)} more`;
  const last = shown.pop() ?? "";
  return shown.length === 0 ? last : `${shown.join(", ")} and ${last}`;
}

export function verdict(checks: Check[]): string {
  const failed = checks.filter((check) => check.status === "fail");
  if (failed.length > 0) {
    const names = listed(failed.map((check) => check.name));
    return failed.length === 1
      ? `One check failed: ${names}.`
      : `${count(failed.length)} checks failed: ${names}.`;
  }
  const warned = checks.filter((check) => check.status === "warn").length;
  if (warned === 0) return "The hub is healthy.";
  return warned === 1
    ? "The hub is healthy, with one warning."
    : `The hub is healthy, with ${count(warned)} warnings.`;
}

// A check that warns or failed: what it is, what the hub found, what to do
// about it and the page that mends it.
function Problem(props: { check: Check }) {
  const { check } = props;
  const id = useId();
  const page = pageOf(check);
  const failed = check.status === "fail";
  const tone = failed ? "red" : "amber";
  return (
    <article class={`panel set-problem ${tone}`} aria-labelledby={id}>
      <header>
        <Emblem tone={tone}>
          <State kind={failed ? "serious" : "needs"} />
        </Emblem>
        <div>
          <h2 id={id}>{capital(check.name)}</h2>
          <p>{check.summary}</p>
        </div>
        <Chip tone={tone}>{failed ? "Failed" : "Warning"}</Chip>
      </header>
      {(check.fix !== null || page !== undefined) && (
        <div class="set-mend">
          {check.fix !== null && (
            <div class="well">
              <p class="label">What to do</p>
              <p>{check.fix}</p>
            </div>
          )}
          {page !== undefined && <Chip href={page.href}>{page.title}</Chip>}
        </div>
      )}
    </article>
  );
}

function Passed(props: { check: Check }) {
  const { check } = props;
  const page = pageOf(check);
  return (
    <li>
      <State kind="ok">{capital(check.name)}</State>
      <p>{check.summary}</p>
      {page !== undefined && <Chip href={page.href}>{page.title}</Chip>}
    </li>
  );
}

export { DOCTOR, RUNS };

function lastOf(runs: LastRun[]): LastRun | null {
  return runs.find((one) => one.finished_ms !== null) ?? null;
}

// The last pass, where the hub can list its runs; a hub that cannot is still
// shown its checks.
function useLastRun(after: number | null): LastRun | null | undefined {
  const [run, setRun] = useState<LastRun | null | undefined>(() => {
    const had = kept<{ runs: LastRun[] }>(RUNS);
    return had === undefined ? undefined : lastOf(had.runs);
  });
  useEffect(() => {
    let current = true;
    readKept<{ runs: LastRun[] }>(RUNS).then(
      (body) => {
        if (!current) return;
        setRun(lastOf(body.runs));
      },
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [after]);
  return run;
}

function useFocus(): number {
  const [focused, setFocused] = useState(0);
  useEffect(() => {
    const onFocus = () => {
      setFocused((n) => n + 1);
    };
    window.addEventListener("focus", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
    };
  }, []);
  return focused;
}

// Is the hub itself healthy: what failed, the warnings, then what passed. Read on
// arrival, after each of the hub's reads and when the window comes back into
// focus; a failed read keeps what was shown.
export function Status() {
  // The checks this session last read, whose time is said under the
  // heading, until this visit's read lands.
  const [shown, setShown] = useState<Shown>(() => {
    const doctor = kept<Doctor>(DOCTOR);
    return doctor === undefined
      ? { kind: "reading" }
      : { kind: "shown", doctor };
  });
  const [tries, setTries] = useState(0);
  const health = useHealth();
  const lastRead = useContext(RunContext)?.lastMs ?? null;
  const focused = useFocus();
  const run = useLastRun(lastRead);

  useEffect(() => {
    let current = true;
    readKept<Doctor>(DOCTOR).then(
      (doctor) => {
        if (current) setShown({ kind: "shown", doctor });
      },
      (failed: unknown) => {
        if (!current) return;
        setShown((was) =>
          was.kind === "shown"
            ? was
            : { kind: "failed", message: messageOf(failed) },
        );
      },
    );
    return () => {
      current = false;
    };
  }, [tries, lastRead, focused]);

  if (shown.kind !== "shown") {
    return (
      <>
        <SettingsHead title="Settings" heading="Status" />
        {shown.kind === "reading" ? (
          <Held
            words="Reading the hub's checks."
            count={6}
            shape="row"
            class="panel set-held"
          />
        ) : (
          <Waiting
            words="Reading the hub's checks."
            error={shown.message}
            onRetry={() => {
              setShown({ kind: "reading" });
              setTries((n) => n + 1);
            }}
          />
        )}
      </>
    );
  }

  const { doctor } = shown;
  const problems = ORDER.flatMap((status) =>
    doctor.checks.filter((check) => check.status === status),
  );
  const passed = doctor.checks.filter((check) => check.status === "ok");
  const facts = [
    health.kind === "reported" ? `Version ${health.health.version}.` : null,
    run === undefined
      ? null
      : run === null || run.finished_ms === null
        ? "No pass has finished yet."
        : `The last pass began at ${clock(run.started_ms)} and took ${lasting(run.started_ms, run.finished_ms)}.`,
    `These checks were made at ${clock(doctor.checked_ms)}.`,
  ].filter((fact) => fact !== null);

  return (
    <>
      <SettingsHead title="Settings" heading={verdict(doctor.checks)}>
        {facts.join(" ")}
      </SettingsHead>
      {/* The doctor's names can repeat, as two hosts of one name would. */}
      {problems.map((check, at) => (
        <Problem key={`${String(at)}-${check.name}`} check={check} />
      ))}
      {passed.length > 0 && (
        <ul class="panel set-passed" aria-label="Checks that passed">
          {passed.map((check, at) => (
            <Passed key={`${String(at)}-${check.name}`} check={check} />
          ))}
        </ul>
      )}
      <p class="set-note">
        The same checks as <code>panoptes doctor</code>.
      </p>
    </>
  );
}
