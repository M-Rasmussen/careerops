// The promise "read-only" checked in the source itself: nothing that could read an entry, change a page or reach a network.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

const dir = new URL("../extension/", import.meta.url), read = (name) => readFileSync(new URL(name, dir), "utf8");
assert.deepEqual(readdirSync(dir).sort(), ["icon.png", "manifest.json", "panel.css", "panel.html", "panel.js", "reader.js", "worker.js"]);
const manifest = JSON.parse(read("manifest.json"));
assert.deepEqual(manifest.permissions, ["sidePanel"]); // no storage, tabs, scripting, cookies or downloads
assert.ok(!manifest.host_permissions && !manifest.externally_connectable && !manifest.optional_permissions && !manifest.optional_host_permissions && !manifest.web_accessible_resources);
assert.equal(manifest.content_scripts.length, 1);
for (const match of manifest.content_scripts[0].matches) assert.match(match, /^https:\/\/(job-)?boards\.(eu\.)?greenhouse\.io\/\*$/); // not my.greenhouse.io

const NETWORK = /\b(fetch|XMLHttpRequest|WebSocket|WebTransport|EventSource|sendBeacon|importScripts|Image|Worker)\b|\bimport\b|127\.0\.0\.1|localhost|\bstorage\b|cookie|indexedDB|\beval\b|new Function/;
const TOUCH = /\.(click|submit|requestSubmit|reset|focus|blur|select|showPicker|dispatchEvent|setAttribute|toggleAttribute|removeAttribute|append|appendChild|prepend|before|after|insert\w*|replace(With|Children|Child)|scroll\w*|write\w*|assign|execCommand)\s*\(|innerHTML|outerHTML|addEventListener|\blocation\s*=|location\.href\s*=|createElement|postMessage/;
const ENTRIES = /\.(value|valueAsDate|valueAsNumber|defaultValue|checked|defaultChecked|files|selectedOptions|selectedIndex|selected|innerText|dataset)\b|FormData|aria-value(now|text)|aria-checked|aria-selected|getSelection|:checked|aria-label["']|aria-description|placeholder-shown/;
const code = (name) => read(name).split("\n").map((l) => l.replace(/(^|\s)\/\/ .*$/, "").replace(/^\s*\/?\*\*? .*$/, "")).join("\n");
const reader = code("reader.js");
for (const bad of [NETWORK, TOUCH, ENTRIES]) assert.doesNotMatch(reader, bad);
assert.deepEqual(reader.match(/getAttribute\("value"\)/g), ['getAttribute("value")']); // an option's own code, to leave out "Choose..."
assert.deepEqual(reader.match(/\w+\.remove\(\)/g), ["inner.remove()"]); // on a copy
assert.match(reader, /const copy = el\.cloneNode\(true\);\s+for \(const inner of copy\.querySelectorAll/);
for (const name of ["panel.js", "worker.js"]) assert.doesNotMatch(code(name), NETWORK);
assert.deepEqual([...new Set(code("panel.js").match(/chrome\.[\w.]+/g))].sort(), ["chrome.runtime.getManifest", "chrome.tabs.query", "chrome.tabs.sendMessage"]);
assert.doesNotMatch(read("panel.html"), /https?:/);
console.log("read-only checks passed");
