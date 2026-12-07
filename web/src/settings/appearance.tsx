import { useId, useState } from "preact/hooks";

import { type Theme, chooseTheme, storedTheme } from "../theme";
import { Section } from "./parts";

const THEMES: { value: Theme; title: string; detail: string }[] = [
  {
    value: "auto",
    title: "Automatic",
    detail: "Light or dark as this device's system is set.",
  },
  { value: "light", title: "Light", detail: "Always light." },
  { value: "dark", title: "Dark", detail: "Always dark." },
];

export function AppearancePage() {
  const [theme, setTheme] = useState<Theme>(storedTheme);
  const name = useId();

  function choose(value: Theme) {
    chooseTheme(value);
    setTheme(value);
  }

  return (
    <Section title="Theme">
      <div class="set-stack">
        <fieldset class="set-choice">
          <legend class="set-sr">Theme</legend>
          {THEMES.map((choice) => (
            <label
              key={choice.value}
              class={choice.value === theme ? "picked" : undefined}
            >
              <input
                type="radio"
                name={name}
                checked={choice.value === theme}
                aria-labelledby={`${name}-${choice.value}`}
                aria-describedby={`${name}-${choice.value}-detail`}
                onChange={() => {
                  choose(choice.value);
                }}
              />
              <span>
                <b id={`${name}-${choice.value}`}>{choice.title}</b>
                <small id={`${name}-${choice.value}-detail`}>
                  {choice.detail}
                </small>
              </span>
            </label>
          ))}
        </fieldset>
        <p class="set-note">
          The theme is kept in this browser only, not by the hub, so each
          browser you sign in from keeps its own.
        </p>
      </div>
    </Section>
  );
}
