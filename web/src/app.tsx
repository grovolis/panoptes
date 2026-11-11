import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, onSignedOut } from "./api";
import { SignIn } from "./auth/sign-in";
import { Dashboard } from "./dashboard/dashboard";
import { describeHealth, useHealth } from "./health";
import { Issue } from "./issues/issue";
import { Link, match, usePath } from "./router";
import { AccountSettings } from "./settings/account";
import { Watching } from "./settings/watching";
import { Wizard } from "./setup/wizard";
import { Bare, type Section, Shell } from "./shell";
import { Button, PageHead, useTitle } from "./ui";

type AuthState = {
  account: boolean;
  signed_in: boolean;
  setup_complete: boolean;
};

type Screen =
  | { kind: "loading" }
  | { kind: "unavailable" }
  | { kind: "wizard"; from: 1 | 4 }
  | { kind: "sign-in"; notice?: string | undefined }
  | { kind: "home" };

function screenFor(state: AuthState, notice?: string): Screen {
  if (!state.account) return { kind: "wizard", from: 1 };
  if (!state.signed_in) return { kind: "sign-in", notice };
  if (!state.setup_complete) return { kind: "wizard", from: 4 };
  return { kind: "home" };
}

const ACCOUNT_PATH = "/settings/account";

function Unavailable(props: { onRetry: () => void }) {
  const health = useHealth();
  // The hub answers /api/health even when it cannot read its database, which
  // is the likeliest reason for a state it could not give.
  const text =
    health.kind === "reported" && health.health.checks.database === "ok"
      ? "The hub could not say who is signed in."
      : describeHealth(health);
  return (
    <main class="narrow">
      <h1>Panoptes</h1>
      <p role="status" class="notice">
        {text}
      </p>
      <div class="actions">
        <Button onClick={props.onRetry}>Try again</Button>
      </div>
    </main>
  );
}

function Later(props: { title: string }) {
  return (
    <>
      <PageHead title={props.title} />
      <section class="panel">
        <p class="body muted">Arrives in a later version.</p>
      </section>
    </>
  );
}

function Crumbs() {
  return (
    <nav class="crumbs" aria-label="Breadcrumb">
      <Link href="/settings">Settings</Link>
      <span aria-hidden="true">/</span>
    </nav>
  );
}

type Page = { current: Section | null; body: ComponentChildren };

function pageFor(
  path: string,
  recoveryCodesLeft: number | null,
  onLeave: () => void,
  onOpenIssues: (n: number) => void,
): Page {
  if (match("/", path) !== null) {
    return {
      current: "dashboard",
      body: (
        <Dashboard
          recoveryCodesLeft={recoveryCodesLeft}
          onOpenIssues={onOpenIssues}
        />
      ),
    };
  }
  if (match("/issues", path) !== null) {
    return { current: "issues", body: <Later title="Issues" /> };
  }
  const issue = match("/issues/:id", path);
  if (issue !== null) {
    return {
      current: "issues",
      body: <Issue key={issue.id} id={issue.id ?? ""} />,
    };
  }
  if (match("/logs", path) !== null) {
    return { current: "logs", body: <Later title="Logs" /> };
  }
  if (match("/ignore-rules", path) !== null) {
    return { current: "rules", body: <Later title="Ignore rules" /> };
  }
  if (match("/learning", path) !== null) {
    return { current: "learning", body: <Later title="Learning" /> };
  }
  if (match("/settings", path) !== null) {
    return {
      current: "settings",
      body: (
        <>
          <PageHead title="Settings" />
          <section class="panel" aria-label="Account and security">
            <div class="body row">
              <span>
                Change the password, make new recovery codes or sign out.
              </span>
              <Link href={ACCOUNT_PATH}>Account and security</Link>
            </div>
          </section>
          <Watching />
        </>
      ),
    };
  }
  if (match(ACCOUNT_PATH, path) !== null) {
    return {
      current: "settings",
      body: (
        <>
          <PageHead title="Account and security">
            <Crumbs />
          </PageHead>
          <AccountSettings onLeave={onLeave} />
        </>
      ),
    };
  }
  return {
    current: null,
    body: (
      <>
        <PageHead title="No such page" />
        <section class="panel">
          <p class="body muted">
            There is no page at this address.{" "}
            <Link href="/">Go to the dashboard</Link>
          </p>
        </section>
      </>
    ),
  };
}

// Reachable before setup is finished, from the notice on the Docker step, for
// an owner who reloaded before saving the recovery codes.
function SetupAccount(props: { onLeave: () => void }) {
  useTitle("Account and security");
  return (
    <Bare label="Setup">
      <main class="narrow wide-narrow">
        <div class="page-head">
          <nav class="crumbs" aria-label="Breadcrumb">
            <Link href="/">Back to setup</Link>
          </nav>
          <h1>Account and security</h1>
        </div>
        <AccountSettings onLeave={props.onLeave} />
      </main>
    </Bare>
  );
}

export function App() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });
  const [recoveryCodesLeft, setRecoveryCodesLeft] = useState<number | null>(
    null,
  );
  // Known once the dashboard has been read.
  const [issueCount, setIssueCount] = useState<number | undefined>(undefined);
  const path = usePath();
  // Several requests refused at once would each ask for the state again.
  const loading = useRef(false);

  function load(notice?: string) {
    if (loading.current) return;
    loading.current = true;
    api<AuthState>("GET", "/api/auth/state")
      .then(
        (state) => {
          setScreen(screenFor(state, notice));
        },
        () => {
          setScreen({ kind: "unavailable" });
        },
      )
      .finally(() => {
        loading.current = false;
      });
  }

  useEffect(() => {
    onSignedOut(() => {
      load("Your session has ended. Sign in again.");
    });
    load();
  }, []);

  function leave() {
    setRecoveryCodesLeft(null);
    load();
  }

  switch (screen.kind) {
    case "loading":
      return (
        <Bare>
          <main class="narrow">
            <p role="status" class="muted">
              Checking the hub
            </p>
          </main>
        </Bare>
      );
    case "unavailable":
      return (
        <Bare>
          <Unavailable
            onRetry={() => {
              setScreen({ kind: "loading" });
              load();
            }}
          />
        </Bare>
      );
    case "wizard":
      if (screen.from === 4 && match(ACCOUNT_PATH, path) !== null) {
        return <SetupAccount onLeave={leave} />;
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
          onSignedIn={(left) => {
            setRecoveryCodesLeft(left);
            load();
          }}
        />
      );
    case "home": {
      const page = pageFor(path, recoveryCodesLeft, leave, setIssueCount);
      return (
        <Shell current={page.current} issueCount={issueCount}>
          {page.body}
        </Shell>
      );
    }
  }
}
