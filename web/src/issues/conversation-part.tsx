import { useEffect, useId, useRef, useState } from "preact/hooks";

import { clock, plural } from "../format";
import { kept } from "../kept";
import { messageOf } from "../ui";
import { Act } from "./acts";
import type { IssueRow } from "./issue";
import type { ListAction } from "./list-actions";
import {
  actionWords,
  askAbout,
  contextLines,
  conversationPath,
  sendLogs,
  decideOffer,
  type Offer,
  offerAction,
  takeOffer,
  type Conversation as Read,
  keptWords,
  leftWords,
  NO_TOOLS,
  paragraphs,
  readConversation,
  sameSubject,
  sentWords,
  startAgain,
  type Subject,
  subjectWords,
  type Thread,
} from "./conversation";

type Loaded =
  | { kind: "loading" }
  | { kind: "read"; read: Read }
  | { kind: "failed"; message: string };

const FACT_NOTE =
  "The model's words. Change them as you like: the fact goes with every assessment";

// How the page draws an action offered, as it draws its own: at once, over
// `ids`, with `work` making the requests after any of its own still out.
export type DrawOffer = (
  ids: number[],
  action: ListAction,
  work: () => Promise<IssueRow[]>,
) => Promise<unknown>;

type Taken = {
  // Said at once, as the owner's choice is drawn.
  onTaken: (sentence: string) => void;
  // Once the hub has it.
  onDone: () => void;
  // Once the hub refuses it, and the offer is open again.
  onRefused: () => void;
  onOffer?: DrawOffer;
};

function OfferCard(props: {
  turn: number;
  offer: Offer;
  // Absent for a closed thread, whose offers are only told.
  taken?: Taken;
}) {
  const { offer } = props;
  const [text, setText] = useState(offer.kind === "fact" ? offer.text : "");
  // The owner's choice, drawn before the hub has it; the offer as read again
  // then stands for it.
  const [chose, setChose] = useState<"accepted" | "declined" | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const label =
    offer.kind === "fact"
      ? "Add this fact"
      : actionWords(offer.action, offer.issue_ids.length);
  const state = offer.state === "open" && chose !== null ? chose : offer.state;
  if (state !== "open" || props.taken === undefined) {
    const said =
      state === "accepted"
        ? "You took it."
        : state === "declined"
          ? "You left it."
          : (offer.stale ?? "It can no longer be taken.");
    return <p class="chat-sent">{`Offered: ${label}. ${said}`}</p>;
  }
  const taken = props.taken;

  function settle(sent: Promise<unknown>) {
    sent.then(
      () => {
        taken.onDone();
      },
      (caught: unknown) => {
        setChose(null);
        setRefusal(messageOf(caught));
        taken.onRefused();
      },
    );
  }

  function take() {
    const fact = text.trim();
    setChose("accepted");
    setRefusal(null);
    taken.onTaken(offer.kind === "fact" ? "Fact added." : "Done.");
    const work = () => takeOffer(props.turn, offer, fact);
    const action = offer.kind === "action" ? offerAction(offer.action) : null;
    settle(
      offer.kind === "action" && action !== null && taken.onOffer !== undefined
        ? taken.onOffer(offer.issue_ids, action, work)
        : work(),
    );
  }

  function leave() {
    setChose("declined");
    setRefusal(null);
    taken.onTaken("Left.");
    settle(decideOffer(props.turn, "declined"));
  }

  return (
    <div class="chat-offer" role="group" aria-label="Offered">
      <h4>
        <span class="iss-chip">Offered</span>
        {offer.kind === "fact" ? "Add this fact?" : `${label}?`}
      </h4>
      {offer.kind === "fact" && (
        <>
          <textarea
            class="input"
            aria-label="The fact"
            value={text}
            maxLength={300}
            onInput={(event) => {
              setText(event.currentTarget.value);
            }}
            onKeyDown={(event) => {
              event.stopPropagation();
            }}
          />
          <p>
            {`${FACT_NOTE} of ${offer.stream_id === null ? "this host" : "this service"} from now on, and you can edit or remove it under Tuning, Facts.`}
          </p>
        </>
      )}
      {offer.why !== "" && <p>{offer.why}</p>}
      {refusal !== null && (
        <p role="alert" class="iss-error">
          {refusal}
        </p>
      )}
      <div class="iss-acts">
        <Act
          small
          primary
          busy={offer.kind === "fact" && text.trim() === ""}
          onClick={take}
        >
          {offer.kind === "fact" ? "Add fact" : label}
        </Act>
        <Act small onClick={leave}>
          Not now
        </Act>
      </div>
    </div>
  );
}

function Turns(props: { thread: Thread; now: number; taken?: Taken }) {
  return (
    <>
      {props.thread.turns.map((turn) =>
        turn.role === "model" ? (
          <div key={turn.id} class="chat-turn model">
            <span class="chat-who">{props.thread.model}</span>
            <div class="chat-said">
              {paragraphs(turn.text).map((part, index) => (
                <p key={index}>{part}</p>
              ))}
            </div>
            {turn.offer != null && (
              <OfferCard
                turn={turn.id}
                offer={turn.offer}
                {...(props.taken === undefined ? {} : { taken: props.taken })}
              />
            )}
          </div>
        ) : turn.role === "context" ? (
          <details key={turn.id} class="chat-context">
            <summary>
              {`Panoptes sent ${plural(contextLines(turn.text), "line")} of the logs around this, ${clock(turn.at_ms, props.now)}`}
            </summary>
            <pre class="chat-data" tabIndex={0}>
              {turn.text}
            </pre>
          </details>
        ) : (
          <div key={turn.id} class="chat-turn owner">
            <span class="chat-who">{`You, ${clock(turn.at_ms, props.now)}`}</span>
            <div class="chat-said">{turn.text}</div>
          </div>
        ),
      )}
    </>
  );
}

function Sent(props: { thread: Thread }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  let shown = props.thread.sent;
  try {
    shown = JSON.stringify(JSON.parse(props.thread.sent), null, 2);
  } catch {
    // Shown as it was kept.
  }
  return (
    <>
      <p class="chat-sent">
        {sentWords(props.thread.sent)}{" "}
        <button
          type="button"
          class="chat-link"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => {
            setOpen(!open);
          }}
        >
          {open ? "Hide what was sent" : "See exactly what was sent"}
        </button>
      </p>
      {open && (
        <pre id={id} class="chat-data" tabIndex={0}>
          {shown}
        </pre>
      )}
    </>
  );
}

// The conversation about an issue, the issues that began with it, or those
// of its host that share its topic, each a thread of its own.
// A subject's thread as last read, drawn while it is read afresh.
function keptOf(subject: Subject | undefined): Loaded {
  if (subject === undefined) return { kind: "loading" };
  const read = kept<Read>(conversationPath(subject));
  return read === undefined ? { kind: "loading" } : { kind: "read", read };
}

export function ConversationPart(props: {
  subjects: Subject[];
  now: number;
  // Counts up when the owner asks to talk, so that the box takes the focus,
  // on the thread of `about` when it names one of the subjects.
  focus: number;
  about?: Subject["kind"];
  // After an offer was taken, so that what it changed is read again.
  onChanged?: () => void;
  // Where the page draws an action offered as its own, at once.
  onOffer?: DrawOffer;
  // Counts up when a question was asked elsewhere on the page.
  again?: number;
}) {
  const [chosen, setChosen] = useState(0);
  const subject = props.subjects[Math.min(chosen, props.subjects.length - 1)];
  const [loaded, setLoaded] = useState<Loaded>(() => keptOf(subject));
  const [text, setText] = useState("");
  const [asking, setAsking] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  // What the last offer taken did, said once.
  const [note, setNote] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  // Whether the box is to take the focus once the chosen thread is read.
  const pending = useRef(false);
  const showing = useRef<Subject | undefined>(subject);
  showing.current = subject;
  const key = subject === undefined ? "" : JSON.stringify(subject);

  useEffect(() => {
    if (subject === undefined) return;
    setLoaded(keptOf(subject));
    setRefusal(null);
    setNote(null);
    let wanted = true;
    readConversation(subject).then(
      (read) => {
        if (wanted) setLoaded({ kind: "read", read });
      },
      (caught: unknown) => {
        // A thread read before stays drawn.
        if (wanted) {
          setLoaded((was) =>
            was.kind === "read"
              ? was
              : { kind: "failed", message: messageOf(caught) },
          );
        }
      },
    );
    return () => {
      wanted = false;
    };
  }, [key]);

  useEffect(() => {
    if ((props.again ?? 0) === 0 || subject === undefined) return;
    let wanted = true;
    readConversation(subject, true).then(
      (read) => {
        if (wanted) setLoaded({ kind: "read", read });
      },
      // What was read before stays drawn.
      () => undefined,
    );
    return () => {
      wanted = false;
    };
  }, [props.again]);

  useEffect(() => {
    if (props.focus === 0) return;
    const wanted = props.subjects.findIndex((one) => one.kind === props.about);
    if (wanted >= 0 && wanted !== chosen) {
      // The box is drawn again for the other thread, and takes the focus then.
      setChosen(wanted);
      pending.current = true;
      return;
    }
    box.current?.focus();
  }, [props.focus]);
  useEffect(() => {
    if (pending.current && loaded.kind === "read") {
      pending.current = false;
      box.current?.focus();
    }
  }, [loaded]);

  if (subject === undefined) return null;
  const read = loaded.kind === "read" ? loaded.read : null;
  const thread = read?.thread ?? null;
  const questions = read?.limits.questions ?? 12;
  const spent = thread !== null && thread.questions_left === 0;
  const model = thread?.model ?? "the model";

  function here(asked: Subject): boolean {
    return showing.current !== undefined && sameSubject(showing.current, asked);
  }

  async function send() {
    const question = text.trim();
    if (question === "" || asking || subject === undefined) return;
    const asked = subject;
    setAsking(true);
    setRefusal(null);
    try {
      const answered = await askAbout(asked, question);
      if (!here(asked)) return;
      setLoaded({ kind: "read", read: answered });
      setText("");
    } catch (caught) {
      // The question stays in the box, so that it can be sent again.
      if (here(asked)) setRefusal(messageOf(caught));
    } finally {
      setAsking(false);
    }
  }

  async function logs() {
    if (asking || subject === undefined) return;
    const asked = subject;
    setAsking(true);
    setRefusal(null);
    try {
      const read = await sendLogs(asked);
      if (here(asked)) setLoaded({ kind: "read", read });
    } catch (caught) {
      if (here(asked)) setRefusal(messageOf(caught));
    } finally {
      setAsking(false);
    }
  }

  async function again() {
    if (subject === undefined) return;
    const asked = subject;
    setRefusal(null);
    try {
      const read = await startAgain(asked);
      if (here(asked)) setLoaded({ kind: "read", read });
    } catch (caught) {
      if (here(asked)) setRefusal(messageOf(caught));
    }
  }

  return (
    <section aria-labelledby="chat-h" class="chat-part">
      <div class="iss-h">
        <h3 id="chat-h">Conversation</h3>
        <span>{keptWords(subject)}</span>
      </div>
      <div class="chat">
        {props.subjects.length > 1 && (
          <div class="chat-scope" role="group" aria-label="Ask about">
            {props.subjects.map((one, index) => (
              <button
                key={JSON.stringify(one)}
                type="button"
                aria-pressed={sameSubject(one, subject)}
                disabled={asking}
                onClick={() => {
                  setChosen(index);
                }}
              >
                {subjectWords(one)}
              </button>
            ))}
          </div>
        )}
        {loaded.kind === "loading" && (
          <p role="status" class="iss-w">
            Reading the conversation.
          </p>
        )}
        {loaded.kind === "failed" && (
          <p role="alert" class="iss-error">
            {loaded.message}
          </p>
        )}
        {thread === null && loaded.kind === "read" && (
          <p class="chat-sent">
            {subject.kind === "issue"
              ? "Ask the model about this issue. Your first question sends it what triage sends, with more of its lines, its assessment and its history."
              : "Ask the model about these issues together. Your first question sends it each of them, with a few of its lines, its assessment and its history."}
          </p>
        )}
        {thread !== null && <Sent thread={thread} />}
        {thread !== null && (
          <Turns
            thread={thread}
            now={props.now}
            taken={{
              onTaken: (sentence) => {
                setNote(sentence);
              },
              onDone: () => {
                props.onChanged?.();
                const asked = subject;
                readConversation(asked, true).then(
                  (found) => {
                    if (here(asked)) setLoaded({ kind: "read", read: found });
                  },
                  () => undefined,
                );
              },
              onRefused: () => {
                setNote(null);
              },
              ...(props.onOffer === undefined
                ? {}
                : { onOffer: props.onOffer }),
            }}
          />
        )}
        {note !== null && (
          <p role="status" class="chat-sent">
            {note}
          </p>
        )}
        {asking && (
          <p role="status" class="chat-waiting">{`Asking ${model}…`}</p>
        )}
        {read !== null && (
          <div class="chat-compose">
            {refusal !== null && (
              <p role="alert" class="iss-error">
                {refusal}
              </p>
            )}
            {thread !== null &&
              !spent &&
              !thread.turns.some((turn) => turn.role === "context") && (
                <div class="iss-acts">
                  <Act
                    small
                    quiet
                    busy={asking}
                    onClick={() => {
                      void logs();
                    }}
                  >
                    Send it the 10 minutes of logs around this
                  </Act>
                </div>
              )}
            {spent ? (
              <p class="iss-w">
                This conversation has had its questions. Start again to ask
                more.
              </p>
            ) : (
              <div class="chat-row">
                <textarea
                  ref={box}
                  class="input"
                  rows={1}
                  maxLength={read.limits.question_chars}
                  placeholder={
                    thread === null ? "Ask about this…" : "Ask a follow-up…"
                  }
                  aria-label="Your question"
                  value={text}
                  disabled={asking}
                  onInput={(event) => {
                    setText(event.currentTarget.value);
                  }}
                  onKeyDown={(event) => {
                    // Kept from the page's own keys, which act on the issue.
                    event.stopPropagation();
                    if (event.key === "Enter" && !event.shiftKey) {
                      event.preventDefault();
                      void send();
                    }
                  }}
                />
                <Act
                  primary
                  busy={asking || text.trim() === ""}
                  onClick={() => {
                    void send();
                  }}
                >
                  Send
                </Act>
              </div>
            )}
            <p class="chat-foot">
              {`${leftWords(thread, questions)} ${NO_TOOLS}`}
              {thread !== null && (
                <>
                  {" "}
                  <button
                    type="button"
                    class="chat-link"
                    disabled={asking}
                    onClick={() => {
                      void again();
                    }}
                  >
                    Start again
                  </button>
                </>
              )}
            </p>
          </div>
        )}
        {read !== null && read.earlier.length > 0 && (
          <details class="chat-earlier">
            <summary>
              {read.earlier.length === 1
                ? "An earlier conversation"
                : `${String(read.earlier.length)} earlier conversations`}
            </summary>
            {read.earlier.map((closed) => (
              <div key={closed.id} class="chat">
                <p class="chat-sent">
                  {`Began ${clock(closed.created_ms, props.now)}, closed ${clock(closed.closed_ms ?? closed.updated_ms, props.now)}.`}
                </p>
                <Turns thread={closed} now={props.now} />
              </div>
            ))}
          </details>
        )}
      </div>
    </section>
  );
}
