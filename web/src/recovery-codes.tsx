import { Button, CopyButton } from "./ui";

function download(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  // Not at once: Safari can cancel a download whose URL is revoked as it starts.
  setTimeout(() => {
    URL.revokeObjectURL(url);
  }, 60_000);
}

export function RecoveryCodes({ codes }: { codes: string[] }) {
  return (
    <>
      <ol class="codes">
        {codes.map((code) => (
          <li key={code}>
            <code>{code}</code>
          </li>
        ))}
      </ol>
      <div class="codes-acts">
        <CopyButton text={codes.join("\n")} label="Copy codes" />
        <Button
          onClick={() => {
            download(
              "panoptes-recovery-codes.txt",
              `Panoptes recovery codes\n\n${codes.join("\n")}\n`,
            );
          }}
        >
          Download as text
        </Button>
      </div>
    </>
  );
}
