# Self-hosted Lago (S13)

Pinned Free Forever stack for Kora billing (`getlago/api:v1.57.0`, `getlago/front:v1.57.0`).

Based on [Lago Docker docs](https://getlago.com/docs/guide/lago-self-hosted/docker). Do **not** use the `latest` tag.

## Ports (Kora-safe)

| Service | Host | Notes |
| --- | --- | --- |
| Lago API | `3010` | Host `3000` is often taken locally; set Kora `LAGO_API_URL=http://localhost:3010` |
| Lago UI | `8088` | Maps to container `8080` |
| Postgres / Redis | internal only | Avoids clash with Kora Compose `5432` / `6379` |

## Quick start

```bash
cd deploy/lago
cp .env.example .env
# Generate RSA key (required):
echo "LAGO_RSA_PRIVATE_KEY=\"$(openssl genrsa 2048 | openssl base64 -A)\"" >> .env
docker compose up -d
```

- UI: http://localhost:8088  
- API: http://localhost:3010  

Sign up once in the UI, create an **API key**, and put it in Kora as `LAGO_API_KEY`.

## Dual webhooks (Lago + Paystack)

```text
Console top-up
  → Lago wallet_transaction (invoice required)
  → Kora starts Paystack checkout (authorization_url → UI)
  → customer pays
  → Paystack charge.success → POST /api/v1/webhooks/paystack
  → Kora verifies + marks Lago invoice paid
  → Lago wallet_transaction settled → POST /api/v1/webhooks/lago
  → OrgCreditWallet topped up
```

| Webhook | URL | Secret / signature |
| --- | --- | --- |
| Lago | `POST /api/v1/webhooks/lago/` | `LAGO_WEBHOOK_SECRET` (`X-Lago-Signature`) |
| Paystack | `POST /api/v1/webhooks/paystack/` | `PAYSTACK_SECRET_KEY` (`x-paystack-signature`) |

Both endpoints verify the signature, write a `ProviderLog` row, enqueue a Celery task (`workers.billing_tasks.*`), and return `{ok, queued, provider_log_id}` immediately. Processing marks the log `resolved` when finished.

Point Lago webhooks at Kora with `LAGO_WEBHOOK_SECRET`. For local Compose → host API, set `LAGO_WEBHOOK_ALLOW_PRIVATE_URLS=true` and use e.g. `http://host.docker.internal:8000/api/v1/webhooks/lago`.

In the Paystack dashboard, set the webhook URL to `https://<public-api>/api/v1/webhooks/paystack/` (or `http://host.docker.internal:8000/...` via a tunnel for local).

USD: connect Stripe inside the Lago UI (native; Kora observes only). NGN: Paystack checkout via `apps/billing/payment_gateways/`.

## Seed catalog

After the API is healthy and you have an API key:

```bash
./scripts/seed_catalog.sh
```

Creates billable metrics + default plan codes expected by Kora (`seat`, `telephony_minute`, `whatsapp_conversation`, `stt_second`, `llm_token`, `cloud_sim_text_run`, `cloud_sim_audio_run`, plan `kora_default`, wallet code `kora_prepaid`).

## Kora env

```
LAGO_API_URL=http://localhost:3010
LAGO_API_KEY=...
LAGO_WEBHOOK_SECRET=...
LAGO_PLAN_CODE=kora_default
LAGO_WALLET_CODE=kora_prepaid
LAGO_WALLET_RATE_AMOUNT=1
PAYSTACK_SECRET_KEY=...   # NGN invoices + webhook HMAC
PAYSTACK_PUBLIC_KEY=...
# Dev only — never in prod:
# LAGO_MARK_INVOICE_PAID_ON_INIT=true
```
