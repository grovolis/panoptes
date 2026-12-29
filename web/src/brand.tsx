import type { ComponentChildren } from "preact";

import { useHealth } from "./health";
import { useTitle } from "./ui";

// The brand kit's log-eye, without its disc, which is drawn apart so that it
// can change colour.
export const EYE =
  "M41 118H78.55C83.69 124.11 91.39 128 100 128C108.48 128 116.08 124.23 121.21 118.27C125.11 119.26 128 122.79 128 127C128 131.97 123.97 136 119 136H41C36.03 136 32 131.97 32 127C32 122.03 36.03 118 41 118ZM81 64H159C163.97 64 168 68.03 168 73C168 77.97 163.97 82 159 82H121.45C116.31 75.89 108.61 72 100 72C91.52 72 83.92 75.77 78.79 81.73C74.89 80.74 72 77.21 72 73C72 68.03 76.03 64 81 64ZM73 145H127C131.97 145 136 149.03 136 154C136 158.97 131.97 163 127 163H73C68.03 163 64 158.97 64 154C64 149.03 68.03 145 73 145ZM73 37H127C131.97 37 136 41.03 136 46C136 50.97 131.97 55 127 55H73C68.03 55 64 50.97 64 46C64 41.03 68.03 37 73 37ZM143 91H179C183.97 91 188 95.03 188 100C188 104.97 183.97 109 179 109H143C138.03 109 134 104.97 134 100C134 95.03 138.03 91 143 91ZM21 91H57C61.97 91 66 95.03 66 100C66 104.97 61.97 109 57 109H21C16.03 109 12 104.97 12 100C12 95.03 16.03 91 21 91ZM147 118H159C163.97 118 168 122.03 168 127C168 131.97 163.97 136 159 136H147C142.03 136 138 131.97 138 127C138 122.03 142.03 118 147 118ZM41 64H53C57.97 64 62 68.03 62 73C62 77.97 57.97 82 53 82H41C36.03 82 32 77.97 32 73C32 68.03 36.03 64 41 64Z";

// The mark as the bar has it, for the screens that stand without one. Its
// disc is ink, and amber only where something needs the owner.
export function BrandMark(props: { needs?: boolean }) {
  return (
    <svg
      class={props.needs === true ? "gate-mark needs" : "gate-mark"}
      viewBox="4 29 192 142"
      aria-hidden="true"
      focusable="false"
    >
      <path d={EYE} fill="currentColor" />
      <circle class="disc" cx="100" cy="100" r="17.5" />
    </svg>
  );
}

// The mark and the name. The name is the page's heading where the screen has
// no other, as when the hub cannot answer.
export function Lockup(props: { needs?: boolean; heading?: boolean }) {
  return (
    <div class="gate-brand">
      <BrandMark needs={props.needs === true} />
      {props.heading === true ? (
        <h1 class="gate-name">Panoptes</h1>
      ) : (
        <p class="gate-name">Panoptes</p>
      )}
    </div>
  );
}

// Information, not a warning: amber and red are kept for what needs the owner
// and what is out of reach, and a refused sign-in is neither.
export function GateNote(props: {
  message: string | null;
  role?: "alert" | "status";
}) {
  if (props.message === null) return null;
  return (
    <p class="gate-note" role={props.role ?? "alert"}>
      <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
        <circle cx="8" cy="8" r="6.2" />
        <path d="M8 4.8v3.6M8 10.8v.1" />
      </svg>
      <span>{props.message}</span>
    </p>
  );
}

// One centred column: the mark over the name and what the hub does, then what
// the screen is for, then the hub's version once the hub has said it. There
// is no bar of pages, since nothing is signed in to navigate.
export function GateColumn(props: {
  version?: string | undefined;
  firstStart?: boolean;
  // A form's few fields, a screen with more to read, or a page of settings.
  width?: "form" | "wide" | "page";
  needs?: boolean;
  heading?: boolean;
  children: ComponentChildren;
}) {
  return (
    <main class="gate gate-centre">
      <div
        class={
          props.width === undefined || props.width === "form"
            ? "gate-col"
            : `gate-col ${props.width}`
        }
      >
        <div class="gate-top">
          <Lockup
            needs={props.needs === true}
            heading={props.heading === true}
          />
          <p class="gate-tag">
            Watches your hosts and tells you only what needs you.
          </p>
        </div>
        {props.children}
        {props.version !== undefined && (
          <p class="gate-foot">
            Hub <b>{props.version}</b>
            {props.firstStart === true && ", first start"}
          </p>
        )}
      </div>
    </main>
  );
}

// Sign-in, the consent page and the first setup step: the column with one
// panel in it.
export function Gate(props: {
  title: string;
  firstStart?: boolean;
  wide?: boolean;
  children: ComponentChildren;
}) {
  const health = useHealth();
  useTitle(props.title);
  return (
    <GateColumn
      version={health.kind === "reported" ? health.health.version : undefined}
      firstStart={props.firstStart === true}
      width={props.wide === true ? "wide" : "form"}
    >
      <div class="gate-panel">{props.children}</div>
    </GateColumn>
  );
}
