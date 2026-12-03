/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Local mode proxies /api to FastAPI (host: 127.0.0.1:8001, Compose: http://api:8000).
// `vite preview` reuses server.proxy, so the Docker image serves the production build with the same proxy.
const target = process.env.API_PROXY_TARGET ?? "http://127.0.0.1:8001";

export default defineConfig({
  plugins: [react()],
  // changeOrigin: false keeps the browser's Host header, which the API checks (localhost only: DNS-rebinding protection).
  // cors: false: Vite's default approves any other localhost origin (e.g. another dev app on :3000), which could then
  // read CareerOps data through the proxy. The app is same-origin and never needs CORS.
  server: { port: 5173, cors: false, proxy: { "/api": { target, changeOrigin: false } } },
  preview: { port: 5173, cors: false },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    // UI tests drive whole pages with user-event; under CPU load (e.g. right after the backend suite) the 5 s default
    // timed out healthy tests. A slow test still fails, just not because the machine is busy.
    testTimeout: 20_000,
    // Lets the responsive-layout test read the real stylesheet (CSS is otherwise stubbed out in tests).
    css: { include: [/styles\.css/] },
  },
});
