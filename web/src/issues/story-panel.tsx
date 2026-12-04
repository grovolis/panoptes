import { useState } from "preact/hooks";

import { issueName, issueType } from "../dashboard/timeline-model";
import { type Axis, IssueTrack } from "./by-time";
import { type Act, IssuePanel } from "./detail";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import { ruleWords, type Rule, type Story } from "./stories";
import { asTimeline, tailOf } from "./words";

// How long a member has gone on, or when it was last seen, as its own row's
// tail would say under "Needs you".
function since(member: IssueRow, now: number): string {
  const tail = tailOf(member, now);
  return tail.need ? tail.under : tail.lead;
}

// A story opened in place: why its issues belong together, each of them on
// the shared axis, the chosen one in full, and what can be done to them all.
export function StoryPanel(props: {
  story: Story;
  members: IssueRow[];
  axis: Axis;
  keys: boolean;
  asking: boolean;
  onAsk: (open: boolean) => void;
  onAct: Act;
  refresh: number;
}) {
  const { story, members, axis } = props;
  const [chosen, setChosen] = useState<number | null>(null);
  const shown = members.find((m) => m.id === chosen) ?? members[0];
  if (shown === undefined) return null;
  const names = Object.fromEntries(members.map((m) => [m.id, issueName(m)]));
  const rule =
    "together" in story.rule
      ? ruleWords(story.rule as Rule, names, axis.now)
      : "";
  const why = [rule, story.cause ?? ""].filter((part) => part !== "");
  return (
    <>
      <p class="il-why">{why.join(" ")}</p>
      <div class="il-members">
        {members.map((member) => (
          <button
            key={member.id}
            type="button"
            class="il-member il-grid3"
            aria-pressed={member.id === shown.id}
            onClick={() => {
              setChosen(member.id);
            }}
          >
            <span class="il-words">
              <span class={`il-type t-${issueType(asTimeline(member))}`}>
                {kindText(member)}
              </span>
              {issueName(member)}
              {member.stream !== null && (
                <span class="il-on">{` on ${member.stream.name}`}</span>
              )}
            </span>
            <span class="il-track">
              <IssueTrack
                issue={member}
                axis={axis}
                lane={{ top: 15, height: 10 }}
              />
            </span>
            <span class="il-tail">{since(member, axis.now)}</span>
          </button>
        ))}
      </div>
      <IssuePanel
        issue={shown}
        now={axis.now}
        keys={props.keys}
        asking={props.asking}
        onAsk={props.onAsk}
        onAct={props.onAct}
        refresh={props.refresh}
        all={members}
      />
    </>
  );
}
