import { useEffect, useId, useRef, useState } from "preact/hooks";

import { clock } from "../format";
import { messageOf } from "../ui";
import { Act } from "./acts";
import {
  askAbout,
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

function Turns(props: { thread: Thread; now: number }) {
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
          </div>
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
export function ConversationPart(props: {
  subjects: Subject[];
  now: number;
  // Counts up when the owner asks to talk, so that the box takes the focus.
  focus: number;
}) {
  const [chosen, setChosen] = useState(0);
  const subject = props.subjects[Math.min(chosen, props.subjects.length - 1)];
  const [loaded, setLoaded] = useState<Loaded>({ kind: "loading" });
  const [text, setText] = useState("");
  const [asking, setAsking] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const showing = useRef<Subject | undefined>(subject);
  showing.current = subject;
  const key = subject === undefined ? "" : JSON.stringify(subject);

  useEffect(() => {
    if (subject === undefined) return;
    setLoaded({ kind: "loading" });
    setRefusal(null);
    const controller = new AbortController();
    readConversation(subject, controller.signal).then(
      (read) => {
        setLoaded({ kind: "read", read });
      },
      (caught: unknown) => {
        if (caught instanceof DOMException && caught.name === "AbortError") {
          return;
        }
        setLoaded({ kind: "failed", message: messageOf(caught) });
      },
    );
    return () => {
      controller.abort();
    };
  }, [key]);

  useEffect(() => {
    if (props.focus > 0) box.current?.focus();
  }, [props.focus]);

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
        {thread !== null && <Turns thread={thread} now={props.now} />}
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
