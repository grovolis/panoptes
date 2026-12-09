import { render } from "preact";

import { App } from "./app";
import { registerWorker, wantsWorker } from "./pwa";
import { raiseToast } from "./toast";
import "./style.css";

const root = document.getElementById("app");
if (!root) {
  throw new Error("index.html has no #app element to mount into");
}
render(<App />, root);

// Built only for a production build, which is what the hub serves.
if (import.meta.env.PROD && wantsWorker(location.pathname, navigator)) {
  window.addEventListener("load", () => {
    registerWorker({
      nav: navigator,
      onUpdate: (apply) => {
        raiseToast("A new version of Panoptes is ready.", undefined, {
          action: { label: "Reload", run: apply },
        });
      },
      reload: () => {
        location.reload();
      },
    }).catch(() => {
      // Without a worker the app works as a page; nothing to tell the owner.
    });
  });
}
