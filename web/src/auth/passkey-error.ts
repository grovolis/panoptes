// Apart from the ceremony, so that every page's way of telling an error, in
// \`ui.tsx\`, knows this one without loading the ceremony with the frame.
export class PasskeyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PasskeyError";
  }
}
