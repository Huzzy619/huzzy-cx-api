# Changelog

## Unreleased — Voice reliability, security and removal of stand-ins (26 November 2026)

See [livekit.md](livekit.md) for how voice works now.

### Before you deploy

- **Voice worker:** in `plugins` mode set `OPENAI_API_KEY`, `DEEPGRAM_API_KEY` and
  `CARTESIA_API_KEY`; in `inference` mode set the `LIVEKIT_INFERENCE_*` pair. The worker now
  exits with the reason instead of failing calls. An unknown `VOICE_PIPELINE_MODE` also exits.
- **SIP:** run `manage.py reprovision_sip_dispatch --dry-run`, then without `--dry-run`.
  Until then, trunks created earlier get no agent.
- **WhatsApp:** set `META_APP_SECRET`, or every webhook is refused.
- **Production:** `VOICE_WORKER_TOKEN` must be a random value of 32+ characters.
- **Deploy API and workers together:** workers must use session tokens.
- **Migrations** delete the zero-score draft quality reviews written by the old placeholder
  stage, and abort if a messaging channel uses a removed provider.

### Breaking

- Calls are **no longer recorded by default**. Enable "Record every call from the start", or a
  disclosure that is read to callers.
- Inbound SIP trunks need allowed addresses, or a username and password.
- The shared worker token works only for session initialise and credentials. The tool proxy
  also accepts the Temporal worker's token.
- Removed: the mock telephony provider (`TELEPHONY_PROVIDER` defaults to `livekit`), in-app
  Cloud simulations and their billing, the canned chat-test reply (now a `503`), the fake
  Paystack checkout and `LAGO_MARK_INVOICE_PAID_ON_INIT`, Instagram/Discord/TikTok
  placeholder connectors, the unused transfer endpoint, and placeholder quality scores.
- Mockoon is an opt-in Compose profile (`mocks`); ledger URLs have no default.
- Custom endpoints no longer fall back to third-party providers unless they opt in.
- Scenario export is now one `scenarios.yaml` in LiveKit CLI format.

### Fixed

- Accepting a handoff completed the live call, and could remove the caller, a supervisor and
  the recorder. A hang-up webhook arriving first could leave calls at `ended`.
- WhatsApp handoff, listen-in and recording used the self-hosted server.
- Outbound calls used an endpoint LiveKit does not serve. The agent now dials, reports the
  result and handles voicemail.
- Inbound calls had no agent if LiveKit's webhook did not arrive.
- Ending the agent left phone callers connected to silence.
- Silence settings did nothing; triage ignored the handoff message; integration tools did not
  tell the model their parameters.

### Fixed: found by real calls and the browser suite (these predate this release)

- Call transcripts were never saved: LiveKit's session report nests the turns under
  `chat_history.items`.
- The Designer's chat test failed for any agent whose model was stored as `provider/model`
  (the platform's own format), and the canned reply hid it.
- Speech-to-text providers that do not stream (OpenAI) got no fallback.
- The desk accept response dropped `assistant_removed` (new in this release).
- The voice agent page could be edited and saved before the agent had loaded, so a save
  could replace the agent's settings with defaults, and loading discarded early edits.

### Fixed: found by code review, test repair and log analysis

- Outbound: an answered call can be handed to a person and wrapped up; dial reports that
  arrive early, or after an unknown dispatch, are kept; with voicemail detection the
  outcome is reported after the verdict.
- Calls: the assistant leaves when a desk agent joins; a failed WhatsApp hang-up falls
  back to deleting the room; a failed workflow start no longer costs the caller their
  agent; a hang-up during worker start-up no longer leaves the interaction unfinished.
- A redelivered messaging webhook returned a server error after the dedupe cache expired.
- Workflow-bound numbers and messaging channels raised `SynchronousOnlyOperation`.
- "Failed to detach context" log errors after a client disconnected.
- The test suite could reach real providers with the keys in `.env`.

### Added

- Dispatch retries, a clean-up of abandoned sessions, a per-session media plane, a build
  fingerprint in worker logs, and `lk agent simulate` support.

## Unreleased — Console integration fixes (November 2026)

### Breaking: approval signals are refused over HTTP

`POST /api/v1/{organisation_id}/internal/temporal/workflows/{workflow_id}/signal/{name}` now
returns `403` for any `approval.*` signal name. The route only checks authentication, so it
allowed a member to skip role, separation-of-duties and quorum rules. Use
`/actions/{id}/approve` or `/actions/{id}/reject`. Other signals are unchanged.

### Security

- The temporal bridge's organisation ownership check was not awaited for post-call, digital,
  approval and workflow-run ids, so it always passed. A member of one organisation who knew
  an id could signal another organisation's workflow. It is now enforced.

### Plans

- `developer_api` and `webhooks` are enabled on every plan, including Free. Free keeps one seat.

### API

- `GET /interactions` accepts `customer_id`.
- `GET /interactions/quality` also returns `score_breakdown`, `channel`, `customer_name` and
  `interaction_started_at`, newest first.
- Voice agent chat test responses include `reply_source` (`model` or `stub`).
- Approval decisions no longer return `500` when the approval workflow is missing. A rejection
  succeeds, and an approval that completes quorum executes in process. If Temporal can't be
  reached, the response is `503`; the decision has already been saved.

### Fixed

- Migrating a fresh database no longer fails in `integrations.0003_s04_seed_demo_source`.
- The test suite imports again with factory-boy 3.3.

## Unreleased — Developer public API and Svix webhooks (S14)

### Webhooks: cutover to Standard Webhooks

Outbound customer webhooks are now dispatched through Svix. Receivers must verify
deliveries using the [Standard Webhooks](https://www.standardwebhooks.com/) headers:

| Header | Purpose |
| --- | --- |
| `svix-id` | Unique message id. Use it to deduplicate retries. |
| `svix-timestamp` | Unix timestamp. Reject deliveries outside your tolerance window. |
| `svix-signature` | HMAC signature(s) of `id.timestamp.body`, using the endpoint's `whsec_` secret. |

**Breaking change:** the legacy `X-Kora-Signature` header is no longer sent. Update your
receiver to verify the headers above (Svix and Standard Webhooks libraries exist for most
languages) before enabling endpoints in the Webhooks page. Signing secrets are created and
shown in the embedded App Portal; Kora does not store them.

Each message is created with `Idempotency-Key` equal to the Kora outbox event id, so a
duplicate drain never produces a duplicate delivery. Retries, endpoint disabling and
recovery are owned by Svix. Failing or disabled endpoints are surfaced on the Webhooks page.

Event type changes: `interaction.handoff_requested` is published as `interaction.escalated`.

### Public API

- API keys are issued with `kora_live_` / `kora_test_` prefixes. Existing keys keep working.
- Keys are scoped, hashed at rest, revocable, and shown in plaintext once on creation.
- Each key is rate limited; over-limit requests receive `429` with `Retry-After`.
- OpenAPI is served with a `bearerAuth` security scheme.

### Removed

- The preview Dead-letter queue and Traces pages in the Developer section.
