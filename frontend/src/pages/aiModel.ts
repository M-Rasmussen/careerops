import type { GenerationStatus } from "../types";

type Model = GenerationStatus["models"][number];
const PROVIDERS: Record<string, string> = { chatgpt: "ChatGPT plan", openrouter: "OpenRouter, metered", ollama: "local" };

/** Where a model runs, for people: "ChatGPT plan", "OpenRouter, metered", "local". */
export function providerLabel(provider: string): string {
  return PROVIDERS[provider] ?? provider;
}

/** "gpt-6.2-sol (ChatGPT plan)" for a model id such as "chatgpt:gpt-6.2-sol" (as stored on drafts and runs). */
export function modelLabel(id: string | null | undefined): string {
  if (!id) return "no model";
  const at = id.indexOf(":");
  return at < 0 ? id : `${id.slice(at + 1)} (${providerLabel(id.slice(0, at))})`;
}

/** The model a task uses: the one configured on the server (even when it isn't available: nothing else is used then),
 * else the client's choice among the available ones. */
export function taskModel(status: GenerationStatus | null | undefined, task: "writer" | "assistant",
                          choice?: string | null): Model | null {
  if (!status) return null;
  const fixed = task === "writer" ? status.writer_model : status.assistant_model;
  if (fixed) return status.models.find((m) => m.id === fixed) ?? null;
  const available = status.models.filter((m) => m.available);
  return available.find((m) => m.id === (choice || status.default_model)) ?? available[0] ?? null;
}
