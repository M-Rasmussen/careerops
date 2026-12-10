import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import type { Conversation, DataAdapter, GenerationStatus } from "../types";
import { renderAt, spiedAdapter } from "./render";

const OFF: GenerationStatus = {
  cloud_configured: false, default_model: null, models: [], max_output_tokens: 4000,
  budget: { month: "2026-12", monthly_budget_usd: "5", max_cost_per_generation_usd: "0.25", reported_spent_usd: "0",
    estimated_spent_usd: "0", reserved_usd: "0", remaining_usd: "5" },
  privacy: { data_collection: "deny", zdr_required: false, disclosure: "Fictional disclosure text." },
};
const CLOUD: GenerationStatus = { ...OFF, cloud_configured: true, default_model: "openrouter:anthropic/claude-haiku-5.5",
  models: [{ id: "openrouter:anthropic/claude-haiku-5.5", provider: "openrouter", model: "anthropic/claude-haiku-5.5", local: false, available: true }] };

const msg = (id: string, role: "user" | "assistant", content: string) =>
  ({ id, role, content, model_id: role === "assistant" ? CLOUD.default_model : null, created_at: "2026-12-10T10:00:00Z" });

/** A live-mode adapter whose conversation endpoints keep messages in memory; `fail` makes the next reply fail. */
function adapterWith(status: GenerationStatus, over: Partial<DataAdapter> = {}) {
  const convo: Conversation = { messages: [] };
  const state = { fail: false };
  const adapter = spiedAdapter({
    getGenerationStatus: async () => status,
    getConversation: async () => ({ messages: [...convo.messages] }),
    sendConversationMessage: async (_id, _model, content) => {
      if (content) convo.messages.push(msg(`u${convo.messages.length}`, "user", content));
      if (state.fail) {
        state.fail = false;
        throw new ApiError(502, "The assistant couldn't reply: The provider is rate limiting requests. Your message is saved; try again.");
      }
      convo.messages.push(msg(`a${convo.messages.length}`, "assistant", "Lead with your API work.\n- Mention the mentoring."));
      return { messages: [...convo.messages] };
    },
    ...over,
  });
  return { adapter, state };
}

async function open(adapter: DataAdapter) {
  const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
  renderAt(`/applications/drafts/${app.id}`, adapter);
  return { id: app.id, section: await screen.findByRole("region", { name: "Career assistant" }) };
}

let confirm: ReturnType<typeof vi.fn>;
beforeEach(() => { confirm = vi.fn(() => true); vi.stubGlobal("confirm", confirm); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("Career assistant", () => {
  it("explains when no model is set up and offers no chat", async () => {
    const { adapter } = adapterWith(OFF);
    const { section } = await open(adapter);
    expect(await within(section).findByText(/needs a generation model configured/)).toBeInTheDocument();
    expect(within(section).queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
  });

  it("sends a message, shows the reply, and confirms the cloud model once", async () => {
    const { adapter } = adapterWith(CLOUD);
    const { id, section } = await open(adapter);
    const box = await within(section).findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "How should I position myself?{Enter}");
    expect(await within(section).findByText(/Lead with your API work/)).toBeInTheDocument();
    expect(within(section).getByText("How should I position myself?")).toBeInTheDocument();
    expect(adapter.sendConversationMessage).toHaveBeenCalledWith(id, "openrouter:anthropic/claude-haiku-5.5", "How should I position myself?");
    await userEvent.type(box, "Anything else?");
    await userEvent.click(within(section).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(adapter.sendConversationMessage).toHaveBeenCalledTimes(2));
    expect(confirm).toHaveBeenCalledTimes(1); // once per visit, with the privacy disclosure
    expect(confirm.mock.calls[0][0]).toContain("Fictional disclosure text.");
  });

  it("keeps a message whose reply failed and retries it", async () => {
    const { adapter, state } = adapterWith(CLOUD);
    state.fail = true;
    const { id, section } = await open(adapter);
    await userEvent.type(await within(section).findByRole("textbox", { name: "Message" }), "Which projects help?{Enter}");
    expect(await within(section).findByRole("alert")).toHaveTextContent("Your message is saved");
    expect(within(section).getByText("Which projects help?")).toBeInTheDocument();
    await userEvent.click(within(section).getByRole("button", { name: "Try again" }));
    expect(await within(section).findByText(/Lead with your API work/)).toBeInTheDocument();
    expect(adapter.sendConversationMessage).toHaveBeenLastCalledWith(id, "openrouter:anthropic/claude-haiku-5.5", null);
  });

  it("gives the text back when the message wasn't saved", async () => {
    const { adapter } = adapterWith(CLOUD, {
      sendConversationMessage: async () => { throw new ApiError(422, "This month's AI budget is used up."); },
    });
    const { section } = await open(adapter);
    const box = await within(section).findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "Hello{Enter}");
    expect(await within(section).findByRole("alert")).toHaveTextContent("budget is used up");
    expect(box).toHaveValue("Hello");
    expect(within(section).queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });
});
