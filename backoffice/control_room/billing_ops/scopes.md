# Billing Ops scopes

| Scope | Purpose |
|---|---|
| `billing_overview` | Dashboard of intents, gaps, and unresolved ProviderLogs |
| `provider_log_detail` | Inspect a single ProviderLog payload |
| `provider_log_retry` | Re-queue Paystack/Lago webhook processing (mutates, superuser) |
| `billing_provision` | Provision Lago customer/subscription/wallet (mutates, superuser) |
| `agent_billing_summary` | MCP read summary (`agents` group) |
