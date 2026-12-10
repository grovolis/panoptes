import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { Strip } from "../charts";
import { count, plural } from "../format";
import { Pane } from "../pane";
import { Link } from "../router";
import { messageOf, State } from "../ui";
import { Act, IssueActs } from "./acts";
import { ConversationPart } from "./conversation-part";
import {
  doneWords,
  type Group,
  type Member,
  openOf,
  placeWords,
  readTopicGroup,
  resolvedWords,
  scopeOf,
  total,
} from "./group";
import type { IssueDetail } from "./issue";
import { severityWord } from "./issue";
import { type ListAction, MUTE_DAY } from "./list-actions";
import { dayCells, dayClock, hhmm, stateOf } from "./words";

// The lengths a member's own menu offers; the rest are on its own pane.
const MEMBER_MUTES: [string, number][] = [
  ["Mute for an hour", 60],
  ["Mute for a day", 1440],
  ["Mute for a week", 10080],
];
// More than this and the bar is one meter, not a segment for each issue.
const MAX_SEGMENTS = 12;

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; group: Group };

// The pane of a topic group: its header acts on what is left of the group and
// says how much, and each issue below has its own controls, the resolved ones
// staying in the list until the group's time is over.
export function GroupPane(props: {
  // Any issue of the group: the one its row was opened by.
  id: string;
  now: number;
  keys: boolean;
  busy: boolean;
  refresh: number;
  reloader: { current: (() => Promise<void>) | null };
  // Counts up each time the page's I asks for the ignore question.
  askIgnore?: number;
  hrefOf: (id: number) => string;
  onOpenOne: (id: number) => void;
  onClose: () => void;
  onAct: (issues: Member[], action: ListAction) => void;
  // The group once read, so that the page's keys act on what it shows.
  onGroup: (group: Group | null) => void;
  // It turned out to be one issue alone, which opens as itself.
  onAlone: () => void;
  // The page's last action can be taken back.
  onUndo?: (() => void) | null;
  onNext?: (() => void) | null;
}) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [lead, setLead] = useState<IssueDetail | null>(null);
  const live = useRef(true);
  const current = useRef(props.id);
  current.current = props.id;
  const onGroup = useRef(props.onGroup);
  onGroup.current = props.onGroup;
  const onAlone = useRef(props.onAlone);
  onAlone.current = props.onAlone;

  async function load(keep = false) {
    const id = props.id;
    if (!keep) setShown({ kind: "loading" });
    try {
      const group = await readTopicGroup(id);
      if (!live.current || current.current !== id) return;
      setShown({ kind: "shown", group });
      onGroup.current(group);
    } catch (caught) {
      if (!live.current || current.current !== id) return;
      if (caught instanceof ApiError && caught.status === 404) {
        onGroup.current(null);
        onAlone.current();
        return;
      }
      setShown({ kind: "failed", message: messageOf(caught) });
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
      onGroup.current(null);
    };
  }, [props.id]);

  props.reloader.current = () => load(true);
  useEffect(
    () => () => {
      props.reloader.current = null;
    },
    [],
  );

  const group = shown.kind === "shown" ? shown.group : null;
  // The assessment shown is the most urgent open issue's, or the first's.
  const leadId = group?.members[0]?.id ?? null;
  useEffect(() => {
    setLead(null);
    if (leadId === null) return;
    const controller = new AbortController();
    api<IssueDetail>(
      "GET",
      `/api/issues/${String(leadId)}`,
      undefined,
      controller.signal,
    ).then(
      (found) => {
        setLead(found);
      },
      // The group is whole without it.
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [leadId, props.refresh]);

  if (group === null) {
    return (
      <Pane label="The chosen group" title="Group" onClose={props.onClose}>
        {shown.kind === "loading" && (
          <p role="status" class="iss-w">
            Reading the group.
          </p>
        )}
        {shown.kind === "failed" && (
          <>
            <p role="alert" class="iss-error">
              {shown.message}
            </p>
            <div class="iss-acts">
              <Act
                onClick={() => {
                  void load();
                }}
              >
                Try again
              </Act>
            </div>
          </>
        )}
      </Pane>
    );
  }

  const open = openOf(group);
  const first = open[0];
  const scope = scopeOf(group);
  const done = group.open === 0;
  const [kind, word] =
    first === undefined ? (["resolved", "Resolved"] as const) : stateOf(first);

  return (
    <Pane
      label="The chosen group"
      title={group.topic}
      onClose={props.onClose}
      state={<State kind={kind}>{word}</State>}
      head={
        <>
          <p class="iss-w">
            {`A group of ${plural(total(group), "issue")} from ${placeWords(group)}, which the model named as one problem.`}
          </p>
          <Progress group={group} />
          {done ? (
            <div class="grp-done" role="status">
              <p>
                <b>{`All ${count(total(group))} resolved.`}</b> Each comes back
                on its own if it is seen again.
              </p>
              {(props.onUndo != null || props.onNext != null) && (
                <div class="iss-acts">
                  {props.onUndo != null && (
                    <Act small busy={props.busy} onClick={props.onUndo}>
                      Undo
                    </Act>
                  )}
                  {props.onNext != null && (
                    <Act small quiet onClick={props.onNext}>
                      Next group
                    </Act>
                  )}
                </div>
              )}
            </div>
          ) : (
            first !== undefined && (
              <IssueActs
                issue={first}
                busy={props.busy}
                keys={props.keys}
                scope={scope}
                askIgnore={props.askIgnore ?? 0}
                onAct={(action) => {
                  props.onAct(open, action);
                }}
              />
            )
          )}
        </>
      }
    >
      <section aria-labelledby="grp-members">
        <div class="iss-h">
          <h3 id="grp-members">In this group</h3>
          <span>{doneWords(group)}</span>
        </div>
        <ul class="grp-list">
          {group.members.map((member) => (
            <MemberRow
              key={member.id}
              member={member}
              now={props.now}
              busy={props.busy}
              href={props.hrefOf(member.id)}
              onOpen={() => {
                props.onOpenOne(member.id);
              }}
              onAct={(action) => {
                props.onAct([member], action);
              }}
            />
          ))}
        </ul>
        {total(group) > group.members.length && (
          <p class="iss-w">{`And ${count(total(group) - group.members.length)} more.`}</p>
        )}
      </section>
      {lead?.assessment != null && (
        <Assessment
          issue={lead}
          href={props.hrefOf(lead.id)}
          onOpen={() => {
            props.onOpenOne(lead.id);
          }}
        />
      )}
      <ConversationPart
        key={`${String(group.source.id)} ${group.topic}`}
        subjects={[
          {
            kind: "topic",
            source: group.source.id,
            topic: group.topic,
            members: group.members.length,
          },
        ]}
        now={props.now}
        focus={0}
        onChanged={() => {
          void load(true);
        }}
      />
    </Pane>
  );
}

function Progress(props: { group: Group }) {
  const { group } = props;
  const all = total(group);
  return (
    <div class="grp-prog">
      {all <= MAX_SEGMENTS ? (
        <span class="grp-segs" aria-hidden="true">
          {Array.from({ length: all }, (_, at) => (
            <i key={at} class={at < group.resolved ? "on" : undefined} />
          ))}
        </span>
      ) : (
        <span class="grp-meter" aria-hidden="true">
          <i style={{ width: `${String((100 * group.resolved) / all)}%` }} />
        </span>
      )}
      <span>
        <b>{`${count(group.resolved)} of ${count(all)}`}</b> resolved
      </span>
    </div>
  );
}

function MemberRow(props: {
  member: Member;
  now: number;
  busy: boolean;
  href: string;
  onOpen: () => void;
  onAct: (action: ListAction) => void;
}) {
  const { member, now } = props;
  const [menu, setMenu] = useState(false);
  const menuId = useId();
  const resolved = member.status === "resolved";
  const [kind, word] = stateOf(member);
  const service = member.stream?.name ?? member.source.name;
  const seen = `${plural(member.count, "time")}, since ${dayClock(member.first_seen_ms, now)}.`;
  return (
    <li class={resolved ? "grp-m done" : "grp-m"}>
      <Link
        class="grp-who"
        href={props.href}
        onClick={(event) => {
          if (
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          ) {
            return;
          }
          event.preventDefault();
          props.onOpen();
        }}
      >
        <span class="grp-pat">{member.title}</span>
        <span class="iss-w">
          {`${service}. `}
          {resolved && <b>{resolvedWords(member, hhmm)}</b>}
          {resolved ? ` ${seen}` : seen}
        </span>
      </Link>
      <span class="grp-ctl">
        {!resolved && <State kind={kind}>{word}</State>}
        {resolved ? (
          <Act
            small
            busy={props.busy}
            label={`Reopen ${member.title}`}
            onClick={() => {
              props.onAct({ kind: "reopen" });
            }}
          >
            Reopen
          </Act>
        ) : (
          <>
            <Act
              small
              busy={props.busy}
              label={`Resolve ${member.title}`}
              onClick={() => {
                props.onAct({ kind: "resolve" });
              }}
            >
              Resolve
            </Act>
            {!member.muted && (
              <Act
                small
                busy={props.busy}
                label={`More for ${member.title}`}
                expanded={menu}
                controls={menuId}
                onClick={() => {
                  setMenu((was) => !was);
                }}
              >
                <span class="iss-caret" aria-hidden="true" />
              </Act>
            )}
          </>
        )}
      </span>
      {menu && !resolved && (
        <div
          id={menuId}
          class="iss-menu grp-menu"
          role="group"
          aria-label="Mute for"
        >
          <div class="iss-acts">
            {MEMBER_MUTES.map(([label, minutes]) => (
              <Act
                key={label}
                small
                busy={props.busy}
                onClick={() => {
                  setMenu(false);
                  props.onAct(
                    minutes === 1440
                      ? MUTE_DAY
                      : {
                          kind: "mute",
                          minutes,
                          label: minutes === 60 ? "an hour" : "a week",
                        },
                  );
                }}
              >
                {label}
              </Act>
            ))}
          </div>
        </div>
      )}
      <Strip
        thin
        cells={dayCells(
          {
            last_day: member.last_day ?? [],
            present: member.present ?? null,
            baseline_per_hour: member.baseline_per_hour ?? null,
          },
          now,
          null,
        ).slice(12)}
        label={`${member.title}, last 12 hours`}
      />
    </li>
  );
}

function Assessment(props: {
  issue: IssueDetail;
  href: string;
  onOpen: () => void;
}) {
  const { issue } = props;
  const said = issue.assessment;
  if (said === null) return null;
  const parts: [string, string | null][] = [
    ["What happened", said.summary],
    ["Likely cause", said.cause],
    ["Next step", said.next_step],
  ];
  return (
    <section aria-labelledby="grp-assess">
      <div class="iss-h">
        <h3 id="grp-assess">Assessment of the most urgent</h3>
        {issue.severity !== null && <span>{severityWord(issue.severity)}</span>}
      </div>
      <p class="iss-w">
        {"Of "}
        <Link
          href={props.href}
          onClick={(event) => {
            if (event.button !== 0 || event.metaKey || event.ctrlKey) return;
            event.preventDefault();
            props.onOpen();
          }}
        >
          {issue.title}
        </Link>
        . Each issue keeps its own, on its own page.
      </p>
      <dl class="iss-assess">
        {parts
          .filter(
            (part): part is [string, string] =>
              part[1] !== null && part[1] !== "",
          )
          .map(([term, words]) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>{words}</dd>
            </div>
          ))}
      </dl>
    </section>
  );
}
