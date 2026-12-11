import { useContext, useEffect, useMemo, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { keep, kept, keptMark, readAheadAs } from "../kept";
import { useBeside } from "../beside";
import { useMaintenance } from "../maintenance";
import { useMedia } from "../media";
import { Link, navigate, useQuery } from "../router";
import { useSources } from "../streams";
import { RunContext } from "../tab";
import { amendToast, useToast } from "../toast";
import { Held, messageOf, Select, type Tab, Tabs, useTitle } from "../ui";
import { Act, Ask, Key, RulesWhere } from "./acts";
import {
  address,
  type Filters,
  filtersOf,
  firstDir,
  groupPane,
  narrowed,
  nextSort,
  openedBefore,
  reviewHref,
  type SortKey,
  type TabName,
  TABS,
} from "./address";
import type { Group } from "./group";
import { openOf } from "./group";
import { FilterFold } from "./filter-fold";
import { GroupPane } from "./group-pane";
import type { IssueDetail, IssueRow } from "./issue";
import { OpenIssue } from "./issue-link";
import { IssuePane } from "./issue-pane";
import { typing, useFinePointer, useKeysSetting } from "./keys";
import { MAX_SEARCH } from "./kinds";
import {
  copyGroupDetails,
  fits,
  type ListAction,
  type Offer,
  MUTE_DAY,
  type Outcome,
  outcomeText,
  rowSuggestion,
  runAction,
} from "./list-actions";
import { OfferAsk } from "./offer";
import {
  answered,
  type Change,
  type Changes,
  expected,
  outlasting,
  overlay,
  restored,
} from "./pending";
import { ProblemTable } from "./problem-table";
import {
  everyProblem,
  issuesOf,
  MAX_BULK,
  PAGE,
  type Problem,
  type ProblemsBody,
  readGroup,
  readProblems,
  readTotals,
  suggestsIgnore,
  type Totals,
} from "./problems";
import type { Story } from "./stories";
import { undoOf } from "./undo";
import { issueName, tabOf } from "./words";

// Under this width the frame has no sidebar and the pane covers the screen.
const PHONE = "(max-width: 820px)";
// Under this width the stylesheet lays the pane over the list.
const OVER = "(max-width: 1180px)";
// Under these widths the search and every filter do not fit on one line in
// the list alone, and in the list narrowed for a pane beside it: the frame's
// sidebar, the list's padding and, beside, the pane take the rest.
const CRAMPED = "(max-width: 1111px)";
const CRAMPED_BESIDE = "(max-width: 1611px)";
// Under this width the bar of a selection does not fit on one line in the
// list beside the pane, and its rarer actions wait behind More: a second
// line would push the rows down as the first is ticked.
const TIGHT_BESIDE = "(max-width: 1359px)";
const TYPING_MS = 300;

const TAB_NAMES: Record<TabName, string> = {
  needs: "Needs you",
  ongoing: "Ongoing",
  quiet: "Gone quiet",
  aside: "Set aside",
  resolved: "Resolved",
};

const TYPE_NAMES: [string, string][] = [
  ["observation", "Observation"],
  ["critical", "Critical"],
  ["error", "Error"],
  ["warning", "Warning"],
  ["info", "Info"],
  ["debug", "Debug"],
  ["other", "Other"],
];
// Critical shows while the hub counts any; Debug and Other, which in practice
// are set aside, only while chosen.
const ALWAYS = new Set(["observation", "error", "warning", "info"]);

const SEVERITY_NAMES: [string, string][] = [
  ["alert", "Alert"],
  ["digest", "Digest"],
  ["ignore", "Noise"],
];

const SORTS: [SortKey, string][] = [
  ["state", "What to do first"],
  ["issue", "Name"],
  ["host", "Host"],
  ["svc", "Service"],
  ["began", "Newest"],
  ["last", "Last seen"],
  ["seen", "Most seen"],
];

type Data = {
  // The address the rows were read for.
  key: string;
  body: ProblemsBody;
  totals: Totals | null;
  // The stories of what needs the owner, read with that tab alone.
  stories: Story[];
  needsFrom: Map<number, number> | null;
  // The hub's clock when it answered, and how far it is ahead of this
  // browser's.
  now: number;
  offset: number;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; data: Data };

// What takes an action back, and the rows as they were before it, which are
// drawn again the moment it is asked for.
type Undo = {
  run: () => Promise<void>;
  rows: IssueRow[];
  // The list's rows they stood in, and where.
  shown: { problem: Problem; at: number }[];
  // The tab the action sent them to, where known.
  to: TabName | null;
};

// A question the page asks before it sends anything.
type Asking =
  | { what: "clear"; rows: IssueRow[]; capped: boolean; problems: number }
  | { what: "rules"; rows: IssueRow[]; capped: boolean }
  | { what: "ignore"; rows: IssueRow[] };

// The digest is daily, so its time alone says which one, even tomorrow's.
function digestCovers(nextDigestMs: number | null | undefined): string {
  if (nextDigestMs === null || nextDigestMs === undefined) {
    return "The digest covers them.";
  }
  const at = new Date(nextDigestMs);
  const hhmm = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  return `The digest at ${hhmm} covers them.`;
}

// Each tab in a sentence: what it holds and what becomes of it.
export function tabNote(tab: TabName, totals: Totals | null): string {
  switch (tab) {
    case "needs":
      return "You were alerted about these, or they are new or worse and nobody has looked.";
    case "ongoing":
      return `Seen today and carrying on. ${digestCovers(totals?.next_digest_ms)}`;
    case "quiet":
      return "Nothing seen for twelve hours or more. Any that come back will say so.";
    case "aside": {
      const suggested = totals?.suggested_ignores ?? 0;
      return `Judged harmless, muted, or on a host you turned off. They never alert.${suggested > 0 ? ` Panoptes suggests an ignore rule for ${count(suggested)} of them.` : ""}`;
    }
    case "resolved":
      return "Resolved by you or by Panoptes. One that is seen again comes back.";
  }
}

async function readStories(signal: AbortSignal): Promise<Story[]> {
  try {
    const found = await api<{ stories: Story[] }>(
      "GET",
      "/api/stories",
      undefined,
      signal,
    );
    return found.stories;
  } catch (caught) {
    if (signal.aborted) throw caught;
    // Without its stories the table is still whole, one problem to a row.
    return [];
  }
}

// Since when each issue seen today has needed the owner, for the amber of
// its row's cells.
async function readNeedsFrom(
  signal: AbortSignal,
): Promise<Map<number, number> | null> {
  try {
    const found = await api<{
      issues: { id: number; needs_from_ms: number | null }[];
    }>("GET", "/api/issues/trouble?hours=24", undefined, signal);
    return new Map(
      found.issues.flatMap((issue) =>
        issue.needs_from_ms === null
          ? []
          : [[issue.id, issue.needs_from_ms] as const],
      ),
    );
  } catch (caught) {
    if (signal.aborted) throw caught;
    return null;
  }
}

function SearchField(props: {
  value: string;
  onChange: (value: string) => void;
  field: { current: HTMLInputElement | null };
}) {
  const [text, setText] = useState(props.value);
  const onChange = useRef(props.onChange);
  onChange.current = props.onChange;
  // The address changes it too, when the filters are cleared.
  useEffect(() => {
    if (props.value !== text.trim()) setText(props.value);
  }, [props.value]);
  useEffect(() => {
    if (text.trim() === props.value) return;
    const timer = window.setTimeout(() => {
      onChange.current(text.trim());
    }, TYPING_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [text]);
  return (
    <input
      ref={props.field}
      class="input iss-search"
      type="search"
      placeholder="Search issues"
      aria-label="Search issues"
      aria-keyshortcuts="/"
      maxLength={MAX_SEARCH}
      spellcheck={false}
      autocapitalize="off"
      value={text}
      onInput={(event) => {
        setText(event.currentTarget.value);
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        // Leaves the field and goes no further, so that the pane stays open.
        event.preventDefault();
        event.stopPropagation();
        event.currentTarget.blur();
      }}
    />
  );
}

function Choice(props: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  return (
    <Select
      aria-label={props.label}
      value={props.value}
      onChange={(event) => {
        props.onChange(event.currentTarget.value);
      }}
    >
      {props.options.map(([value, words]) => (
        <option key={value} value={value}>
          {words}
        </option>
      ))}
    </Select>
  );
}

// The keys the page answers to, and the way to turn them off; off, only the
// way to turn them on again.
// On the resolved tab E reopens, and a resolved issue takes nothing else.
function Keys(props: { on: boolean; resolved: boolean; onToggle: () => void }) {
  const keys: [string[], string][] = props.resolved
    ? [
        [["J", "K"], "move"],
        [["Enter"], "open"],
        [["X"], "select"],
        [["E"], "reopen"],
        [["C"], "ask the model"],
        [["Z"], "undo"],
        [["/"], "search"],
      ]
    : [
        [["J", "K"], "move"],
        [["Enter"], "open"],
        [["X"], "select"],
        [["E"], "resolve"],
        [["M"], "mute"],
        [["A"], "take the suggestion"],
        [["I"], "ignore"],
        [["C"], "ask the model"],
        [["Z"], "undo"],
        [["/"], "search"],
      ];
  return (
    <p class="iss-keys">
      {props.on &&
        keys.map(([names, words]) => (
          <span key={words} aria-hidden="true">
            {names.map((name) => (
              <span key={name} class="key">
                {name}
              </span>
            ))}
            {words}
          </span>
        ))}
      <button type="button" class="iss-link" onClick={props.onToggle}>
        {props.on ? "Turn the shortcuts off" : "Turn the shortcuts on"}
      </button>
    </p>
  );
}

function rowLinks(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(".issues [data-row]")];
}

// The row that holds the focus, by its lead's id: its name, its box or its
// suggestion.
function focusedRow(): number | null {
  const active = document.activeElement;
  if (!(active instanceof Element)) return null;
  const id = active.closest("tr")?.querySelector<HTMLElement>("[data-row]")
    ?.dataset.row;
  return id === undefined ? null : Number(id);
}

function readKey(filters: Filters): string {
  return address(filters);
}

function keptKey(key: string): string {
  return `Issues ${key}`;
}

function keptShown(key: string): Shown {
  const data = kept<Data>(keptKey(key));
  return data === undefined ? { kind: "loading" } : { kind: "shown", data };
}

function current(): Filters {
  return filtersOf(new URLSearchParams(window.location.search));
}

// The rows of the list at `asked`, read as the page reads them, or the last
// page when `asked` is past it. `paneTab` is the tab of the issue in the
// pane, for an address that names an issue and no tab.
async function readList(
  asked: Filters,
  had: Data | null,
  paneTab: (signal: AbortSignal) => Promise<TabName | null>,
  signal: AbortSignal,
): Promise<Data | { last: number }> {
  const askedKey = readKey(asked);
  const totalsRead = readTotals(asked, signal).catch(() => ({
    totals: null,
    now: null,
  }));
  // A tab the address names, else the one shown, else the page's choice:
  // the pane's issue's own, or the first that holds anything.
  let tab = asked.tab ?? (had?.key === askedKey ? had.body.tab : null);
  let free = false;
  if (tab === null) {
    const ofPane = await paneTab(signal);
    tab = ofPane ?? "needs";
    free = ofPane === null;
  }
  let body = await readProblems(asked, tab, signal);
  if (free && body.tabs[tab] === 0) {
    const first = TABS.find((name) => body.tabs[name] > 0);
    if (first !== undefined) body = await readProblems(asked, first, signal);
  }
  if (body.problems.length === 0 && body.total > 0 && body.offset > 0) {
    // A page past the last steps back to the last.
    return { last: Math.ceil(body.total / PAGE) };
  }
  const needs = body.tab === "needs";
  const [totals, stories, needsFrom] = await Promise.all([
    totalsRead,
    needs ? readStories(signal) : Promise.resolve([]),
    needs ? readNeedsFrom(signal) : Promise.resolve(null),
  ]);
  const now = body.now_ms;
  return {
    key: askedKey,
    body,
    totals: totals.totals,
    stories,
    needsFrom,
    now,
    offset: now - Date.now(),
  };
}

// Reads the list at this address ahead, kept as the page keeps what it
// read, so that the page opened next draws its rows at once.
export function readIssuesAhead(query: URLSearchParams): Promise<void> {
  const asked = filtersOf(query);
  return readAheadAs(keptKey(readKey(asked)), async (signal) => {
    const found = await readList(
      asked,
      null,
      () => Promise.resolve(null),
      signal,
    );
    // A page past the last is the page's own to step back from.
    if ("last" in found) throw new Error("Past the last page.");
    return found;
  });
}

// Every problem, one row each, by what there is to do about it, with the
// chosen issue's pane beside the list. `id` is the issue at `/issues/:id`.
export function IssuesPage(props: {
  id?: string;
  // The count of what needs the owner is not what it was at the last read:
  // the frame's count, which is the hub's count of things, is read again.
  onNeedsChanged?: () => void;
}) {
  // The tab is named for the issue in the pane, once it is read.
  const [paneName, setPaneName] = useState<string | null>(null);
  const query = useQuery();
  const filters = filtersOf(query);
  const key = readKey(filters);
  const phone = useMedia(PHONE);
  const over = useMedia(OVER);
  const cramped = useMedia(CRAMPED);
  const crampedBeside = useMedia(CRAMPED_BESIDE);
  const tightBeside = useMedia(TIGHT_BESIDE);
  // Folded from the first frame of a pane, so that the line under the
  // heading never takes a second one as the list narrows.
  const folded = props.id !== undefined && !over ? crampedBeside : cramped;
  const tight = props.id !== undefined && !over && tightBeside;
  // On a phone the pane is all there is, and the list waits behind it unread.
  const covered = phone && props.id !== undefined;
  const [sourcesRead, setSourcesRead] = useState(0);
  const sources = useSources(sourcesRead);
  const windows = useMaintenance();
  const toast = useToast();
  // The rows this session last read at this address, until this visit's
  // read lands.
  const [shown, setShown] = useState<Shown>(() => keptShown(key));
  const mark = useRef(keptMark());
  const shownNow = useRef<Shown>(shown);
  shownNow.current = shown;
  const [fetching, setFetching] = useState(false);
  // The rows ticked, each by its lead.
  const [picked, setPicked] = useState<ReadonlySet<number>>(new Set());
  // Whether the selection's rarer actions are shown where they wait behind
  // More.
  const [moreShown, setMoreShown] = useState(false);
  // A new selection starts with them waiting again.
  if (moreShown && picked.size === 0) setMoreShown(false);
  // Every row that matches is ticked, not only those on the page.
  const [allMatching, setAllMatching] = useState(false);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [busy, setBusy] = useState(false);
  // The hub's offer after an action, until the owner answers it.
  const [offer, setOffer] = useState<Offer | null>(null);
  const busyNow = useRef(false);
  const [refresh, setRefresh] = useState(0);
  const undos = useRef<Undo[]>([]);
  // What the owner's actions changed, drawn over the rows read until a read
  // begun after the hub answered has them in it.
  const [changes, setChanges] = useState<Changes>(new Map());
  const changesNow = useRef<Changes>(changes);
  const acts = useRef(0);
  const readsBegun = useRef(0);
  // The hub's answers, one action after another, so that an undo or a second
  // action never overtakes the one before; the screen waits for none.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  // The row the focus goes to once the row acted on has left.
  const focusAt = useRef<number | null>(null);
  const reading = useRef<AbortController | null>(null);
  const needsSeen = useRef<number | null>(null);
  const loaded = useRef<string | null>(null);
  // Changed behind the pane on a phone, and read again once it closes.
  const stale = useRef(false);
  const search = useRef<HTMLInputElement | null>(null);
  const paneIssue = useRef<IssueDetail | null>(null);
  // The group in the pane, when the pane is a group's, for the keys.
  const paneGroup = useRef<Group | null>(null);
  // The pane is the one issue opened from its group's pane, which Close and
  // Escape go back to.
  const [fromGroup, setFromGroup] = useState<string | null>(null);
  const paneReload = useRef<(() => Promise<void>) | null>(null);
  const scrollAt = useRef(0);
  const fine = useFinePointer();
  const [keysOn, toggleKeys] = useKeysSetting();
  const keys = fine && keysOn;
  const id = props.id;
  const idNow = useRef(id);
  idNow.current = id;
  const asGroup = id !== undefined && groupPane(query);
  const asGroupNow = useRef(asGroup);
  asGroupNow.current = asGroup;

  // A move that keeps the reader's place in the list, which a change of path
  // would otherwise send to the top.
  function go(path: string, opts: { replace?: boolean; state?: unknown }) {
    const at = window.scrollY;
    navigate(path, opts);
    if (at > 0) window.scrollTo(0, at);
  }

  function choose(change: Partial<Filters>) {
    const was = current();
    const next = { ...was, ...change };
    // Another tab, filter or sort is another table, read from its first page.
    if (change.page === undefined) next.page = 1;
    go(address(next, idNow.current, asGroupNow.current), { replace: true });
  }

  // An issue's pane, or its topic group's: by default the group's when it
  // leads a row of several in the table, so that a row opens as what it is.
  function open(issue: number, as: "auto" | "group" | "one" = "auto") {
    const now = current();
    const group =
      as === "group" ||
      (as === "auto" &&
        shownNow.current.kind === "shown" &&
        shownNow.current.data.body.problems.some(
          (p) => p.lead.id === issue && p.members > 1,
        ));
    if (as !== "one") setFromGroup(null);
    if (idNow.current === undefined) {
      scrollAt.current = window.scrollY;
      // The list's own address, which Close goes back to.
      go(address(now, issue, group), { state: { pane: address(now) } });
    } else {
      go(address(now, issue, group), {
        replace: true,
        state: window.history.state,
      });
    }
  }

  // The table's link of a row: to its group's pane when it holds several.
  function rowHref(issue: number): string {
    const group = problems.some((p) => p.lead.id === issue && p.members > 1);
    return address(current(), issue, group);
  }

  function close() {
    if (fromGroup !== null && !asGroupNow.current) {
      open(Number(fromGroup), "group");
      return;
    }
    const now = current();
    const state = window.history.state as { pane?: unknown } | null;
    if (state !== null && state.pane === address(now)) window.history.back();
    else go(address(now), { replace: true });
  }

  // An address of the page before this one, whose row or story opens here as
  // its issue's pane.
  const before = id === undefined ? openedBefore(query) : null;
  const beforeKey = before === null ? "" : JSON.stringify(before);
  useEffect(() => {
    if (before === null) return;
    if ("issue" in before) {
      navigate(address(current(), before.issue), { replace: true });
      return;
    }
    const controller = new AbortController();
    api<Story>(
      "GET",
      `/api/stories/${before.story}`,
      undefined,
      controller.signal,
    ).then(
      (story) => {
        const lead =
          story.members.find((member) => member.shown) ?? story.members[0];
        navigate(address(current(), lead?.issue_id), { replace: true });
      },
      () => {
        // A story that is gone leaves the list as it is.
        if (!controller.signal.aborted) {
          navigate(address(current()), { replace: true });
        }
      },
    );
    return () => {
      controller.abort();
    };
  }, [beforeKey]);

  // The tab of the pane's issue, for an address that names an issue and no
  // tab, as a link in a notification does.
  async function tabOfPane(signal: AbortSignal): Promise<TabName | null> {
    if (idNow.current === undefined) return null;
    try {
      const issue = await api<IssueRow>(
        "GET",
        `/api/issues/${encodeURIComponent(idNow.current)}`,
        undefined,
        signal,
      );
      return tabOf(issue);
    } catch (caught) {
      if (signal.aborted) throw caught;
      return null;
    }
  }

  async function read(
    signal: AbortSignal,
    had: Data | null,
  ): Promise<Data | null> {
    const found = await readList(current(), had, tabOfPane, signal);
    if ("last" in found) {
      choose({ page: found.last });
      return null;
    }
    return found;
  }

  // The first read shows that it is reading; one for another address keeps
  // the rows until the new ones come; one that reads the same again says
  // nothing unless it fails.
  async function load(mode: "first" | "changed" | "again") {
    reading.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    readsBegun.current += 1;
    const began = readsBegun.current;
    const had =
      shownNow.current.kind === "shown" ? shownNow.current.data : null;
    if (mode === "first") setShown({ kind: "loading" });
    else setFetching(true);
    try {
      const data = await read(controller.signal, had);
      if (controller.signal.aborted || data === null) return;
      keep(keptKey(data.key), data, mark.current);
      setShown({ kind: "shown", data });
      change((was) => outlasting(was, began));
      const before = needsSeen.current;
      needsSeen.current = data.body.tabs.needs;
      if (before !== null && before !== data.body.tabs.needs) {
        props.onNeedsChanged?.();
      }
    } catch (caught) {
      if (controller.signal.aborted) return;
      // Rows of this address stand, kept or read here, and the failure is
      // said beside them.
      if (had !== null && had.key === readKey(current())) {
        toast(messageOf(caught));
      } else setShown({ kind: "failed", message: messageOf(caught) });
    } finally {
      if (reading.current === controller) setFetching(false);
    }
  }

  useEffect(() => {
    if (covered) return;
    const have = shownNow.current.kind === "shown";
    if (loaded.current === key && have && !stale.current) return;
    const mode = loaded.current === key ? "again" : have ? "changed" : "first";
    if (loaded.current !== key) {
      const had = keptShown(key);
      if (had.kind === "shown") {
        shownNow.current = had;
        setShown(had);
      }
      setPicked(new Set());
      setAllMatching(false);
      setAsking(null);
    }
    loaded.current = key;
    stale.current = false;
    void load(mode);
  }, [key, covered]);

  useEffect(
    () => () => {
      reading.current?.abort();
    },
    [],
  );

  // Back from the pane on a phone, the list is where it was left.
  useEffect(() => {
    if (!covered && phone && scrollAt.current > 0) {
      window.scrollTo(0, scrollAt.current);
      scrollAt.current = 0;
    }
  }, [covered]);

  // A page left open stays true: it reads again after each of the hub's
  // reads and when the tab comes back, but never under the owner's hand.
  const run = useContext(RunContext);
  const lastRun = run?.lastMs ?? null;
  const seenRun = useRef(lastRun);
  const waiting = useRef(false);
  const holding = picked.size > 0 || asking !== null || busy;
  // Asked by listeners set a paint ago, which must see it as it is now.
  const holdingNow = useRef(holding);
  holdingNow.current = holding;

  async function reload(): Promise<void> {
    setRefresh((n) => n + 1);
    const pane = paneReload.current?.() ?? Promise.resolve();
    if (covered) stale.current = true;
    await Promise.all([pane, covered ? Promise.resolve() : load("again")]);
  }

  function again() {
    if (shownNow.current.kind !== "shown" && !covered) return;
    if (holdingNow.current) waiting.current = true;
    else void reload();
  }
  useEffect(() => {
    if (lastRun === seenRun.current) return;
    seenRun.current = lastRun;
    again();
  }, [lastRun]);
  useEffect(() => {
    function back() {
      if (document.visibilityState !== "hidden") again();
    }
    window.addEventListener("focus", back);
    return () => {
      window.removeEventListener("focus", back);
    };
  });
  useEffect(() => {
    if (holding || !waiting.current) return;
    waiting.current = false;
    void reload();
  }, [holding]);

  const readData = shown.kind === "shown" ? shown.data : null;
  // The rows as the hub read them, with what the owner has done since.
  const data = useMemo(
    () =>
      readData === null
        ? null
        : { ...readData, body: overlay(readData.body, changes) },
    [readData, changes],
  );
  // The pane's issues as the owner's actions left them.
  const drawn = useMemo(() => {
    const rows = new Map<number, IssueRow>();
    for (const [one, was] of changes)
      if (was.row !== null) rows.set(one, was.row);
    return rows;
  }, [changes]);
  const now = data === null ? Date.now() : Date.now() + data.offset;
  const tab = data?.body.tab ?? filters.tab ?? "needs";
  const problems = data?.body.problems ?? [];
  const totals = data?.totals ?? null;
  const total = data?.body.total ?? 0;
  const pickedProblems = problems.filter((p) => picked.has(p.lead.id));

  // One request at a time across the page and its pane.
  async function locked(work: () => Promise<void>) {
    if (busyNow.current) return;
    busyNow.current = true;
    setBusy(true);
    try {
      await work();
    } finally {
      busyNow.current = false;
      setBusy(false);
    }
  }

  function change(next: (was: Changes) => Changes) {
    const changed = next(changesNow.current);
    if (changed === changesNow.current) return;
    changesNow.current = changed;
    setChanges(changed);
  }

  // The changes of action `act` that the hub has yet to answer, as `settle`
  // would have them.
  function settleAct(
    act: number,
    settle: (one: number, was: Change) => Change | null,
  ) {
    change((was) => {
      const next = new Map(was);
      for (const [one, had] of was) {
        if (had.act !== act || had.settled !== null) continue;
        const now = settle(one, had);
        if (now === null) next.delete(one);
        else next.set(one, now);
      }
      return next;
    });
  }

  // Sent after every action before it has been answered.
  function send<T>(work: () => Promise<T>): Promise<T> {
    const sent = queue.current.then(work);
    queue.current = sent.catch(() => undefined);
    return sent;
  }

  // The rows of `problems` drawn as `action` leaves them, before their
  // issues are read, so that a row of several leaves the moment it is acted
  // on. Answers the action's number, which its issues' own changes take.
  function foresee(problems: Problem[], action: ListAction): number {
    acts.current += 1;
    const act = acts.current;
    const at = Date.now() + (readData?.offset ?? 0);
    change((was) => {
      const next = new Map(was);
      for (const problem of problems) {
        if (!fits(problem.lead, action)) continue;
        for (const one of problem.ids) {
          const row = one === problem.lead.id ? problem.lead : null;
          next.set(one, expected(row, action, at, act));
        }
      }
      return next;
    });
    return act;
  }

  // The action is drawn at once and told in the toast, then sent after any
  // still out; the hub's answer then stands for it, and what it refused is
  // put back and said.
  function act(targets: IssueRow[], action: ListAction, foreseen?: number) {
    const fitting = targets.filter((target) => fits(target, action));
    const actNo = foreseen ?? (acts.current += 1);
    const hubNow = () => Date.now() + (readData?.offset ?? 0);
    const sure = new Set(fitting.map((target) => target.id));
    change((was) => {
      const next = new Map(was);
      // A row of several foreseen whole holds issues that take no part.
      for (const [one, had] of was) {
        if (had.act === actNo && !sure.has(one)) next.delete(one);
      }
      for (const target of fitting) {
        next.set(target.id, expected(target, action, hubNow(), actNo));
      }
      return next;
    });
    if (targets.length === 0) return;
    const at = rowLinks().findIndex(
      (el) => Number(el.dataset.row) === focusedRow(),
    );
    if (at >= 0) focusAt.current = at;
    const sent = send(() => runAction(targets, action));
    const guess: Outcome = {
      done: fitting,
      skipped: targets.length - fitting.length,
      failed: [],
    };
    const said = outcomeText(action, guess);
    const was = new Map(fitting.map((target) => [target.id, target]));
    // As the hub last listed them, before any action of the page's hid them.
    const shownRows = (readData?.body.problems ?? []).flatMap(
      (problem, index) =>
        problem.ids.some((one) => sure.has(one))
          ? [{ problem, at: index }]
          : [],
    );
    const undo: Undo | null =
      fitting.length > 0
        ? {
            rows: fitting,
            shown: shownRows,
            to:
              [...changesNow.current.values()].find((one) => one.act === actNo)
                ?.to ?? null,
            run: async () => {
              const outcome = await sent;
              for (const answer of outcome.done) {
                const back = undoOf(
                  action,
                  was.get(answer.id) ?? answer,
                  answer,
                  hubNow,
                );
                if (back !== null) await back();
              }
            },
          }
        : null;
    if (undo !== null) undos.current.push(undo);
    toast(
      said,
      undo === null
        ? undefined
        : () => {
            void takeBack(undo);
          },
      action.kind === "resolve" && fitting.length > 0
        ? {
            // A reason given after the resolve, kept with each it resolved.
            reason: async (why: string) => {
              const { done } = await sent;
              for (const issue of done) {
                await api("POST", `/api/issues/${String(issue.id)}/reason`, {
                  reason: why,
                });
              }
              return "Reason kept.";
            },
          }
        : {},
    );
    const ticked = picked;
    setPicked(new Set());
    setAllMatching(false);
    void sent.then((outcome) => {
      settled(actNo, outcome);
      // What the hub asks in return for the last of them that it asks for.
      const asked = outcome.done.findLast((answer) => answer.offer != null);
      if (asked?.offer != null) setOffer(asked.offer);
      const text = outcomeText(action, outcome);
      if (text !== said) amendToast(said, text, outcome.done.length === 0);
      if (outcome.done.length === 0 && undo !== null) {
        undos.current = undos.current.filter((u) => u !== undo);
      }
      // What failed stays ticked, to be tried again or looked at.
      if (outcome.failed.length > 0) {
        setPicked((now) => (now.size === 0 ? ticked : now));
      }
      setSourcesRead((n) => n + 1);
      void reload();
    });
  }

  // The hub's rows stand for what it did, and what it refused or found
  // already done is drawn as read again.
  function settled(actNo: number, outcome: Outcome) {
    const at = readsBegun.current;
    const done = new Map(outcome.done.map((answer) => [answer.id, answer]));
    settleAct(actNo, (one) => {
      const answer = done.get(one);
      return answer === undefined ? null : answered(answer, actNo, at);
    });
  }

  // Once the row acted on has left, the focus goes to the one now in its
  // place.
  useEffect(() => {
    const at = focusAt.current;
    if (at === null) return;
    focusAt.current = null;
    const rows = rowLinks();
    rows[Math.min(at, rows.length - 1)]?.focus();
  }, [changes]);

  // The owner's answer to the hub's offer: its suggestion accepted, for
  // good, or dismissed, which the hub remembers.
  function answerOffer(asked: Offer, verb: "accept" | "dismiss") {
    void locked(async () => {
      setOffer(null);
      try {
        await api("POST", `/api/suggestions/${String(asked.id)}/${verb}`, {
          revision: asked.revision,
        });
        toast(
          verb === "accept"
            ? `Log issues from ${asked.stream.name} go to the digest from now on. You can change it under Tuning.`
            : "Left as it is. Panoptes will not ask this again for 90 days.",
        );
      } catch (caught) {
        toast(messageOf(caught));
      }
      await reload();
    });
  }

  function offerAsk(asked: Offer) {
    return (
      <OfferAsk
        offer={asked}
        busy={busy}
        onYes={() => {
          answerOffer(asked, "accept");
        }}
        onOnce={() => {
          answerOffer(asked, "dismiss");
        }}
      />
    );
  }

  // The rows are drawn as they were at once; a refusal draws them as the
  // hub has them and says why.
  async function takeBack(undo: Undo) {
    undos.current = undos.current.filter((u) => u !== undo);
    acts.current += 1;
    const actNo = acts.current;
    change((was) => {
      const next = new Map(was);
      for (const row of undo.rows) next.set(row.id, restored(row, actNo));
      for (const { problem, at } of undo.shown) {
        const lead = next.get(problem.lead.id);
        if (lead === undefined) continue;
        next.set(
          problem.lead.id,
          restored(lead.row ?? problem.lead, actNo, {
            problem,
            at,
            from: undo.to,
          }),
        );
      }
      return next;
    });
    toast("Undone.");
    try {
      await send(undo.run);
      const at = readsBegun.current;
      settleAct(actNo, (_, had) => ({ ...had, settled: at }));
    } catch (caught) {
      settleAct(actNo, () => null);
      toast(messageOf(caught));
    }
    setSourcesRead((n) => n + 1);
    await reload();
  }

  // The pane's own work, such as a severity choice or an assessment, which
  // draws itself at once and holds nothing else of the page meanwhile; the
  // page is read again once the hub has answered.
  function runPane(work: () => Promise<string | null>) {
    void (async () => {
      try {
        const said = await work();
        if (said !== null) toast(said);
      } catch (caught) {
        toast(messageOf(caught));
      }
      await reload();
    })();
  }

  // An action offered in a conversation, whose own requests `work` makes:
  // drawn at once over the issues the page knows, as its own actions are,
  // and sent after any of them still out. A refusal puts them back.
  function drawOffer(
    ids: number[],
    action: ListAction,
    work: () => Promise<IssueRow[]>,
  ): Promise<unknown> {
    acts.current += 1;
    const actNo = acts.current;
    const at = Date.now() + (readData?.offset ?? 0);
    const known = new Map<number, IssueRow>();
    for (const problem of readData?.body.problems ?? []) {
      known.set(problem.lead.id, problem.lead);
    }
    const shownIssue = paneIssue.current;
    if (shownIssue != null) known.set(shownIssue.id, shownIssue);
    change((was) => {
      const next = new Map(was);
      for (const one of ids) {
        const row = was.get(one)?.row ?? known.get(one) ?? null;
        if (row !== null && !fits(row, action)) continue;
        next.set(one, expected(row, action, at, actNo));
      }
      return next;
    });
    const sent = send(work);
    void sent.then(
      (rows) => {
        settled(actNo, { done: rows, skipped: 0, failed: [] });
        void reload();
      },
      () => {
        settleAct(actNo, () => null);
        void reload();
      },
    );
    return sent;
  }

  // The problems an action over the ticks is taken on: those ticked, or with
  // every match ticked the whole tab, read page after page.
  function chosenProblems(): Promise<Problem[]> {
    return allMatching
      ? everyProblem(current(), tab)
      : Promise.resolve(pickedProblems);
  }

  // Each issue of the problems, read where a problem holds several.
  // A failure to read them puts back the rows `foreseen` drew as acted on.
  async function withIssues(
    from: Promise<Problem[]> | Problem[],
    then: (rows: IssueRow[]) => void | Promise<void>,
    foreseen?: number,
  ) {
    let rows: IssueRow[];
    try {
      rows = await issuesOf(await from);
    } catch (caught) {
      if (foreseen !== undefined) settleAct(foreseen, () => null);
      toast(messageOf(caught));
      return;
    }
    await then(rows.slice(0, MAX_BULK));
  }

  function bulk(action: ListAction) {
    const foreseen = foresee(allMatching ? problems : pickedProblems, action);
    void withIssues(
      chosenProblems(),
      (rows) => {
        act(rows, action, foreseen);
      },
      foreseen,
    );
  }

  // The ignore question over the problems' issues, or over `rows` given.
  function askIgnore(from: Promise<Problem[]> | Problem[], given?: IssueRow[]) {
    if (given !== undefined) {
      if (given.some((row) => fits(row, { kind: "ignore" }))) {
        setAsking({ what: "ignore", rows: given });
      } else {
        toast("None of these is a log pattern, so there is no rule to add.");
      }
      return;
    }
    void withIssues(from, (rows) => {
      if (rows.some((row) => fits(row, { kind: "ignore" }))) {
        setAsking({ what: "ignore", rows });
      } else {
        toast("None of these is a log pattern, so there is no rule to add.");
      }
    });
  }

  async function askWhole(what: "clear" | "rules") {
    try {
      const asked = current();
      if (what === "clear") {
        const found = await readGroup(asked, "stopped");
        setAsking({ what, ...found, problems: data?.body.tabs.quiet ?? 0 });
      } else {
        const found = await readGroup(asked, "aside");
        setAsking({
          what,
          rows: found.rows.filter(suggestsIgnore),
          capped: found.capped,
        });
      }
    } catch (caught) {
      toast(messageOf(caught));
    }
  }

  // A suggestion taken from its row or by its key: one that ignores asks
  // first, and the details to copy are the pane's to give.
  function takeSuggestion(issue: IssueRow) {
    const suggested = rowSuggestion(issue);
    if (suggested === null || suggested.run === "copy") return;
    if (suggested.run === "ignore") {
      if (fits(issue, { kind: "ignore" })) {
        setAsking({ what: "ignore", rows: [issue] });
      }
    } else act([issue], suggested.run);
  }

  function pick(ids: number[], on: boolean) {
    if (!on) setAllMatching(false);
    setPicked((was) => {
      const next = new Set(was);
      for (const one of ids) {
        if (on) next.add(one);
        else next.delete(one);
      }
      return next;
    });
  }

  // What a key acts on: the ticked rows, else the row that holds the focus,
  // since the keys move it, else the pane's issue.
  // What the keys act on: the ticked rows, the focused row, else what the
  // pane shows, which is what its own buttons say they act on.
  function keyTargets(): {
    problems: Problem[];
    issue: IssueRow | null;
    group: IssueRow[] | null;
  } {
    if (picked.size > 0) {
      return { problems: pickedProblems, issue: null, group: null };
    }
    const focused = focusedRow();
    const row = problems.find((p) => p.lead.id === focused);
    if (row !== undefined) return { problems: [row], issue: null, group: null };
    if (asGroupNow.current) {
      const group = paneGroup.current;
      return {
        problems: [],
        issue: null,
        group: group === null ? null : openOf(group),
      };
    }
    return { problems: [], issue: paneIssue.current, group: null };
  }

  // The page's keys, on one listener while they are on.
  const handlers = useRef<(event: KeyboardEvent) => void>(() => {});
  handlers.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.repeat) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typing(event.target)) return;
    if (document.querySelector('[aria-modal="true"]') !== null) return;
    if (asking !== null || covered) return;
    const name = event.key.toLowerCase();
    if (name === "/") {
      event.preventDefault();
      search.current?.focus();
      return;
    }
    if (name === "j" || name === "k") {
      const rows = rowLinks();
      if (rows.length === 0) return;
      event.preventDefault();
      // From the pane's row when no row holds the focus.
      const from = focusedRow() ?? paneProblem?.lead.id ?? null;
      const here = rows.findIndex((el) => Number(el.dataset.row) === from);
      const next =
        here < 0
          ? 0
          : Math.max(
              0,
              Math.min(rows.length - 1, here + (name === "j" ? 1 : -1)),
            );
      const row = rows[next];
      row?.focus();
      // With the pane open it follows the row, as a reader's does.
      if (id !== undefined && row !== undefined) {
        open(Number(row.dataset.row));
      }
      return;
    }
    if (name === "z") {
      const last = undos.current.at(-1);
      // An action already done can be taken back while the rows are read
      // again after it.
      if (last !== undefined) {
        event.preventDefault();
        void takeBack(last);
      }
      return;
    }
    if (name === "x") {
      const focused = focusedRow();
      if (focused === null) return;
      event.preventDefault();
      pick([focused], !picked.has(focused));
      return;
    }
    if (name === "c") {
      // The open pane's conversation, wherever it is in the pane; focusing
      // it brings it into view.
      const box = document.querySelector<HTMLTextAreaElement>(
        '.pane .chat-part textarea[aria-label="Your question"]',
      );
      if (box === null) return;
      event.preventDefault();
      box.focus();
      return;
    }
    if (!["e", "m", "a", "i"].includes(name) || busyNow.current) return;
    const target = keyTargets();
    if (target.group !== null) {
      const open = target.group;
      if (open.length === 0 || name === "a") return;
      event.preventDefault();
      if (name === "e") act(open, { kind: "resolve" });
      else if (name === "m") act(open, MUTE_DAY);
      else if (name === "i") askIgnore([], open);
      return;
    }
    if (target.problems.length === 0 && target.issue === null) return;
    event.preventDefault();
    const rows = target.issue === null ? target.problems : Promise.resolve([]);
    const one = target.issue;
    if (name === "e" || name === "m") {
      const reopen =
        one === null ? tab === "resolved" : one.status === "resolved";
      const action: ListAction =
        name === "m"
          ? MUTE_DAY
          : reopen
            ? { kind: "reopen" }
            : { kind: "resolve" };
      if (one !== null) act([one], action);
      else {
        const foreseen = foresee(target.problems, action);
        void withIssues(
          rows,
          (found) => {
            act(found, action, foreseen);
          },
          foreseen,
        );
      }
    } else if (name === "i") {
      if (one === null) askIgnore(rows);
      else if (fits(one, { kind: "ignore" })) {
        setAsking({ what: "ignore", rows: [one] });
      }
    } else {
      const issue =
        one ??
        (target.problems.length === 1 ? target.problems[0]?.lead : undefined);
      if (issue !== undefined) takeSuggestion(issue);
    }
  };
  useEffect(() => {
    if (!keys) return;
    function down(event: KeyboardEvent) {
      handlers.current(event);
    }
    document.addEventListener("keydown", down);
    return () => {
      document.removeEventListener("keydown", down);
    };
  }, [keys]);

  // Escape takes a question back before it closes the pane. Heard on the way
  // down, so that the pane, which listens on the document too, sees it done.
  const asked = useRef(asking);
  asked.current = asking;
  useEffect(() => {
    function down(event: KeyboardEvent) {
      if (event.key !== "Escape" || asked.current === null) return;
      if (document.querySelector('[aria-modal="true"]') !== null) return;
      event.preventDefault();
      setAsking(null);
    }
    document.addEventListener("keydown", down, true);
    return () => {
      document.removeEventListener("keydown", down, true);
    };
  }, []);

  const tabs: Tab[] = TABS.map((name) => ({
    href: address({ ...filters, tab: name, page: 1 }),
    label: TAB_NAMES[name],
    ...(data === null ? {} : { count: data.body.tabs[name] }),
    hot: name === "needs",
  }));
  const typeCounts = totals?.types ?? {};
  const types = TYPE_NAMES.filter(
    ([type]) =>
      ALWAYS.has(type) ||
      (type === "critical" && (typeCounts[type] ?? 0) > 0) ||
      type === filters.type,
  );
  const everything = address({
    ...filters,
    tab: null,
    source: "",
    stream: "",
    severity: "",
    topic: "",
    maintenance: "",
    page: 1,
  });
  const filtered = narrowed(filters) || filters.q !== "" || filters.type !== "";
  const down = totals?.down ?? 0;
  const unread = totals?.unread ?? 0;
  // The page's last action, which the group's pane offers to take back once
  // the whole group is resolved.
  function lastUndo(): (() => void) | null {
    const last = undos.current.at(-1);
    return last === undefined
      ? null
      : () => {
          void takeBack(last);
        };
  }

  // The row after the pane's in the table, which the group's pane moves to
  // once the group is done.
  function nextRow(): (() => void) | null {
    if (id === undefined) return null;
    const at = problems.findIndex((p) => p.ids.includes(Number(id)));
    const next = at < 0 ? problems[0] : problems[at + 1];
    if (next === undefined || next.ids.includes(Number(id))) return null;
    return () => {
      open(next.lead.id);
    };
  }

  const suggestedIgnores = totals?.suggested_ignores ?? 0;
  const pageTicked =
    problems.length > 0 && problems.every((p) => picked.has(p.lead.id));
  const ignoring =
    asking?.what === "ignore"
      ? asking.rows.filter((row) => fits(row, { kind: "ignore" }))
      : [];
  const skipping =
    asking?.what === "ignore" ? asking.rows.length - ignoring.length : 0;
  const paneProblem =
    id === undefined
      ? undefined
      : problems.find((p) => p.ids.includes(Number(id)));
  // The row the pane was opened by, from the table or one of its stories, so
  // that the pane draws its head before its issue is read.
  const paneSeed =
    id === undefined
      ? null
      : (problems.find((p) => p.lead.id === Number(id))?.lead ??
        (data?.stories ?? [])
          .flatMap((one) => one.members)
          .find((member) => member.issue?.id === Number(id))?.issue ??
        null);
  // Named by the row it was opened by until its own read names it.
  const seedName =
    paneSeed === null
      ? null
      : asGroup
        ? (paneSeed.topic ?? issueName(paneSeed))
        : issueName(paneSeed);
  useTitle(
    props.id === undefined ? "Issues" : (paneName ?? seedName ?? "Issues"),
  );
  // The row of the pane's issue, and once it closes the row it was of.
  const shownRow = useRef<number | null>(null);
  if (id !== undefined) shownRow.current = paneProblem?.lead.id ?? Number(id);
  const told = useBeside(id !== undefined, "The chosen issue", () =>
    shownRow.current === null
      ? null
      : (rowLinks()
          .find((el) => Number(el.dataset.row) === shownRow.current)
          ?.closest("tr") ?? null),
  );

  const question =
    asking === null ? null : asking.what === "clear" ? (
      <Ask
        title={`Resolve all ${count(asking.problems)} that have gone quiet?`}
        confirm={`Resolve all ${count(asking.problems)}`}
        onConfirm={() => {
          const rows = asking.rows;
          setAsking(null);
          act(rows, { kind: "resolve" });
        }}
        onCancel={() => {
          setAsking(null);
        }}
      >
        {`${asking.rows.length === asking.problems ? "" : `That is ${plural(asking.rows.length, "issue")}. `}Each is resolved, and comes back if it is seen again.${asking.capped ? ` Only the first ${count(MAX_BULK)} are taken.` : ""}`}
      </Ask>
    ) : asking.what === "rules" ? (
      <Ask
        title={`Add ${plural(asking.rows.length, "ignore rule")}?`}
        confirm="Add the rules"
        onConfirm={() => {
          const rows = asking.rows;
          setAsking(null);
          act(rows, { kind: "ignore" });
        }}
        onCancel={() => {
          setAsking(null);
        }}
      >
        {`Panoptes stops raising each of these patterns on its service and resolves its issue.${asking.capped ? ` Only the first ${count(MAX_BULK)} set aside were looked through.` : ""} `}
        <RulesWhere many />
      </Ask>
    ) : (
      <Ask
        title={
          ignoring.length === 1
            ? "Ignore this pattern?"
            : `Ignore ${plural(ignoring.length, "pattern")}?`
        }
        confirm={
          ignoring.length === 1 ? "Ignore the pattern" : "Ignore the patterns"
        }
        reason
        onConfirm={(why) => {
          const rows = asking.rows;
          setAsking(null);
          act(rows, {
            kind: "ignore",
            ...(why === undefined ? {} : { reason: why }),
          });
        }}
        onCancel={() => {
          setAsking(null);
        }}
      >
        {ignoring.length === 1
          ? `Panoptes stops raising this pattern on ${ignoring[0]?.stream?.name ?? ""} and resolves its issue.`
          : "Panoptes stops raising each pattern on its service and resolves its issue."}
        {skipping > 0 &&
          ` ${count(skipping)} selected ${skipping === 1 ? "is" : "are"} not a log pattern and will be skipped.`}{" "}
        <RulesWhere many={ignoring.length !== 1} />
      </Ask>
    );

  // What the list is narrowed to, in one sentence.
  const narrowWords = [
    "Showing issues",
    filters.source !== "" &&
      ` on ${sources?.find((s) => String(s.id) === filters.source)?.name ?? "one host"}`,
    filters.stream !== "" &&
      ` on ${(() => {
        for (const source of sources ?? []) {
          const found = source.streams.find(
            (stream) => String(stream.id) === filters.stream,
          );
          if (found !== undefined) {
            return `${found.name} on ${source.name}`;
          }
        }
        return "one service";
      })()}`,
    filters.severity !== "" &&
      ` with ${(SEVERITY_NAMES.find(([value]) => value === filters.severity)?.[1] ?? filters.severity).toLowerCase()} severity`,
    filters.topic !== "" && ` about “${filters.topic}”`,
    filters.maintenance !== "" &&
      ` ${(() => {
        const found = windows.find((w) => String(w.id) === filters.maintenance);
        return found === undefined
          ? "after one window of maintenance"
          : `after ${found.words}`;
      })()}`,
    ".",
  ]
    .filter((part) => typeof part === "string")
    .join("");

  // The filters, in the line or folded into one button, which counts those
  // that narrow the list.
  const filtersSet = [filters.source, filters.type, filters.severity].filter(
    (value) => value !== "",
  ).length;
  const choices = (
    <>
      <Choice
        label="Host"
        value={filters.source}
        options={[
          ["", "Host: all"],
          ...(sources ?? []).map((source): [string, string] => [
            String(source.id),
            source.name,
          ]),
        ]}
        onChange={(source) => {
          choose({ source, stream: "" });
        }}
      />
      <Choice
        label="Type"
        value={filters.type}
        options={[["", "Type: all"], ...types]}
        onChange={(type) => {
          choose({ type });
        }}
      />
      <Choice
        label="Severity"
        value={filters.severity}
        options={[["", "Severity: all"], ...SEVERITY_NAMES]}
        onChange={(severity) => {
          choose({ severity });
        }}
      />
      <Choice
        label="Sort by"
        value={filters.sort.key}
        options={SORTS}
        onChange={(chosen) => {
          const sortKey = chosen as SortKey;
          choose({ sort: { key: sortKey, dir: firstDir(sortKey) } });
        }}
      />
    </>
  );

  const list = (
    <div class="list">
      <p class="sr" aria-live="polite">
        {told}
      </p>
      <header class="iss-head">
        <h1>Issues</h1>
        <div class="iss-tools">
          <SearchField
            value={filters.q}
            field={search}
            onChange={(q) => {
              choose({ q });
            }}
          />
          {folded ? (
            <FilterFold set={filtersSet}>{choices}</FilterFold>
          ) : (
            choices
          )}
        </div>
      </header>
      {offer !== null && id === undefined && offerAsk(offer)}
      <Tabs
        label="What to do"
        tabs={tabs}
        current={address({ ...filters, tab, page: 1 })}
      />
      {picked.size > 0 || allMatching ? (
        <div class="iss-bar" role="group" aria-label="Selected issues">
          <b aria-live="polite">
            {allMatching
              ? tight
                ? `All ${count(total)} selected`
                : `All ${count(total)} that match are selected`
              : `${count(pickedProblems.length)} selected`}
          </b>
          {!allMatching && pageTicked && total > pickedProblems.length && (
            <Act
              small
              // Beside a pane the whole sentence would take the bar onto a
              // second line; a reader still hears it whole.
              label={
                tight ? `Select all ${count(total)} that match` : undefined
              }
              onClick={() => {
                setAllMatching(true);
              }}
            >
              {tight
                ? `All ${count(total)}`
                : `Select all ${count(total)} that match`}
            </Act>
          )}
          <span class="iss-grow" />
          {tab === "resolved" ? (
            <Act
              small
              primary
              busy={busy}
              onClick={() => {
                bulk({ kind: "reopen" });
              }}
            >
              Reopen<Key shown={keys}>E</Key>
            </Act>
          ) : (
            <>
              <Act
                small
                primary
                busy={busy}
                onClick={() => {
                  bulk({ kind: "resolve" });
                }}
              >
                Resolve<Key shown={keys}>E</Key>
              </Act>
              {tight && (
                <Act
                  small
                  expanded={moreShown}
                  onClick={() => {
                    setMoreShown((was) => !was);
                  }}
                >
                  More
                </Act>
              )}
              {(!tight || moreShown) && (
                <>
                  <Act
                    small
                    busy={busy}
                    onClick={() => {
                      bulk(MUTE_DAY);
                    }}
                  >
                    Mute for a day<Key shown={keys}>M</Key>
                  </Act>
                  <Act
                    small
                    busy={busy}
                    onClick={() => {
                      askIgnore(chosenProblems());
                    }}
                  >
                    Add an ignore rule<Key shown={keys}>I</Key>
                  </Act>
                </>
              )}
            </>
          )}
          <Act
            small
            quiet
            onClick={() => {
              setPicked(new Set());
              setAllMatching(false);
            }}
          >
            Clear
          </Act>
        </div>
      ) : (
        <div class="iss-bar">
          <p class="iss-w iss-cut" title={tabNote(tab, totals)}>
            {tabNote(tab, totals)}
          </p>
          <span class="iss-grow" />
          {tab === "quiet" && total > 0 && (
            <Act
              small
              busy={busy}
              onClick={() => {
                void askWhole("clear");
              }}
            >
              {`Resolve all ${count(data?.body.tabs.quiet ?? total)}`}
            </Act>
          )}
          {tab === "aside" && suggestedIgnores > 0 && (
            <Act
              small
              busy={busy}
              onClick={() => {
                void askWhole("rules");
              }}
            >
              {`Add ${count(suggestedIgnores)} suggested ignore ${suggestedIgnores === 1 ? "rule" : "rules"}`}
            </Act>
          )}
        </div>
      )}
      {question}
      {narrowed(filters) && (
        <p class="iss-narrow">
          <span class="iss-cut" title={narrowWords}>
            {narrowWords}
          </span>{" "}
          <Link href={everything}>Show every open issue</Link>
        </p>
      )}
      {shown.kind === "failed" && (
        <div class="iss-empty" role="alert">
          <b>The issues could not be read.</b>
          <p>{shown.message}</p>
          <Act
            onClick={() => {
              void load("first");
            }}
          >
            Try again
          </Act>
        </div>
      )}
      {shown.kind === "loading" && (
        <Held
          words="Reading the issues."
          count={8}
          shape="row"
          class="iss-held"
        />
      )}
      {data !== null && tab === "needs" && down + unread > 0 && (
        <p class="iss-narrow">
          {down > 0 && (
            <Link href="/hosts">
              {down === 1
                ? "1 host cannot be reached"
                : `${count(down)} hosts cannot be reached`}
            </Link>
          )}
          {down > 0 && unread > 0 && ". "}
          {unread > 0 && (
            <Link href="/hosts">
              {unread === 1
                ? "1 stream has not been read yet"
                : `${count(unread)} streams have not been read yet`}
            </Link>
          )}
          .
        </p>
      )}
      {data !== null && problems.length > 0 && (
        <ProblemTable
          problems={problems}
          tab={tab}
          now={now}
          sort={filters.sort}
          onSort={(sortKey) => {
            choose({ sort: nextSort(current().sort, sortKey) });
          }}
          stories={data.stories}
          needsFrom={data.needsFrom}
          picked={picked}
          onPick={pick}
          chosen={id === undefined ? null : Number(id)}
          hrefOf={rowHref}
          onOpen={open}
          onSuggested={takeSuggestion}
          onCopyGroup={(problem) => {
            void copyGroupDetails(problem).then((said) => {
              toast(said);
            });
          }}
          busy={busy}
          reading={fetching}
          phone={phone}
        />
      )}
      {data !== null && problems.length === 0 && (
        <div class="iss-empty">
          {tab === "needs" && !filtered ? (
            <>
              <b>Nothing needs you.</b>
              <p>
                New and worsening problems land here, and you are alerted about
                the serious ones.
              </p>
            </>
          ) : (
            <>
              <b>{filtered ? "No issues match." : "Nothing here."}</b>
              {filtered && (
                <p>
                  <Link
                    href={address({
                      ...filters,
                      q: "",
                      type: "",
                      source: "",
                      stream: "",
                      severity: "",
                      topic: "",
                      maintenance: "",
                      page: 1,
                    })}
                  >
                    Clear the filters
                  </Link>
                </p>
              )}
            </>
          )}
        </div>
      )}
      <footer class="iss-foot">
        {data !== null && total > 0 && (
          <div class="iss-paging">
            <span class="iss-w">
              {`Rows ${count(data.body.offset + 1)} to ${count(data.body.offset + problems.length)} of ${count(total)}.`}
            </span>
            {total > PAGE && (
              <>
                <Act
                  small
                  busy={filters.page <= 1}
                  onClick={() => {
                    choose({ page: filters.page - 1 });
                  }}
                >
                  Previous
                </Act>
                <Act
                  small
                  busy={data.body.offset + problems.length >= total}
                  onClick={() => {
                    choose({ page: filters.page + 1 });
                  }}
                >
                  Next
                </Act>
              </>
            )}
          </div>
        )}
        {(totals?.suggestions ?? 0) > 0 && filters.maintenance === "" && (
          <p class="iss-review-way">
            <b>
              {totals?.suggestions === 1
                ? "1 issue has a suggested action."
                : `${count(totals?.suggestions ?? 0)} issues have a suggested action.`}
            </b>{" "}
            <Link href={reviewHref(filters)}>Review them one at a time</Link>
          </p>
        )}
        {fine && (
          <Keys
            on={keysOn}
            resolved={tab === "resolved"}
            onToggle={toggleKeys}
          />
        )}
      </footer>
    </div>
  );

  return (
    <div
      class={id === undefined ? "page split issues alone" : "page split issues"}
      aria-busy={busy ? "true" : undefined}
    >
      <OpenIssue.Provider value={open}>
        {!covered && list}
        {id !== undefined && asGroup && (
          <GroupPane
            id={id}
            seed={paneSeed}
            now={now}
            keys={keys}
            busy={busy}
            refresh={refresh}
            reloader={paneReload}
            hrefOf={(issue) => address(filters, issue)}
            onOpenOne={(issue) => {
              setFromGroup(id);
              open(issue, "one");
            }}
            onClose={close}
            drawn={drawn}
            onAct={(issues, action) => {
              act(issues, action);
            }}
            onGroup={(group) => {
              paneGroup.current = group;
              setPaneName(group === null ? null : group.topic);
            }}
            onAlone={() => {
              open(Number(id), "one");
            }}
            onUndo={lastUndo()}
            onNext={nextRow()}
          />
        )}
        {id !== undefined && !asGroup && (
          <IssuePane
            id={id}
            seed={paneSeed}
            now={now}
            keys={keys}
            busy={busy}
            refresh={refresh}
            reloader={paneReload}
            aside={offer === null ? null : offerAsk(offer)}
            problem={
              paneProblem === undefined
                ? null
                : {
                    patterns: paneProblem.patterns,
                    members: paneProblem.members,
                  }
            }
            hrefOf={(issue) => address(filters, issue)}
            onGroup={(issue) => {
              open(issue, "group");
            }}
            groupHrefOf={(issue) => address(filters, issue, true)}
            onClose={close}
            drawn={drawn}
            onAct={(issues, action) => {
              act(issues, action);
            }}
            run={runPane}
            onOffer={drawOffer}
            onIssue={(issue) => {
              paneIssue.current = issue;
              setPaneName(issue === null ? null : issueName(issue));
            }}
          />
        )}
      </OpenIssue.Provider>
    </div>
  );
}
