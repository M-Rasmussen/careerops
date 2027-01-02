// Builds the unpacked extension, the React form and the page code alone (for the Playwright comparison) into dist/.
import { build } from "esbuild";
import { cpSync, mkdirSync, writeFileSync } from "node:fs";

import { API_PORT, EXTENSION_ID, key } from "./tests/ids.mjs";

const site = (name) => `http://${name}.localhost/*`;

const manifest = {
  manifest_version: 3, name: "CareerOps application assistant (prototype)", version: "0.0.3", key, minimum_chrome_version: "120",
  description: "Fills fictional application forms. Never submits.",
  permissions: ["alarms", "notifications", "sidePanel", "storage"],
  host_permissions: ["http://127.0.0.1/*", ...["acorn", "birch", "cedar", "maplefinch"].map(site)],
  background: { service_worker: "worker.js", type: "module" },
  content_scripts: [{ matches: ["acorn", "birch", "cedar"].map(site), js: ["content.js"], all_frames: true, run_at: "document_idle" }],
  icons: { 128: "icon.png" }, action: { default_title: "CareerOps" }, side_panel: { default_path: "panel.html" },
  externally_connectable: { matches: ["http://127.0.0.1/*"] },
};

mkdirSync("dist/extension", { recursive: true });
const common = { bundle: true, target: "chrome120", define: { API: JSON.stringify(`http://127.0.0.1:${API_PORT}`), "process.env.NODE_ENV": '"production"' } };
await Promise.all([
  build({ ...common, entryPoints: ["src/extension/worker.ts", "src/extension/content.ts", "src/extension/panel.ts"], outdir: "dist/extension" }),
  build({ ...common, entryPoints: ["forms/birch.tsx"], outdir: "dist", jsx: "automatic" }),
  build({ ...common, entryPoints: ["src/page/standalone.ts"], outfile: "dist/page.js" }),
  build({ ...common, entryPoints: ["src/run.ts"], outfile: "dist/run.js", define: { ...common.define, EXTENSION: JSON.stringify(EXTENSION_ID) } }),
]);
writeFileSync("dist/extension/manifest.json", JSON.stringify(manifest, null, 2));
cpSync("src/extension/panel.html", "dist/extension/panel.html");
cpSync("src/extension/icon.png", "dist/extension/icon.png");
cpSync("src/view.css", "dist/extension/view.css");
