import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { ChevronRightIcon } from "../icons";
import { matches, useMedia } from "../media";
import { navigate, useQuery } from "../router";
import { Button, ErrorAlert, Held, RoundButton, useTitle } from "../ui";
import { useChosen } from "./chosen";
import { Columns, KeyList, LanesCanvas, useWindow } from "./lanes";
import {
  boundsOf,
  type Lanes,
  lanesFrom,
  lanesOf,
  type Mark,
  marksOf,
  pageAddress,
  shownLanes,
  windowPath,
  windowWords,
} from "./lanes-model";
import { lanesForRange, windowHolding } from "./link";
import {
  EventList,
  listedOf,
  ListPanel,
  type ListProps,
  useEvents,
} from "./list-panel";
import {
  addressOf,
  type Choice,
  choiceOf,
  eventRow,
  eventsPath,
} from "./model";
import { PhoneSheet, Sheet } from "./sheet";
import { HostChoice, HOSTS_READ, Kinds, Move, useHosts } from "./tools";

// The widths the stylesheet lays the page out by: under the first the lanes
// stand upright, and under the second the list lies over them.
const PHONE = "(max-width: 820px)";
const OVER = "(max-width: 1180px)";

// The page's reads as the address chooses them, for reading it ahead of the
// click that opens it.
export function timelineFirstReads(query: URLSearchParams): string[] {
  const choice = choiceOf(query);
  const now = Date.now();
  return [
    eventsPath(choice, now),
    windowPath(choice, shownLanes(lanesOf(query), matches(PHONE)), now),
    HOSTS_READ,
  ];
}

function toggled(open: ReadonlySet<number>, host: number): Set<number> {
  const next = new Set(open);
  if (!next.delete(host)) next.add(host);
  return next;
}

// What the focus goes to once what held it has gone from the page.
type Next = "sheet" | "list" | "show" | { row: number };

export function TimelinePage() {
  const query = useQuery();
  const choice = choiceOf(query);
  const asked = lanesOf(query);
  const phone = useMedia(PHONE);
  const over = useMedia(OVER);
  const lanes = shownLanes(asked, phone);
  const now = Date.now();
  const hosts = useHosts();
  const list = useEvents(choice);
  const lanesRead = useWindow(windowPath(choice, lanes, now));
  useTitle("Timeline");

  // Null while the window's width decides.
  const [listOpen, setListOpen] = useState<boolean | null>(null);
  const [folded, setFolded] = useState(false);
  const [key, setKey] = useState(false);
  const [open, setOpen] = useState<ReadonlySet<number>>(
    () => new Set(choice.host === null ? [] : [choice.host]),
  );
  const [phoneOpen, setPhoneOpen] = useState<number | null>(choice.host);
  const page = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const sheet = useRef<HTMLElement>(null);
  const next = useRef<Next | null>(null);
  // The lane whose mark was pressed, for the focus to go back to.
  const pressed = useRef<string | null>(null);

  // The view the page had before was kept on the device under this name.
  useEffect(() => {
    try {
      window.localStorage.removeItem("panoptes.timeline");
    } catch {
      // A browser that keeps nothing kept no view.
    }
  }, []);

  useEffect(() => {
    if (choice.host === null) return;
    const host = choice.host;
    setOpen((was) => new Set([...was, host]));
  }, [choice.host]);

  const { body } = lanesRead;
  const [from, to] =
    body === undefined ? boundsOf(lanes, now) : [body.from_ms, body.to_ms];
  const keptSince = body?.kept_since_ms ?? 0;
  const marks = body === undefined ? [] : marksOf(body.events, now);
  const events = list.read?.events ?? [];
  const rows = listedOf(events);

  const chosenNow = useChosen({
    choice,
    events,
    listNow: list.read?.now ?? 0,
    lanesNow: body?.now_ms ?? 0,
    listed: rows.length > 0,
    marks,
    listFresh: list.fresh,
    lanesFresh: lanesRead.fresh,
    drawn: lanesRead.drawn,
    page,
    // A silence is drawn on its service's lane alone, and on a phone a host's
    // services stand in place of the hosts.
    onPlace: ({ host, tone, stream }) => {
      if (tone === "silent") {
        setOpen((was) => new Set([...was, host]));
        setPhoneOpen(host);
      } else if (stream === null) setPhoneOpen(null);
      else setPhoneOpen((was) => (was === host ? was : null));
    },
  });
  const { event, key: eventKey, mark, row: chosenRow } = chosenNow;
  const row = event === null ? null : eventRow(event, 0);

  const listShown = !phone && (listOpen ?? !over);
  const withList = listShown && !over;

  const address = (nextChoice: Choice, nextLanes: Lanes) =>
    pageAddress(addressOf(nextChoice), nextLanes);
  const choose = (change: Partial<Choice>) => {
    navigate(address({ ...choice, ...change }, asked), { replace: true });
  };
  const moveTo = (moved: Lanes) => {
    // A phone moves the day it shows, and leaves the span a wide window has.
    navigate(
      address(choice, phone ? { span: asked.span, to: moved.to } : moved),
      { replace: true },
    );
  };

  // Chosen in the list: the lanes are moved to it where they do not hold it.
  const chooseRow = (index: number) => {
    const event = events[index];
    if (event === undefined) return;
    chosenNow.choose(event, "list");
    setFolded(false);
    if (phone || over) {
      setListOpen(null);
      next.current = "sheet";
    }
    const holding = windowHolding(event.at_ms, lanes, now);
    if (holding !== lanes) moveTo(holding);
  };
  const chooseMark = (mark: Mark, lane: string | null = null) => {
    pressed.current = lane;
    // One of those in the sheet goes with the sheet it was in.
    if (sheet.current?.contains(document.activeElement) === true)
      next.current = "sheet";
    chosenNow.choose(mark.event, "lanes");
    setFolded(false);
  };
  const closeKey = () => {
    setKey(false);
    next.current = "list";
  };
  // The focus goes back to what was chosen where it was chosen, and never to
  // another row, nor nowhere.
  const close = () => {
    const bars = [
      ...(canvas.current?.querySelectorAll<HTMLElement>(
        '.tl-mark[aria-pressed="true"]',
      ) ?? []),
    ];
    const bar =
      bars.find((one) => one.dataset.mark?.split("|")[0] === pressed.current) ??
      bars[0];
    if (phone) next.current = chosenRow === null ? "list" : { row: chosenRow };
    else if (sheet.current?.contains(document.activeElement) === true) {
      if (chosenNow.from === "lanes" && bar !== undefined) bar.focus();
      else if (!listShown) next.current = "show";
      else next.current = chosenRow === null ? "list" : { row: chosenRow };
    }
    setKey(false);
    chosenNow.drop();
  };
  const showList = (shown: boolean) => {
    next.current = shown ? "list" : "show";
    setListOpen(shown);
  };

  useLayoutEffect(() => {
    const to = next.current;
    if (to === null) return;
    next.current = null;
    const within = page.current;
    const found =
      to === "sheet"
        ? sheet.current
        : to === "show"
          ? within?.querySelector<HTMLElement>(".tl-show button")
          : to === "list"
            ? within?.querySelector<HTMLElement>('[aria-label="What happened"]')
            : within?.querySelector<HTMLElement>(
                `[data-row="${String(to.row)}"]`,
              );
    found?.focus();
  });

  // Set once, and calls whatever the page drew last.
  const escape = useRef<(() => void) | null>(null);
  escape.current =
    listShown && over
      ? () => {
          showList(false);
        }
      : event !== null
        ? close
        : phone && key
          ? closeKey
          : null;
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (escape.current === null) return;
      if (document.querySelector('[aria-modal="true"]') !== null) return;
      event.preventDefault();
      escape.current();
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const serviceName =
    choice.service === null
      ? null
      : ([...events, ...(body?.events ?? [])].find(
          (e) => e.stream?.id === choice.service,
        )?.stream?.name ?? "one service");
  const listProps: ListProps = {
    choice,
    list,
    rows,
    now,
    chosen: chosenRow,
    serviceName,
    serviceless: address({ ...choice, service: null }, asked),
    onRange: (range) => {
      navigate(address({ ...choice, range }, lanesForRange(range)), {
        replace: true,
      });
    },
    onChoose: chooseRow,
  };

  const failed = lanesRead.error !== null && (
    <div class="tl-failed">
      <ErrorAlert message={lanesRead.error} />
      <Button
        onClick={() => {
          void lanesRead.read();
        }}
      >
        Try again
      </Button>
    </div>
  );
  const said =
    body === undefined ? (
      failed || (
        <Held words="Reading what was going on." count={6} shape="row" />
      )
    ) : (
      <>
        {failed}
        {marks.length === 0 && (
          <p>Nothing happened on any host in this window.</p>
        )}
        {body.cut && (
          <p>
            {phone
              ? "Not everything is drawn in this window. The list has the rest."
              : "Not everything is drawn in this window. Zoom in, or read the list."}
          </p>
        )}
      </>
    );
  const drawing = {
    groups:
      body === undefined
        ? []
        : lanesFrom(
            body.hosts,
            marks,
            phone ? new Set(phoneOpen === null ? [] : [phoneOpen]) : open,
          ),
    from,
    to,
    now,
    chosen: mark,
    onChoose: chooseMark,
    canvas,
    children: <div class="tl-says">{said}</div>,
  };
  const move = (
    <Move
      lanes={lanes}
      from={from}
      keptSince={keptSince}
      now={now}
      around={event?.at_ms ?? null}
      zoom={!phone}
      onMove={moveTo}
    />
  );
  const chosen =
    event === null || row === null || eventKey === null
      ? null
      : {
          event,
          row,
          mark,
          marks,
          // What was going on around it is known only where the window that
          // was read holds it.
          from:
            body !== undefined &&
            event.at_ms >= from &&
            event.at_ms <= (lanes.to === null ? now : to)
              ? from
              : null,
          now,
          onChoose: chooseMark,
          onClose: close,
          sheet,
        };

  if (phone) {
    return (
      <div class="tl" ref={page}>
        <h1 class="sr">Every host on one clock</h1>
        <Kinds choice={choice} choose={choose} />
        <div class="tl-tools">
          <HostChoice choice={choice} hosts={hosts} choose={choose} />
          <p class="tl-window">{windowWords(from, to, now)}</p>
          {move}
        </div>
        <Columns {...drawing} opened={phoneOpen} onOpen={setPhoneOpen} />
        {chosen !== null ? (
          <PhoneSheet key={eventKey} {...chosen} />
        ) : key ? (
          <section
            class="tl-sheet glass"
            aria-label="Key"
            tabIndex={-1}
            ref={sheet}
          >
            <h2 class="label">Key</h2>
            <div class="tl-key">
              <KeyList marks={marks} />
            </div>
            <div class="tl-foot">
              <Button onClick={closeKey}>Back to the list</Button>
            </div>
          </section>
        ) : (
          <section
            class="tl-sheet glass"
            aria-label="What happened"
            tabIndex={-1}
          >
            <EventList {...listProps}>
              {marks.length > 0 && (
                <Button
                  onClick={() => {
                    setKey(true);
                    next.current = "sheet";
                  }}
                >
                  Key
                </Button>
              )}
            </EventList>
          </section>
        )}
      </div>
    );
  }

  return (
    <div class={withList ? "tl with-list" : "tl"} ref={page}>
      {listShown ? (
        <ListPanel
          {...listProps}
          onFold={() => {
            showList(false);
          }}
        />
      ) : (
        <>
          <h1 class="sr">Every host on one clock</h1>
          <div class="tl-show">
            <RoundButton
              glass
              label="Show the list"
              onClick={() => {
                showList(true);
              }}
            >
              <ChevronRightIcon />
            </RoundButton>
          </div>
        </>
      )}
      <div class="tl-tools">
        <Kinds choice={choice} choose={choose} />
        <HostChoice choice={choice} hosts={hosts} choose={choose} />
      </div>
      {move}
      <LanesCanvas
        {...drawing}
        withList={withList}
        open={open}
        onOpen={(host) => {
          setOpen(toggled(open, host));
        }}
      />
      {chosen !== null && (
        <Sheet
          {...chosen}
          folded={folded}
          onFold={() => {
            setFolded(!folded);
          }}
        />
      )}
      {marks.length > 0 && (
        <section class="tl-key glass" aria-label="Key">
          <h2 class="label">Key</h2>
          <KeyList marks={marks} />
        </section>
      )}
    </div>
  );
}
