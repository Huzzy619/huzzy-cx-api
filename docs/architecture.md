# Kora CX API — Architecture map

Control plane: Django modular monolith under `apps/`. Data plane voice worker: `voice_worker/` (non-normative until LiveKit `AgentSession` rewrite).

Research precedence: `../research/mvp.md`, `../research/main_features.md`, `../research/parts.md`.

## Research Part → app

| Research | App |
| --- | --- |
| Part 1 — Identity, auth, tenancy | `identity`, `organisations`, `workforce`, `developer` |
| Part 2 — Telephony / BYOC | `telephony`, `contact_centres` |
| Part 3 — WhatsApp | *(not yet)* |
| Part 4 — Interaction lifecycle | `interactions`, `common` (outbox) |
| Part 5 — Routing / escalation delivery | `routing`, `agents` |
| Part 6 — AI agent runtime (control plane) | `voice_agents` |
| Part 7 — Tool proxy / integrations | `voice_agents.tools`, `integrations` (read-only lookups; no mutate tools in MVP) |
| Part 8 — Escalation workspace APIs | `agents` (+ frontend elsewhere) |
| Part 9 — Post-call / async AI | `workers/` |
| Part 12 — Outbound campaigns (agentic list dial) | `campaigns` |
| Audit | `audit` |

## Campaigns (agentic)

Operators upload an audience; the campaign runner paces contacts; each attempt is an outbound `Interaction` dispatched to a published `VoiceAgentVersion`. Humans supervise and take escalations — they are not the default dialer.

## Layering

See `.cursor/rules.md`. Shared: `apps.common.base_service`, `base_repository`, `responses`.
