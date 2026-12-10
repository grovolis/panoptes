import { useId } from "preact/hooks";

import { Act } from "./acts";
import type { Offer } from "./list-actions";

const STILL_ALERT =
  "Crashes, running out of memory, failing health checks and losing contact still alert at once.";

// The hub's question, asked where the owner is: this service's alerts have
// been quietened often enough that its log issues could go to the digest
// from now on. Yes is the owner's own acceptance, for good; "Just this once"
// is a no the hub remembers.
export function OfferAsk(props: {
  offer: Offer;
  busy: boolean;
  onYes: () => void;
  onOnce: () => void;
}) {
  const id = useId();
  const { offer } = props;
  return (
    <div class="iss-ask" role="group" aria-labelledby={id}>
      <h3 id={id}>{offer.title}?</h3>
      <p>
        {offer.why} {STILL_ALERT}
      </p>
      <div class="iss-acts">
        <Act primary busy={props.busy} onClick={props.onYes}>
          Yes, digest only
        </Act>
        <Act busy={props.busy} onClick={props.onOnce}>
          Just this once
        </Act>
      </div>
    </div>
  );
}
