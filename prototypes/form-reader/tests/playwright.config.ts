import { defineConfig } from "@playwright/test";
export default defineConfig({ testDir: ".", testMatch: "*.spec.ts", workers: 5, fullyParallel: true, timeout: 60_000, expect: { timeout: 10_000 }, reporter: "list", outputDir: "/tmp/results" });
