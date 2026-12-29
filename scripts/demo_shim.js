// The static demo's stand-in for the hub, loaded before the web app by `scripts/demo.py`.
// Every read is answered from the answers the made-up hub gave while it was crawled, every
// change is refused with a sentence the app shows, and the clock is moved to the scene's evening
// so that "13 minutes ago" means what it meant when the answers were recorded. Nothing leaves
// the browser: there is no hub behind the demo.
(function () {
  "use strict";
  var config = window.__PANOPTES_DEMO__;
  var REFUSED =
    "This is a demo with made-up data, so nothing can be changed. " +
    "Install Panoptes to try it on your own hosts.";

  // The scene's moment, then running on from it.
  var RealDate = Date;
  var offset = config.now - RealDate.now();
  function ShiftedDate() {
    var args = Array.prototype.slice.call(arguments);
    if (!(this instanceof ShiftedDate)) return new RealDate(RealDate.now() + offset).toString();
    if (args.length === 0) return new RealDate(RealDate.now() + offset);
    return new (Function.prototype.bind.apply(RealDate, [null].concat(args)))();
  }
  ShiftedDate.prototype = RealDate.prototype;
  ShiftedDate.now = function () {
    return RealDate.now() + offset;
  };
  ShiftedDate.parse = RealDate.parse;
  ShiftedDate.UTC = RealDate.UTC;
  window.Date = ShiftedDate;

  // No worker: it would keep one snapshot's files after the next was published.
  try {
    delete Navigator.prototype.serviceWorker;
  } catch (e) {
    /* the page works without it either way */
  }

  var answers = fetch(config.answers, { cache: "no-cache" }).then(function (r) {
    return r.json();
  });
  var realFetch = window.fetch.bind(window);

  // A read the crawl made with other times in it: the start of the day where the page is, say,
  // which differs from one time zone to the next. The recorded read of the same address and
  // words is taken, with the numbers nearest those asked for.
  function nearest(all, url) {
    var asked = url.searchParams;
    var best = null;
    var bestGap = Infinity;
    Object.keys(all).forEach(function (key) {
      var at = key.indexOf("?");
      if ((at < 0 ? key : key.slice(0, at)) !== url.pathname || at < 0) return;
      var kept = new URLSearchParams(key.slice(at + 1));
      var names = Array.from(kept.keys());
      if (names.length !== Array.from(asked.keys()).length) return;
      var gap = 0;
      for (var i = 0; i < names.length; i += 1) {
        var mine = asked.get(names[i]);
        var theirs = kept.get(names[i]);
        if (mine === null) return;
        if (mine === theirs) continue;
        if (!/^-?\d+$/.test(mine) || !/^-?\d+$/.test(theirs)) return;
        gap += Math.abs(Number(mine) - Number(theirs));
      }
      if (gap < bestGap) {
        bestGap = gap;
        best = all[key];
      }
    });
    return best;
  }

  function json(status, body) {
    return new Response(JSON.stringify(body), {
      status: status,
      headers: { "Content-Type": "application/json" },
    });
  }

  window.fetch = function (input, init) {
    var url = new URL(typeof input === "string" ? input : input.url, location.href);
    var method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
    var hubs = ["/api/", "/mcp", "/oauth/", "/.well-known/"];
    var forHub = hubs.some(function (p) {
      return url.pathname.indexOf(p) === 0;
    });
    if (url.origin !== location.origin || !forHub) return realFetch(input, init);
    if (method !== "GET" && method !== "HEAD") return Promise.resolve(json(403, { detail: REFUSED }));
    return answers.then(function (all) {
      var found = all[url.pathname + url.search] || nearest(all, url) || all[url.pathname];
      if (!found) return json(404, { detail: "This page of the demo was not recorded." });
      var empty = found.status === 204 || found.status === 304;
      return new Response(empty ? null : found.body, {
        status: found.status,
        headers: { "Content-Type": found.type },
      });
    });
  };

  // Says what this is, and where the real thing is.
  function badge() {
    var link = document.createElement("a");
    link.href = config.home;
    link.textContent = "Demo with made-up data · Get Panoptes";
    link.setAttribute("data-demo-badge", "");
    var style = document.createElement("style");
    style.textContent =
      "[data-demo-badge]{position:fixed;right:16px;bottom:16px;z-index:2147483000;" +
      "font:500 13px/1 'Poppins',system-ui,sans-serif;padding:9px 14px;border-radius:999px;white-space:nowrap;" +
      "background:#f5a524;color:#2b1a00;text-decoration:none;box-shadow:0 4px 16px rgba(0,0,0,.25)}" +
      "[data-demo-badge]:hover{filter:brightness(1.05)}" +
      // Clear of what floats at the foot of Timeline and, on a phone, of the bar of pages.
      ":root .tl > .tl-key{bottom:58px}" +
      "@media (max-width:820px){[data-demo-badge]{right:auto;left:50%;transform:translateX(-50%);" +
      "bottom:calc(84px + env(safe-area-inset-bottom,0px))}" +
      ":root .tl > .tl-sheet{bottom:calc(124px + env(safe-area-inset-bottom,0px))}}";
    document.head.appendChild(style);
    document.body.appendChild(link);
  }
  if (document.body) badge();
  else document.addEventListener("DOMContentLoaded", badge);
})();
