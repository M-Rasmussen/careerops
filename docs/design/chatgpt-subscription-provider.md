# ChatGPT subscription provider (Sign in with ChatGPT)

Status: account connection, provider adapter and safeguards implemented. Plan usage with applicant data is **off**
(`CHATGPT_APPLICANT_DATA_ENABLED=false`), and no existing provider default changed.

Reference: OpenAI's Sign in with ChatGPT documentation for open-source / locally hosted apps (sign-in, accounts and
sessions, token reference, errors and recovery, UI guidelines), and the Phase 0 proof of concept (December 2026:
sign-in, model listing, a strict 3-field schema and the real v12 résumé schema with fictional data all succeeded;
remote revocation confirmed).

## Privacy: unresolved questions

OpenAI's Sign in with ChatGPT pages don't say:

- how long prompts and answers sent with plan usage are retained;
- whether they may be used for training;
- whether the user's ChatGPT data controls (e.g. "Improve the model for everyone") apply to them;
- whether abuse-monitoring retention matches the API's (the API data page covers API organizations only).

CareerOps sends `store: false`, which the route requires. It is **not** documented as zero retention and must never
be described as such. This isn't equivalent to the OpenRouter routing CareerOps uses (`data_collection: deny`, optional
ZDR).

Until the applicant has reviewed this and set `CHATGPT_APPLICANT_DATA_ENABLED=true`, `ai_usage.metered_completion`
refuses every ChatGPT plan call before reserving or sending anything, even when a caller injects a provider. Every
metered call carries applicant data, so there is no exemption. When it is enabled, the existing restrictions on what a
prompt contains still apply: no contact details, work authorization, compensation or other answers.

## Security design

**Flow.** Authorization code with PKCE S256, `state` and `nonce` (32 random bytes each, single use, 10-minute TTL, at
most 3 pending, kept in memory). The first registration uses `client_id=dynamic_agent_client` with
`agent_name_hint=CareerOps` and a stable `ext_agent_host_id` (`urn:uuid`). The issued `oaiapp_…` client id arrives on
the callback and is saved before the code exchange, as the docs ask. Reauthorization uses the issued client id with the
retained ID token and email as hints. Scopes: `openid profile email offline_access resource.invoke
chatgpt.tokens.use.direct`; resource `https://api.openai.com/v1`; redirect `http://127.0.0.1:<API port>/auth/callback`
(only the port may vary; never `localhost`).

**ID token verification** happens before anything is stored, in pure Python (no new dependency):

- RS256 only, with the key chosen by `kid` from the JWKS that OpenAI's discovery document names;
- modulus of at least 2048 bits, EMSA-PKCS1-v1_5 compared in constant time;
- issuer `https://auth.openai.com`, audience = the issued client id, expiry (60 s leeway), nonce, a non-empty `sub`.

A different account (`sub`) than the connected one is refused until the applicant chooses to forget the account.

**Plan authorization.** The granted scopes are stored; plan usage needs `chatgpt.tokens.use.direct`. Without it the
account reads as connected but not authorized, and every plan call is refused.

**Storage** (`services/chatgpt_account.py`):

- `CHATGPT_STATE_DIR`, the dedicated Docker volume `careerops_chatgpt` at `/var/lib/careerops/chatgpt`;
- directory 0700, files 0600, written atomically (temporary file, fsync, rename, directory fsync);
- removed files are overwritten first.

The volume is separate from the database: credentials are never in PostgreSQL, `pg_dump` backups, logs, API responses,
the frontend or Git. The files are:

| File | Holds | Secret |
|---|---|---|
| `host.json` | installation id | no |
| `registration.json` | issued client id, subject, email, name; kept on disconnect | no |
| `credentials.json` | access, refresh and ID tokens, expiry, scopes | **yes** |
| `state.json` | needs_reauth, paused, last error code | no |

**Refresh.** Tokens are refreshed 2 minutes before expiry, under a thread lock plus an exclusive `flock` (threads and
processes). The credentials are re-read after taking the lock, so concurrent callers share one refresh. The access
token, expiry, scopes and the rotated refresh token are written together.

- Terminal errors (`invalid_grant`, `refresh_token_reused`, `…_expired`, …) drop the tokens, keep the ID token as a
  hint and set `needs_reauth`. There is never an automatic reauthorization or retry.
- Transient errors keep the tokens.
- A 401 from the Responses API also sets `needs_reauth`.

**Disconnect.** Revokes the refresh token at the discovery document's `revocation_endpoint` (one retry on a network
error or 5xx, reported as `not_confirmed` otherwise), then removes the tokens. The registration and host id are kept
unless the applicant chooses to forget the account (API `forget: true`).

**Endpoints:**

- `GET /api/ai/chatgpt`: status, models and limits; never tokens or the client id.
- `POST …/connect`, `…/disconnect`, `…/resume`: the CSRF middleware applies (`X-CareerOps-Request`, same origin), and
  Host is trusted.
- `GET /auth/callback`: the one state-changing GET. It acts only with a pending state this API created from a
  CSRF-checked POST. It answers with a 303 to the page that started the sign-in (built from that POST's trusted Host),
  or a fixed escaped page for an unknown state, with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`.
- Its query string is replaced by `?[redacted]` in uvicorn's access log (`RedactCallbackQuery`). Nothing else logs
  URLs, tokens or response bodies.

## Provider adapter

`agent/chatgpt_provider.ChatGPTSubscriptionProvider` implements `ModelProvider.complete` over
`POST https://api.openai.com/v1/responses`.

**Request:**

- `stream: true` and `store: false`;
- system messages become `instructions`; user and assistant turns become input items;
- `response_format` json_schema becomes `text.format`, the strict schema passed unchanged;
- `reasoning.effort` only when the model advertises that level, from `GENERATION_REASONING_EFFORT`.

Tools, tool messages, other formats and unknown fields are refused before any call. No `max_output_tokens`,
`temperature`, `metadata` and so on (the route rejects them). urllib, no SDK, no retries.

**Success** is only `response.completed`, with the text of its output message (the streamed deltas are a fallback).
Every other outcome raises a `ProviderError` that never carries partial text:

| Outcome | reason |
|---|---|
| Stream ended without a terminal event, connection error or stall | `interrupted` |
| `response.incomplete` (max_output_tokens) | `truncated` |
| `response.incomplete` (content_filter), refusal content | `refused` |
| Other incomplete, or a completed event whose status isn't completed | `incomplete` |
| `response.failed`, `error` event | `chatgpt_error` (`usage_limit` for the usage-limit code) |
| Total deadline passed | `deadline` |
| Answer over the cap, or stream over 8 MB | `output_limit` |

**HTTP errors** (only codes, statuses and the parameter name are kept):

| Error | reason |
|---|---|
| `subscription_sharing_usage_limit_exceeded` | `usage_limit` |
| 401 | `chatgpt_auth` |
| 403 / `user_not_eligible` | `not_eligible` |
| `unsupported_capability` (+ param) | `unsupported_capability` |
| `usage_unavailable` | `usage_unavailable` |
| other 429 | `chatgpt_rate_limited` (not `rate_limited`, so Phase 6's retry never applies) |
| anything else | `chatgpt_error` |

## Execution safeguards

- Allowlist only: `chatgpt:<slug>` in `GENERATION_MODELS`. A ChatGPT model is never the implicit default (not local).
  The slug must also be in the signed-in account's own catalog (`GET /v1/models`, visibility `list`, cached 10 min).
- **Total wall-clock deadline** `CHATGPT_DEADLINE_SECONDS` (240). See "Worst-case request time" below.
- **Streamed answer cap** `CHATGPT_MAX_OUTPUT_CHARS` (60,000).
- **Local ceiling** `CHATGPT_MAX_REQUESTS_PER_DAY` (40 per UTC day). Every attempt counts, whatever its outcome. The
  count and the `agent_runs` insert happen in one transaction under advisory lock `SUBSCRIPTION_LOCK` (4_041_005), so
  concurrent calls can't pass it together. 0 = no plan calls.
- **Usage limit**: plan usage is paused (persisted), and every later call is refused before sending until the applicant
  resumes it in AI settings. The usage-limit error is never retried.
- **No fallback**: a plan call never switches to OpenRouter or a paid OpenAI API (no code path exists; the tests fail
  if `build_generation_provider` is reached), and CareerOps never buys or enables credits.
- **ChatGPT's own credits are OpenAI's setting, not CareerOps'.** OpenAI's guidelines say plan usage draws on the "plan
  or credits balance". Whether ChatGPT uses purchased credits after the plan's limit, and automatic reload, are set in
  the ChatGPT account (chatgpt.com/settings/usage, linked as Manage usage). CareerOps can't see or change them. It only
  stops calling after a usage-limit error (pause) or its own daily ceiling.
- **Existing protections unchanged**:
  - `MAX_OPERATION_CALLS` per résumé operation and the bounded writer retries;
  - the OpenRouter budget, cap, reservation and settlement code;
  - no USD is charged for plan calls (`cost_status: none`), and they don't touch the monthly USD budget.

## Worst-case request time

The deadline is measured from the start of the Responses request, including obtaining the access token. It is checked
before every read of the stream. Each blocking socket operation (connect, each TLS handshake step, send, each read) can
wait up to `MAX_READ_TIMEOUT` = 30 s, or the deadline if shorter.

- **Once response headers have arrived:** the request ends within max(time to headers, deadline) + 30 s. That is
  **240 + 30 = 270 s** with the defaults: the last check can pass just before the deadline, and the read after it can
  wait 30 s more.
- **Before the response headers** (an access-token refresh when one is due, then connect, TLS, send and the header
  read): the limit is 30 s per socket operation, not a total. A stalled server is cut after 30 s per operation, so each
  of the two HTTP exchanges takes at most a few times 30 s. A server that keeps trickling bytes could hold this phase
  longer. If it finishes past the deadline, the first check fails the request before any answer is read.
- **The model list** is checked before the request is reserved, and refreshed at most every 10 minutes. It has the same
  30 s per-operation limit, and the refresh token call it may need does too.

So for a responsive or silent OpenAI the bound is **270 s** for the request. A hard wall-clock cut of the connection
phase would need a watchdog that closes the socket; that isn't implemented.

## Remaining work

- **Decide privacy:** confirm retention and training with OpenAI before enabling applicant data.
- **Choose which tasks may use plan usage** (assistant chat first?) and expose a model choice in the UI. Today plan
  usage only works through `GENERATION_MODELS` / task model settings with the gate on.
- **Show** "Using ChatGPT plan" near the composer and model selector when plan usage is active (UI guidelines).
- **Untested against the real service:** error paths (usage limit, refresh failure, interrupted streams) and long
  revision prompts.
- **Not implemented:** a Settings control for "forget account", and showing the plan type. The ID token has no plan
  claim.
