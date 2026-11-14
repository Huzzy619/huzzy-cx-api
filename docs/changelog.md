# Changelog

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
