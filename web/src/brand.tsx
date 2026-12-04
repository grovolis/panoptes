import type { ComponentChildren } from "preact";

import { useHealth } from "./health";
import { useTitle } from "./ui";

// The kit's log-eye with an idle ring where its disc is. The ring is the same
// place the sidebar's mark counts the read by; here nothing is being read, so
// it is a still track.
export const EYE =
  "M41 118H78.55C83.69 124.11 91.39 128 100 128C108.48 128 116.08 124.23 121.21 118.27C125.11 119.26 128 122.79 128 127C128 131.97 123.97 136 119 136H41C36.03 136 32 131.97 32 127C32 122.03 36.03 118 41 118ZM81 64H159C163.97 64 168 68.03 168 73C168 77.97 163.97 82 159 82H121.45C116.31 75.89 108.61 72 100 72C91.52 72 83.92 75.77 78.79 81.73C74.89 80.74 72 77.21 72 73C72 68.03 76.03 64 81 64ZM73 145H127C131.97 145 136 149.03 136 154C136 158.97 131.97 163 127 163H73C68.03 163 64 158.97 64 154C64 149.03 68.03 145 73 145ZM73 37H127C131.97 37 136 41.03 136 46C136 50.97 131.97 55 127 55H73C68.03 55 64 50.97 64 46C64 41.03 68.03 37 73 37ZM143 91H179C183.97 91 188 95.03 188 100C188 104.97 183.97 109 179 109H143C138.03 109 134 104.97 134 100C134 95.03 138.03 91 143 91ZM21 91H57C61.97 91 66 95.03 66 100C66 104.97 61.97 109 57 109H21C16.03 109 12 104.97 12 100C12 95.03 16.03 91 21 91ZM147 118H159C163.97 118 168 122.03 168 127C168 131.97 163.97 136 159 136H147C142.03 136 138 131.97 138 127C138 122.03 142.03 118 147 118ZM41 64H53C57.97 64 62 68.03 62 73C62 77.97 57.97 82 53 82H41C36.03 82 32 77.97 32 73C32 68.03 36.03 64 41 64Z";

const WIDTH = 192;
const HEIGHT = 142;

export function BrandMark(props: { size?: number }) {
  const height = props.size ?? 64;
  return (
    <svg
      class="auth-mark"
      viewBox={`4 29 ${String(WIDTH)} ${String(HEIGHT)}`}
      height={height}
      width={Math.round((height * WIDTH) / HEIGHT)}
      aria-hidden="true"
      focusable="false"
    >
      <path d={EYE} fill="currentColor" />
      <circle
        class="idle"
        cx="100"
        cy="100"
        r="13"
        fill="none"
        stroke-width="8"
      />
    </svg>
  );
}

export function AuthNotice(props: {
  message: string | null;
  role?: "alert" | "status";
}) {
  if (props.message === null) return null;
  return (
    <p class="auth-notice" role={props.role ?? "alert"}>
      <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
        <circle cx="8" cy="8" r="6.2" />
        <path d="M8 4.8v3.6M8 10.8v.1" />
      </svg>
      <span>{props.message}</span>
    </p>
  );
}

// Sign-in and the first setup step stand alone: no sidebar, since there is
// nothing to navigate to yet, and the hub's version in the foot only once the
// hub has said it.
export function AuthFrame(props: {
  title: string;
  firstStart?: boolean;
  children: ComponentChildren;
}) {
  const health = useHealth();
  useTitle(props.title);
  const version =
    health.kind === "reported" ? health.health.version : undefined;
  return (
    <main class="auth">
      <div class="auth-col">
        <div class="auth-brand">
          <BrandMark />
          <p class="wordmark">Panoptes</p>
          <p class="tagline">
            Watches your hosts and tells you only what needs you.
          </p>
        </div>
        <div class="auth-card surface">{props.children}</div>
        {version !== undefined && (
          <p class="auth-foot">
            Hub <b>{version}</b>
            {props.firstStart === true && " \u00b7 first start"}
          </p>
        )}
      </div>
    </main>
  );
}
