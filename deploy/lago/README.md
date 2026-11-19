# Self-hosted Lago (S13)

Pinned Free Forever stack for Kora billing (`getlago/api:v1.57.0`, `getlago/front:v1.57.0`).

Based on [Lago Docker docs](https://getlago.com/docs/guide/lago-self-hosted/docker). Do **not** use the `latest` tag.

## Ports (Kora-safe)

| Service | Host | Notes |
| --- | --- | --- |
| Lago API | `3010` | Host `3000` is often taken locally. From the host (Django run directly) use `LAGO_API_URL=http://localhost:3010`; from inside the Kora API container use `http://host.docker.internal:3010` |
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
  → Kora verifies, credits OrgCreditWallet idempotently, and marks Lago invoice paid
  → Lago wallet_transaction settled → POST /api/v1/webhooks/lago
  → duplicate-safe wallet credit reconciliation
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

The script also seeds the six paid Starter/Business/Enterprise monthly/yearly
plans, recurring active-seat fixed charges, and Lago entitlement records.
Plan prices and limits are provisional; [`apps/billing/plan_catalog.py`](../../apps/billing/plan_catalog.py)
is the Kora-side source for the public catalog and application gates. Run the
script again after intentional catalog changes; it upserts the resources.

Workspace access is charged at the plan interval. Active seats are charged
monthly, including seats on annual plans. Usage metrics currently have zero
Lago charges: Cloud simulations and WhatsApp Voice use Kora's separate prepaid
credit wallet, and no approved tariff/producer exists for the other metrics.
Do not add usage prices until both the rate and an authoritative producer are
confirmed.

The console reads `GET /api/v1/plans` and tenant subscription routes under
`/api/v1/{organisation_id}/billing/subscription`. Paid upgrades stay pending
until the invoice payment is verified; downgrades and cancellation are
scheduled for period end. `keep` clears a scheduled cancellation. Kora enforces
entitlements and seat caps; Lago entitlement records are not a substitute for
those application-side checks.

## Kora env

Host-run Django (`manage.py`, `pytest`) talks to Lago on `localhost`. The Kora
Compose stack overrides this: `x-app-env` sets
`LAGO_API_URL=http://host.docker.internal:3010` (and `x-app` declares
`extra_hosts: host.docker.internal:host-gateway` so Linux works like Docker
Desktop). Override with `LAGO_API_URL_DOCKER=...` if Lago lives elsewhere.

```
LAGO_API_URL=http://localhost:3010   # host-run Django; containers get the host.docker.internal value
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

Billing links are created automatically: signup enqueues
`workers.billing_tasks.provision_billing_link`, and the first top-up calls
`ensure_billing_link()` if that background run has not finished. Customers
never provision Lago themselves. Staff can still provision or re-provision an
organisation from **Billing Ops**.
