import { clock, plural } from "../format";
import { type KeptWindow, Redacted } from "./issue";

// The lines kept around each time an issue began, newest first, each to open.
export function KeptWindows(props: {
  windows: KeptWindow[];
  // The newest open by itself.
  open?: boolean;
}) {
  return (
    <>
      {props.windows.map((window, index) => (
        <details
          key={`${String(window.onset_ms)}-${String(index)}`}
          class="iss-kept"
          open={props.open === true && index === 0}
        >
          <summary>
            {`Began ${clock(window.onset_ms)} · ${plural(window.lines.length, "line")}`}
          </summary>
          <div class="iss-lines">
            <pre>
              {window.lines.map((line, at) => (
                <span
                  key={at}
                  {...(at === window.trigger ? { "data-began": "" } : {})}
                >
                  <time dateTime={new Date(line.at_ms).toISOString()}>
                    {clock(line.at_ms)}
                  </time>{" "}
                  <Redacted text={line.text} />
                  {"\n"}
                </span>
              ))}
            </pre>
          </div>
        </details>
      ))}
    </>
  );
}
