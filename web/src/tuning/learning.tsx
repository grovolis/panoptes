import { Link } from "../router";
import { Ledger } from "./ledger";
import { NoiseTable } from "./noise";
import { Scored } from "./scorecard";
import { SpotChecks } from "./spot-checks";

// How well Panoptes judged, how it learns, from the first look to what each
// night proposes, and how loud each host has been.
export function Learning() {
  return (
    <div class="tuning">
      <section aria-label="How well it judged">
        <h2>How well it judged</h2>
        <Scored />
      </section>
      <section aria-label="Kept from you">
        <h2>Kept from you</h2>
        <SpotChecks />
      </section>
      <section aria-label="What has been changed">
        <h2>What has been changed</h2>
        <Ledger />
      </section>
      <section class="tu-prose" aria-label="How Panoptes learns">
        <h2>How Panoptes learns</h2>
        <h3>The first look</h3>
        <p>
          When Panoptes first reads a host, what it finds was there before it
          was watching. It is assessed straight away and never alerts on its
          own; instead one message, the first look, tells you what was already
          wrong, the serious first, and what can wait. A problem from then that
          gets worse or comes back alerts as usual, and so does anything that
          begins after Panoptes started watching. Crashes, restart loops and
          hosts out of reach alert from the first read.
        </p>
        <h3>Every night</h3>
        <p>
          Each night Panoptes looks back at what it saw and at what you did with
          its verdicts, and finds changes worth making: ignore rules that no
          longer match, quieter or louder streams, quiet hours, routines, and
          facts that help the model judge. Those that make it louder it makes
          itself; those that make it quieter in a way that ends by itself it
          makes on trial for 14 days, and takes back at once if the service gets
          worse. Anything that could hide a problem for good, and anything a
          model wrote, waits for you. Both are on the{" "}
          <Link href="/tuning">Suggestions</Link> tab, where you can take any of
          it back or turn it off.
        </p>
      </section>
      <section aria-label="Noise">
        <h2>Noise</h2>
        <NoiseTable />
      </section>
    </div>
  );
}
