// Holds the built site to what a search engine and a careful visitor are promised. Run after
// `astro build`, over site/dist.

import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const dist = new URL("../dist/", import.meta.url);
const read = (name) => readFileSync(new URL(name, dist), "utf8");
const home = read("index.html");
const ORIGIN = "https://panoptes.rovolis.net";

const all = (html, pattern) => [...html.matchAll(pattern)].map((match) => match[1]);
const attribute = (tag, name) => new RegExp(`\\s${name}="([^"]*)"`).exec(tag)?.[1];
const tags = (html, name) => all(html, new RegExp(`(<${name}\\b[^>]*>)`, "g"));
// The few characters Astro writes as entities in text, with the ampersand last so that none is read twice.
const unescaped = (html) => html.replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, "&").trim();

test("the page says what it is, once", () => {
  assert.equal(tags(home, "h1").length, 1);
  const title = /<title>([^<]*)<\/title>/.exec(home)?.[1] ?? "";
  assert.ok(title.length >= 30 && title.length <= 65, `title is ${title.length} characters`);
  const description = attribute(tags(home, "meta").find((tag) => tag.includes('name="description"')) ?? "", "content") ?? "";
  assert.ok(description.length >= 110 && description.length <= 165, `description is ${description.length} characters`);
  assert.match(home, /<html lang="en-GB">/);
});

test("the home page names its own address, and the picture for a shared link exists", () => {
  const canonical = tags(home, "link").find((tag) => tag.includes('rel="canonical"'));
  assert.equal(attribute(canonical, "href"), `${ORIGIN}/`);
  const image = attribute(tags(home, "meta").find((tag) => tag.includes('property="og:image"')), "content");
  assert.ok(image.startsWith(`${ORIGIN}/`));
  assert.ok(existsSync(new URL(`.${new URL(image).pathname}`, dist)));
});

test("a shared link has a title, words and a picture on every network, and the picture is one they show", () => {
  const meta = (key) => attribute(tags(home, "meta").find((tag) => tag.includes(`"${key}"`)) ?? "", "content");
  for (const key of ["og:title", "og:description", "og:image", "og:image:alt", "twitter:title", "twitter:description", "twitter:image"]) {
    assert.ok(meta(key), `${key} is missing`);
  }
  assert.equal(meta("twitter:image"), meta("og:image"));
  // WhatsApp falls back to a small thumbnail for a picture much over 300 KB.
  const png = readFileSync(new URL(`.${new URL(meta("og:image")).pathname}`, dist));
  assert.ok(png.length < 300_000, `the picture is ${png.length} bytes`);
  assert.equal(png.readUInt32BE(16), Number(meta("og:image:width")));
  assert.equal(png.readUInt32BE(20), Number(meta("og:image:height")));
});

test("nothing is loaded from anywhere else, and everything it loads was built", () => {
  const loaded = [
    ...tags(home, "img").map((tag) => attribute(tag, "src")),
    ...tags(home, "script").map((tag) => attribute(tag, "src")),
    ...tags(home, "link")
      .filter((tag) => !tag.includes('rel="canonical"'))
      .map((tag) => attribute(tag, "href")),
    ...tags(home, "source").flatMap((tag) => (attribute(tag, "srcset") ?? "").split(",").map((entry) => entry.trim().split(" ")[0])),
  ].filter(Boolean);
  assert.ok(loaded.length > 20);
  for (const address of loaded) {
    assert.ok(address.startsWith("/") && !address.startsWith("//"), `${address} is not this site's own`);
    assert.ok(existsSync(new URL(`.${address}`, dist)), `${address} was not built`);
  }
  assert.doesNotMatch(home, /url\(["']?https?:/);
});

test("the page holds no inline script or style, and its headers refuse them", () => {
  for (const name of ["index.html", "404.html"]) {
    const html = read(name);
    const inline = tags(html, "script").filter((tag) => !attribute(tag, "src") && !tag.includes('type="application/ld+json"'));
    assert.deepEqual(inline, [], `${name} runs a script written into the page`);
    assert.equal(tags(html, "style").length, 0, `${name} holds a style element`);
    assert.doesNotMatch(html, /\sstyle="/, `${name} holds a style attribute`);
  }
  const headers = read("_headers");
  const policy = /Content-Security-Policy: (.*)/.exec(headers)?.[1] ?? "";
  const directives = Object.fromEntries(policy.split(";").map((part) => part.trim().split(/ (.*)/).slice(0, 2)));
  assert.equal(directives["default-src"], "'self'");
  assert.equal(directives["script-src"], "'self'");
  assert.equal(directives["style-src"], "'self'");
  assert.equal(directives["frame-ancestors"], "'none'");
  assert.match(headers, /^\/_astro\/\*\n {2}Cache-Control: public, max-age=31536000, immutable$/m);
});

test("every picture has its words, and a decorative one says so with empty ones", () => {
  // An empty alt is written as the bare attribute.
  for (const tag of tags(home, "img")) assert.match(tag, /\salt(="[^"]*")?[\s>]/, tag);
});

test("every link to a part of the page finds it", () => {
  const ids = new Set(all(home, /\sid="([^"]+)"/g));
  const parts = all(home, /\shref="\/?#([^"]+)"/g);
  assert.ok(parts.length >= 6);
  for (const part of parts) assert.ok(ids.has(part), `#${part} leads nowhere`);
});

test("the structured data parses, and says what the page says", () => {
  const blocks = all(home, /<script type="application\/ld\+json">([\s\S]*?)<\/script>/g).map((block) => JSON.parse(block));
  const kinds = blocks.map((block) => block["@type"]);
  assert.deepEqual(kinds, ["WebSite", "SoftwareApplication", "FAQPage"]);
  const version = /^version = "([^"]+)"/m.exec(readFileSync(new URL("../../pyproject.toml", import.meta.url), "utf8"))[1];
  assert.equal(blocks[1].softwareVersion, version);
  const asked = all(home, /<summary>([\s\S]*?)<\/summary>/g).filter((summary) => summary !== "Menu").map(unescaped);
  assert.deepEqual(blocks[2].mainEntity.map((entry) => entry.name), asked);
});

test("the page names the person who makes it, with a photo built here, and so does its data", () => {
  const section = /<section id="maker"[\s\S]*?<\/section>/.exec(home)?.[0] ?? "";
  assert.ok(section, "the page has no section on who makes it");
  const name = "Georgios Rovolis";
  assert.ok(section.includes(name));
  const [photo] = tags(section, "img");
  assert.equal(attribute(photo, "alt"), name);
  assert.match(attribute(photo, "src"), /^\/_astro\//);
  const links = all(section, /\shref="([^"]+)"/g);
  assert.ok(links.some((href) => href === "https://rovolis.net/"), "the section does not link to their own site");
  assert.ok(links.some((href) => href === "https://github.com/grovolis"), "the section does not link to their GitHub profile");
  const blocks = all(home, /<script type="application\/ld\+json">([\s\S]*?)<\/script>/g).map((block) => JSON.parse(block));
  // The same @id as the Person on rovolis.net, so that a search engine reads the two as one person.
  assert.deepEqual(blocks[1].author, {
    "@type": "Person",
    "@id": "https://rovolis.net/#person",
    name,
    url: "https://rovolis.net/",
    sameAs: ["https://github.com/grovolis"],
  });
});

test("search engines are shown the home page and not the page for a wrong address", () => {
  assert.ok(read("robots.txt").includes(`Sitemap: ${ORIGIN}/sitemap-index.xml`));
  assert.ok(read("sitemap-index.xml").includes(`${ORIGIN}/sitemap-0.xml`));
  const listed = all(read("sitemap-0.xml"), /<loc>([^<]+)<\/loc>/g);
  assert.deepEqual(listed, [`${ORIGIN}/`]);
  assert.match(read("404.html"), /<meta name="robots" content="noindex">/);
});
