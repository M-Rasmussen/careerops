import { defineConfig } from "@playwright/test";
export default defineConfig({ testDir: "tests", testMatch: "*.spec.ts", workers: 1, timeout: 120_000, retries: 0, reporter: "list", fullyParallel: true, outputDir: "/tmp/results" });
