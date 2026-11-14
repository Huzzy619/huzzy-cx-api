# Platform Health scopes

| Scope | Purpose |
|---|---|
| `health_overview` | Outbox, webhook health, stuck dials, send failures |
| `outbox_redrive` | Return retryable FAILED outbox rows to PENDING (mutates, superuser) |
| `agent_health_summary` | MCP read summary (`agents` group) |
