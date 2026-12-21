import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import type { ChatGPTStatus, GenerationStatus } from "../types";
import { renderAt, spiedAdapter } from "./render";

const BASE: ChatGPTStatus = {
  state: "not_connected", account: null, registered: false, plan_usage_authorized: false, paused: false,
  paused_reason: null, last_error: null, pending_sign_in: false, sign_in_error: null, models: [], models_error: null,
  configured_models: [], applicant_data_enabled: false, requests_today: 0, max_requests_per_day: 40,
  deadline_seconds: 240, max_output_chars: 60000, manage_usage_url: "https://chatgpt.com/settings/usage",
  redirect_uri: "http://127.0.0.1:8000/auth/callback",
  privacy: "OpenAI's Sign in with ChatGPT documentation doesn't say how prompts are retained.",
};
const CONNECTED: ChatGPTStatus = {
  ...BASE, state: "connected", registered: true, plan_usage_authorized: true, requests_today: 3,
  account: { email: "jordan.sample@example.com", name: "Jordan Sample" },
  models: [{ slug: "gpt-6.2-sol", display_name: "GPT-6.2 Sol", reasoning_levels: ["low", "medium"] },
           { slug: "gpt-6-luna", display_name: "GPT-6 Luna", reasoning_levels: [] }],
  configured_models: [{ id: "chatgpt:gpt-6.2-sol", model: "gpt-6.2-sol", in_account: true }],
};

const GENERATION: GenerationStatus = {
  cloud_configured: true, default_model: "openrouter:anthropic/claude-haiku-5.5",
  writer_model: "chatgpt:gpt-6.2-sol", assistant_model: "chatgpt:gpt-6-luna",
  models: [
    { id: "openrouter:anthropic/claude-haiku-5.5", provider: "openrouter", model: "anthropic/claude-haiku-5.5", local: false, available: true },
    { id: "chatgpt:gpt-6.2-sol", provider: "chatgpt", model: "gpt-6.2-sol", local: false, available: true },
    { id: "chatgpt:gpt-6-luna", provider: "chatgpt", model: "gpt-6-luna", local: false, available: true }],
  tasks: {
    writer: { model: "chatgpt:gpt-6.2-sol", provider: "chatgpt", reasoning_effort: "medium", fixed: true },
    assistant: { model: "chatgpt:gpt-6-luna", provider: "chatgpt", reasoning_effort: "low", fixed: true } },
  max_output_tokens: 12000,
  budget: { month: "2026-12", monthly_budget_usd: "25.00", max_cost_per_generation_usd: "0.25", reported_spent_usd: "1.25",
    estimated_spent_usd: "0.10", reserved_usd: "0", remaining_usd: "23.65" },
  privacy: { data_collection: "deny", zdr_required: true, disclosure: "Fictional disclosure." },
};

describe("AI settings", () => {
  afterEach(() => {
    localStorage.clear();
    vi.unstubAllGlobals();
  });

  it("offers Continue with ChatGPT and sends the browser to OpenAI's sign-in", async () => {
    const adapter = spiedAdapter({
      getChatGPTStatus: async () => BASE,
      connectChatGPT: async () => ({ authorization_url: "https://auth.openai.com/api/accounts/authorize?x=1" }),
    });
    renderAt("/settings/ai", adapter);
    expect(await screen.findByText("Not connected")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Continue with ChatGPT" });
    expect(button.querySelector("img")).toHaveAttribute("alt", "");
    expect(screen.getByRole("link", { name: "Manage usage" })).toHaveAttribute("href", "https://chatgpt.com/settings/usage");
    expect(screen.queryByRole("button", { name: "Disconnect" })).not.toBeInTheDocument();
    expect(screen.getByText(/never use your ChatGPT plan yet/)).toBeInTheDocument();
    expect(screen.getByText(/never switches to OpenRouter or a paid OpenAI API/)).toHaveTextContent(/controlled in your ChatGPT account/);
    const assign = vi.fn();
    vi.stubGlobal("location", { href: window.location.href, assign });  // after the router has read the path
    await userEvent.click(button);
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://auth.openai.com/api/accounts/authorize?x=1"));
    expect(adapter.connectChatGPT).toHaveBeenCalledTimes(1);
  });

  it("shows each task's model, provider and reasoning, and plan requests apart from metered spending", async () => {
    renderAt("/settings/ai", spiedAdapter({ getChatGPTStatus: async () => CONNECTED, getGenerationStatus: async () => GENERATION }));
    const card = await screen.findByRole("region", { name: "Models in use" });
    expect(within(card).getByText(/^Résumé writing$/).nextElementSibling).toHaveTextContent(
      "gpt-6.2-sol (ChatGPT plan) · medium reasoning");
    // GPT-6 Luna advertises no reasoning levels here: "low" isn't sent and the page says so
    expect(within(card).getByText(/^Career assistant$/).nextElementSibling).toHaveTextContent(
      "gpt-6-luna (ChatGPT plan) · the model's default reasoning (low isn't offered by this model)");
    expect(within(card).getByText("ChatGPT plan").nextElementSibling).toHaveTextContent("3 of 40 requests today · no metered cost");
    expect(within(card).getByText("Metered API (OpenRouter)").nextElementSibling).toHaveTextContent(
      "$1.35 of $25.00 this month (2026-12) · CareerOps' estimates; ChatGPT plan requests aren't included");
  });

  it("shows the connected account, plan authorization, models and disconnects", async () => {
    let status = CONNECTED;
    const adapter = spiedAdapter({
      getChatGPTStatus: async () => status,
      disconnectChatGPT: async () => { status = BASE; return { revocation: "confirmed" as const }; },
    });
    renderAt("/settings/ai", adapter);
    expect(await screen.findByText("jordan.sample@example.com")).toBeInTheDocument();
    expect(screen.getByText("Authorized")).toBeInTheDocument();
    expect(screen.getByText(/3 of 40/)).toBeInTheDocument();
    const models = screen.getByRole("region", { name: "Available models" });
    expect(within(models).getByText("GPT-6.2 Sol")).toBeInTheDocument();
    expect(within(models).getByText("GPT-6 Luna")).toBeInTheDocument();
    expect(within(models).getAllByText("Allowed in CareerOps")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Continue with ChatGPT" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText(/no longer holds a ChatGPT session/)).toBeInTheDocument();
    expect(await screen.findByText("Not connected")).toBeInTheDocument();
    expect(adapter.disconnectChatGPT).toHaveBeenCalledTimes(1);
  });

  it("explains a paused plan and an ended session, and resumes only on request", async () => {
    let status: ChatGPTStatus = { ...CONNECTED, paused: true, paused_reason: "usage_limit" };
    const adapter = spiedAdapter({
      getChatGPTStatus: async () => status,
      resumeChatGPT: async () => { status = CONNECTED; },
    });
    renderAt("/settings/ai", adapter);
    expect(await screen.findByText(/usage limit was reached/)).toBeInTheDocument();
    expect(adapter.resumeChatGPT).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Resume plan usage" }));
    await waitFor(() => expect(screen.queryByText(/usage limit was reached/)).not.toBeInTheDocument());

    status = { ...BASE, state: "needs_reauth", registered: true, account: CONNECTED.account };
    renderAt("/settings/ai", spiedAdapter({ getChatGPTStatus: async () => status }));
    expect(await screen.findByText(/session ended/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Continue with ChatGPT" }).length).toBeGreaterThan(0);
  });

  it("welcomes a first connection once and reports a failed sign-in", async () => {
    renderAt("/settings/ai?chatgpt=connected", spiedAdapter({ getChatGPTStatus: async () => CONNECTED }));
    expect(await screen.findByText("You’re using your ChatGPT plan")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Got it" }));
    expect(screen.queryByText("You’re using your ChatGPT plan")).not.toBeInTheDocument();
    expect(localStorage.getItem("careerops-chatgpt-welcome-seen")).toBe("1");

    renderAt("/settings/ai?chatgpt=failed", spiedAdapter({
      getChatGPTStatus: async () => ({ ...BASE, sign_in_error: "The ID token was issued to another client. Nothing was saved." }),
    }));
    expect(await screen.findByRole("alert")).toHaveTextContent("issued to another client");
  });

  it("forgets a previously connected account so another one can connect", async () => {
    let status: ChatGPTStatus = { ...BASE, registered: true, account: CONNECTED.account };
    const adapter = spiedAdapter({
      getChatGPTStatus: async () => status,
      disconnectChatGPT: async () => { status = BASE; return { revocation: "not_needed" as const }; },
    });
    renderAt("/settings/ai", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Forget account" }));
    expect(adapter.disconnectChatGPT).toHaveBeenCalledWith(true);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Forget account" })).not.toBeInTheDocument());
  });

  it("is reachable from the navigation", async () => {
    renderAt("/", spiedAdapter());
    expect(await screen.findByRole("link", { name: /AI settings/ })).toHaveAttribute("href", "/settings/ai");
  });

  it("calls the API with the CSRF header and never asks for tokens", async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ authorization_url: "u", revocation: "confirmed" }), { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.connectChatGPT();
    await liveAdapter.disconnectChatGPT();
    await liveAdapter.resumeChatGPT();
    const calls = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [url, init.method])).toEqual([
      ["/api/ai/chatgpt/connect", "POST"], ["/api/ai/chatgpt/disconnect", "POST"], ["/api/ai/chatgpt/resume", "POST"]]);
    for (const [, init] of calls) expect((init.headers as Record<string, string>)["X-CareerOps-Request"]).toBe("1");
    expect(calls[1][1].body).toBe(JSON.stringify({ forget: false }));
  });
});
