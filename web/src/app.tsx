import type {
  ComponentChildren,
  ComponentType,
  FunctionComponent,
} from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, onSignedOut } from "./api";
import { GateColumn } from "./brand";
import { firstReads, pageCode, stopWarming, warmUp } from "./ahead";
import { firstReadsOf } from "./first-reads";
import { forgetKept, readAhead } from "./kept";
import { describeHealth, type HealthState, useHealth } from "./health";
import {
  type Code,
  codeOf,
  CONNECT,
  DIGESTS,
  HOSTS,
  ISSUES,
  LOGS,
  REVIEW,
  SETTINGS,
  SETUP,
  SIGN_IN,
  TIMELINE,
  TUNING,
  useCode,
} from "./pages";
import { Link, match, navigate, usePath } from "./router";
import type { Via } from "./settings/account";
import { Today } from "./today/today";
import type { RunTiming } from "./run";
import { RunContext } from "./tab";
import { isTab } from "./tuning/tabs";
import { type Section, Shell } from "./shell";
import { Tips } from "./tip";
import { Toaster } from "./toast";
import { Button, type Kind, State, useTitle } from "./ui";

// Given here, where every page is known, so that a link need import none.
firstReads(firstReadsOf);
pageCode((href) => {
  const page = codeOf(href);
  return page === null ? null : page.load;
});

// The page the app opens at is loaded beside the hub's first answer, rather
// than after it.
void codeOf(window.location.pathname)
  ?.load()
  .catch(() => undefined);

// A page from code built apart, drawn only once `useCode` has said that its
// code is in.
function apart<M, P extends object>(
  page: Code<M>,
  pick: (module: M) => ComponentType<P>,
): FunctionComponent<P> {
  return (props: P) => {
    const found = page.loaded();
    if (found === null) throw new Error("A page was drawn before its code.");
    const Drawn = pick(found);
    return <Drawn {...props} />;
  };
}

const IssuesPage = apart(ISSUES, (m) => m.IssuesPage);
const ReviewPage = apart(REVIEW, (m) => m.ReviewPage);
const HostsPage = apart(HOSTS, (m) => m.HostsPage);
const Logs = apart(LOGS, (m) => m.Logs);
const TimelinePage = apart(TIMELINE, (m) => m.TimelinePage);
const Digests = apart(DIGESTS, (m) => m.Digests);
const Digest = apart(DIGESTS, (m) => m.Digest);
const Tuning = apart(TUNING, (m) => m.Tuning);
const SettingsLayout = apart(SETTINGS, (m) => m.SettingsLayout);
const Status = apart(SETTINGS, (m) => m.Status);
const ModelProviders = apart(SETTINGS, (m) => m.ModelProviders);
const VolumePrivacy = apart(SETTINGS, (m) => m.VolumePrivacy);
const Spending = apart(SETTINGS, (m) => m.Spending);
const Notifications = apart(SETTINGS, (m) => m.Notifications);
const HeartbeatPage = apart(SETTINGS, (m) => m.HeartbeatPage);
const DryRun = apart(SETTINGS, (m) => m.DryRun);
const Watching = apart(SETTINGS, (m) => m.Watching);
const Diagnostics = apart(SETTINGS, (m) => m.Diagnostics);
const AppearancePage = apart(SETTINGS, (m) => m.AppearancePage);
const RebuildPage = apart(SETTINGS, (m) => m.RebuildPage);
const AccountSettings = apart(SETTINGS, (m) => m.AccountSettings);
const AccessPage = apart(SETTINGS, (m) => m.AccessPage);
const Wizard = apart(SETUP, (m) => m.Wizard);
const SignIn = apart(SIGN_IN, (m) => m.SignIn);
const Connect = apart(CONNECT, (m) => m.Connect);

type AuthState = {
  account: boolean;
  signed_in: boolean;
  setup_complete: boolean;
  // A passkey exists for the address the page was reached at.
  passkey: boolean;
  passkeys_possible: boolean;
  via: Via;
  // Why the proxy's name was refused, in the hub's words, or null.
  proxy_mismatch: string | null;
};

// What the account page needs to know of the session it is shown in.
type Session = { via: Via; passkey: boolean };

type Screen =
  | { kind: "loading" }
  | { kind: "unavailable" }
  | { kind: "wizard"; from: 1 | 4; session: Session }
  | {
      kind: "sign-in";
      notice?: string | undefined;
      mismatch: string | null;
      passkey: boolean;
    }
  | { kind: "home"; session: Session };

function screenFor(state: AuthState, notice?: string): Screen {
  const session = { via: state.via, passkey: state.passkey };
  if (!state.account) return { kind: "wizard", from: 1, session };
  if (!state.signed_in) {
    return {
      kind: "sign-in",
      notice,
      mismatch: state.proxy_mismatch,
      passkey: state.passkey,
    };
  }
  if (!state.setup_complete) return { kind: "wizard", from: 4, session };
  return { kind: "home", session };
}

const ACCOUNT_PATH = "/settings/account";

// A hub that does not answer is out of reach; one that answers but cannot
// say who is signed in needs its owner.
const HUB_KINDS: Record<HealthState["kind"], Kind> = {
  loading: "quiet",
  unreachable: "serious",
  reported: "needs",
};

function Unavailable(props: { onRetry: () => void }) {
  const health = useHealth();
  // The hub answers /api/health even when it cannot read its database, which
  // is the likeliest reason for a state it could not give.
  const text =
    health.kind === "reported" && health.health.checks.database === "ok"
      ? "The hub could not say who is signed in."
      : describeHealth(health);
  return (
    <GateColumn
      version={health.kind === "reported" ? health.health.version : undefined}
      needs={health.kind !== "loading"}
      heading
    >
      <section class="gate-panel gate-down" aria-label="The hub">
        <p role="status">
          <State kind={HUB_KINDS[health.kind]}>{text}</State>
        </p>
        <div class="gate-acts">
          <Button onClick={props.onRetry}>Try again</Button>
        </div>
      </section>
    </GateColumn>
  );
}

function NoSuchPage() {
  useTitle("No such page");
  return (
    <div class="lost">
      <h1>No such page</h1>
      <p>
        There is no page at this address. <Link href="/">Go to Today</Link>
      </p>
    </div>
  );
}

// A page that moved, as the sources page did from Settings to Hosts: an old
// link or bookmark replaces its entry in the history rather than adding one
// to it, and keeps its query and its hash.
function Redirect(props: { to: string }) {
  useEffect(() => {
    const { search, hash } = window.location;
    navigate(props.to + search + hash, { replace: true });
  }, [props.to]);
  return null;
}

// The sections whose pages hold a list beside what it lists, or a table, and
// take more of a wide window than a column to read.
const WIDE: ReadonlySet<Section> = new Set<Section>([
  "issues",
  "hosts",
  "logs",
  "tuning",
  "settings",
]);

type Page = {
  current: Section | null;
  body: ComponentChildren;
  // The page lays out the whole of the main area itself, as the logs do with
  // their list of services beside the reader.
  whole?: boolean;
};

function pageFor(
  path: string,
  session: Session,
  recoveryCodesLeft: number | null,
  onLeave: () => void,
  onNeeds: (n: number) => void,
  onRun: (t: RunTiming) => void,
  onSuggestions: (n: number) => void,
  onNeedsChanged: () => void,
): Page {
  if (match("/", path) !== null) {
    return {
      current: "today",
      body: (
        <Today
          recoveryCodesLeft={recoveryCodesLeft}
          onNeeds={onNeeds}
          onRun={onRun}
          onSuggestions={onSuggestions}
        />
      ),
    };
  }
  if (match("/issues", path) !== null) {
    return {
      current: "issues",
      whole: true,
      body: <IssuesPage onNeedsChanged={onNeedsChanged} />,
    };
  }
  // Before an issue's own address, which would read "review" as its id.
  if (match("/issues/review", path) !== null) {
    return { current: "issues", body: <ReviewPage /> };
  }
  // The same page with that issue's pane open, so that the list stays as it
  // was while the pane moves from issue to issue.
  const issue = match("/issues/:id", path);
  if (issue !== null) {
    return {
      current: "issues",
      whole: true,
      body: <IssuesPage id={issue.id ?? ""} onNeedsChanged={onNeedsChanged} />,
    };
  }
  if (match("/logs", path) !== null) {
    return { current: "logs", body: <Logs />, whole: true };
  }
  if (match("/timeline", path) !== null) {
    return { current: "timeline", whole: true, body: <TimelinePage /> };
  }
  if (match("/digests", path) !== null) {
    // The digests are earlier days of Today.
    return { current: "today", body: <Digests /> };
  }
  const digest = match("/digests/:id", path);
  if (digest !== null) {
    return {
      current: "today",
      body: <Digest key={digest.id} id={digest.id ?? ""} />,
    };
  }
  if (match("/tuning", path) !== null) {
    return {
      current: "tuning",
      body: <Tuning tab="suggestions" onSuggestions={onSuggestions} />,
    };
  }
  // The first tab's address is the page's own.
  const tab = match("/tuning/:tab", path)?.tab ?? "";
  if (isTab(tab) && tab !== "suggestions") {
    return {
      current: "tuning",
      body: <Tuning tab={tab} onSuggestions={onSuggestions} />,
    };
  }
  if (match("/learning", path) !== null) {
    return { current: "tuning", body: <Redirect to="/tuning" /> };
  }
  if (match("/ignore-rules", path) !== null) {
    return { current: "tuning", body: <Redirect to="/tuning/rules" /> };
  }
  if (match("/settings", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Settings" head={false}>
          <Status />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/model", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Model providers">
          <ModelProviders />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/volume", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Volume and privacy">
          <VolumePrivacy />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/spending", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Spending" head={false}>
          <Spending />
        </SettingsLayout>
      ),
    };
  }
  if (match("/hosts", path) !== null) {
    return {
      current: "hosts",
      body: <HostsPage />,
      whole: true,
    };
  }
  const host = match("/hosts/:id", path);
  if (host !== null) {
    return {
      current: "hosts",
      body: <HostsPage id={host.id ?? ""} />,
      whole: true,
    };
  }
  const service = match("/hosts/:id/services/:stream", path);
  if (service !== null) {
    return {
      current: "hosts",
      body: <HostsPage id={service.id ?? ""} stream={service.stream ?? ""} />,
      whole: true,
    };
  }
  if (match("/settings/sources", path) !== null) {
    return { current: "hosts", body: <Redirect to="/hosts" /> };
  }
  if (match("/settings/notifications", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Notifications">
          <Notifications />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/heartbeat", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Heartbeat">
          <HeartbeatPage />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/dry-run", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Dry run">
          <DryRun />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/watching", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Watching">
          <Watching />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/diagnostics", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Diagnostics">
          <Diagnostics />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/appearance", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Appearance">
          <AppearancePage />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/rebuild", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Rebuild">
          <RebuildPage via={session.via} passkey={session.passkey} />
        </SettingsLayout>
      ),
    };
  }
  if (match(ACCOUNT_PATH, path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Account and security">
          <AccountSettings
            via={session.via}
            passkey={session.passkey}
            onLeave={onLeave}
          />
        </SettingsLayout>
      ),
    };
  }
  if (match("/settings/access", path) !== null) {
    return {
      current: "settings",
      body: (
        <SettingsLayout title="Access">
          <AccessPage via={session.via} passkey={session.passkey} />
        </SettingsLayout>
      ),
    };
  }
  return {
    // An address under Settings that names no page is still in Settings.
    current: path.startsWith("/settings/") ? "settings" : null,
    body: <NoSuchPage />,
  };
}

// Reachable before setup is finished, from the notice on the Docker step, for
// an owner who reloaded before saving the recovery codes.
function SetupAccount(props: { session: Session; onLeave: () => void }) {
  useTitle("Account and security");
  return (
    <GateColumn width="page">
      <div class="gate-part">
        <p>
          <Link href="/">Back to setup</Link>
        </p>
        <h1>Account and security</h1>
      </div>
      <AccountSettings
        via={props.session.via}
        passkey={props.session.passkey}
        onLeave={props.onLeave}
      />
    </GateColumn>
  );
}

type AttentionBody = {
  // What needs the owner, counted as the owner is told it: issues that began
  // together, or that share a topic on one host, are one thing.
  things: number;
  suggestions: number;
  last_run_ms: number | null;
  next_run_ms: number | null;
  interval_seconds: number;
};

// A read a little after the hub's next one, so that it has finished.
const AFTER_READ_MS = 5_000;

// When to read again: just after the hub's next read, or, while that read is
// late, after 5 s doubling with each late answer, never past the interval.
export function attentionWait(
  body: Pick<AttentionBody, "next_run_ms" | "interval_seconds">,
  now: number,
  late: number,
): number {
  const interval = body.interval_seconds * 1000;
  if (body.next_run_ms === null) return interval;
  const due = body.next_run_ms + AFTER_READ_MS - now;
  if (due >= AFTER_READ_MS) return due;
  return Math.min(interval, AFTER_READ_MS * 2 ** late);
}

// The bar's own read of what needs attention and when the hub reads, on
// every page: again after each of the hub's reads and whenever the tab comes
// back. A failed read keeps what was shown; a page that reads the dashboard
// still reports at once.
function useAttention(
  on: boolean,
  setNeeds: (n: number) => void,
  setSuggestions: (n: number) => void,
  setRun: (t: RunTiming) => void,
  // Counts up when a page has seen the count change, to read it again at once.
  asked: number,
) {
  useEffect(() => {
    if (!on) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let late = 0;
    async function read() {
      window.clearTimeout(timer);
      let wait = 60_000;
      try {
        const body = await api<AttentionBody>(
          "GET",
          "/api/attention",
          undefined,
          controller.signal,
        );
        setNeeds(body.things);
        setSuggestions(body.suggestions);
        setRun({
          lastMs: body.last_run_ms,
          nextMs: body.next_run_ms,
          intervalS: body.interval_seconds,
        });
        const now = Date.now();
        wait = attentionWait(body, now, late);
        const overdue =
          body.next_run_ms !== null &&
          body.next_run_ms + AFTER_READ_MS - now < AFTER_READ_MS;
        late = overdue ? late + 1 : 0;
      } catch {
        if (controller.signal.aborted) return;
      }
      timer = window.setTimeout(() => void read(), wait);
    }
    function again() {
      if (document.visibilityState !== "hidden") void read();
    }
    void read();
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", again);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.removeEventListener("focus", again);
      document.removeEventListener("visibilitychange", again);
    };
  }, [on, asked]);
}

// The code a screen needs before it can be drawn.
function codeFor(
  screen: Screen,
  path: string,
  connecting: boolean,
): Code<unknown>[] {
  switch (screen.kind) {
    case "loading":
    case "unavailable":
      return [];
    case "wizard":
      return screen.from === 4 && match(ACCOUNT_PATH, path) !== null
        ? [SETTINGS]
        : [SETUP];
    case "sign-in":
      return [SIGN_IN];
    case "home": {
      if (connecting) return [CONNECT];
      const page = codeOf(path);
      return page === null ? [] : [page];
    }
  }
}

function Screens() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });
  const [recoveryCodesLeft, setRecoveryCodesLeft] = useState<number | null>(
    null,
  );
  // Known once Today has been read.
  const [needs, setNeeds] = useState<number | undefined>(undefined);
  // Open suggestions, which the nav counts but which never need attention.
  const [suggestions, setSuggestions] = useState<number | undefined>(undefined);
  // Likewise the hub's last and next read, which the bar counts by.
  const [run, setRun] = useState<RunTiming | undefined>(undefined);
  const path = usePath();
  // Several requests refused at once would each ask for the state again.
  const loading = useRef(false);

  function load(notice?: string) {
    if (loading.current) return;
    loading.current = true;
    api<AuthState>("GET", "/api/auth/state")
      .then(
        (state) => {
          const next = screenFor(state, notice);
          // Before the screen is drawn, so that nothing read in the session
          // that ended is there for the next to draw.
          if (next.kind !== "home") forgetKept();
          setScreen(next);
        },
        () => {
          forgetKept();
          setScreen({ kind: "unavailable" });
        },
      )
      .finally(() => {
        loading.current = false;
      });
  }

  function forget() {
    setNeeds(undefined);
    setSuggestions(undefined);
    setRun(undefined);
  }

  useEffect(() => {
    onSignedOut(() => {
      readAhead(false);
      stopWarming();
      forget();
      load("Your session has ended. Sign in again.");
    });
    load();
  }, []);

  // The consent page stands alone, on a listener that serves nothing else.
  const connecting = match("/connect", path) !== null;
  const [asked, setAsked] = useState(0);
  useAttention(
    screen.kind === "home" && !connecting,
    setNeeds,
    setSuggestions,
    setRun,
    asked,
  );

  // What Today said belongs to the session that read it.
  useEffect(() => {
    if (screen.kind !== "home") forget();
  }, [screen.kind]);

  // Signed in, the main pages are read ahead while the browser is idle, and
  // any page as a link to it is about to be pressed; signed out, nothing is.
  const reading = screen.kind === "home" && !connecting;
  useEffect(() => {
    if (!reading) return;
    readAhead(true);
    warmUp();
    return () => {
      readAhead(false);
      stopWarming();
    };
  }, [reading]);

  // After each of the hub's passes the pages read ahead are out of date, so
  // they are read ahead again; the first time the frame learns of a pass is
  // no new one.
  const lastRun = run?.lastMs ?? null;
  const seenRun = useRef(lastRun);
  useEffect(() => {
    const before = seenRun.current;
    seenRun.current = lastRun;
    if (reading && before !== null && lastRun !== null && before !== lastRun) {
      warmUp();
    }
  }, [lastRun]);

  function leave() {
    setRecoveryCodesLeft(null);
    load();
  }

  const ready = useCode(codeFor(screen, path, connecting));
  // The last address drawn with its page's code in. While the next page's
  // code is on its way, a few milliseconds from the service worker, the page
  // before stays drawn, rather than an empty frame.
  const drawn = useRef<string | null>(null);
  if (ready && screen.kind === "home") drawn.current = path;
  const checking = (
    <GateColumn>
      <p role="status" class="gate-wait">
        Checking the hub.
      </p>
    </GateColumn>
  );
  if (!ready && screen.kind !== "home") return checking;

  switch (screen.kind) {
    case "loading":
      return checking;
    case "unavailable":
      return (
        <Unavailable
          onRetry={() => {
            setScreen({ kind: "loading" });
            load();
          }}
        />
      );
    case "wizard":
      if (screen.from === 4 && match(ACCOUNT_PATH, path) !== null) {
        return <SetupAccount session={screen.session} onLeave={leave} />;
      }
      return (
        <Wizard
          from={screen.from}
          onDone={() => {
            load();
          }}
        />
      );
    case "sign-in":
      return (
        <SignIn
          notice={screen.notice}
          mismatch={screen.mismatch}
          passkey={screen.passkey}
          onSignedIn={(left) => {
            setRecoveryCodesLeft(left);
            load();
          }}
        />
      );
    case "home": {
      if (connecting) {
        return ready ? <Connect session={screen.session} /> : checking;
      }
      const at = ready ? path : drawn.current;
      // A first page whose code is not in yet: the frame alone, for as long.
      const page: Page =
        at === null
          ? { current: null, body: null }
          : pageFor(
              at,
              screen.session,
              recoveryCodesLeft,
              leave,
              setNeeds,
              setRun,
              setSuggestions,
              () => {
                setAsked((n) => n + 1);
              },
            );
      return (
        <Shell
          current={page.current}
          needs={needs}
          suggestions={suggestions}
          run={run}
        >
          <RunContext.Provider value={run}>
            {/* A page that does not lay out the whole main area sits in the page box. */}
            {page.whole === true ? (
              page.body
            ) : (
              <div
                class={
                  page.current !== null && WIDE.has(page.current)
                    ? "page wide"
                    : "page"
                }
              >
                {page.body}
              </div>
            )}
          </RunContext.Provider>
        </Shell>
      );
    }
  }
}

export function App() {
  return (
    <>
      <Screens />
      <Toaster />
      <Tips />
    </>
  );
}
