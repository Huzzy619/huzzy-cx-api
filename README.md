# Kora CX API

Agentic CX control plane for Kora CX. Specialized AI agents execute customer work by default; humans escalate and oversee. This API owns organisations, identity, interactions, telephony ingress, voice-agent configuration, gated tools, escalation workspace APIs, and **outbound campaigns** (audience list → AI agents dial).

A separate LiveKit-based worker (`voice_worker/`) is the real-time voice data plane. Treat its current LangGraph-based runtime as **non-normative** until rewritten to LiveKit `AgentSession` (see `../research/mvp.md`).

## Architecture

Modular monolith: Django project in `config/`, bounded contexts under `apps/`.

**Layering (Murya-style)** — see [`.cursor/rules.md`](.cursor/rules.md):

```text
views/ → services/ (or usecases/) → repositories/ → models
```

Product intent and MVP cut live in research (`../research/main_features.md`, `../research/mvp.md`). Part → app map: [`docs/architecture.md`](docs/architecture.md).

Invariants:

- The LLM never owns truth (routing, permissions, tenant scope, verification).
- Tenant isolation via `organisation` + `assert_same_organisation`.
- Transactions + transactional outbox for side effects.
- Telephony behind a port/adapter boundary (mock ships today).

## Applications

| App | Responsibility |
| --- | --- |
| `apps.common` | Bases (`BaseService`, `BaseRepository`), outbox, tenancy, auth helpers |
| `apps.organisations` | Tenant root |
| `apps.identity` | User, membership, sessions, login/MFA/refresh |
| `apps.workforce` | Team, escalation `AgentProfile`, skills |
| `apps.developer` | Service accounts, API keys |
| `apps.contact_centres` | Contact centre, queues, channel connections |
| `apps.agents` | Escalation presence / workspace APIs |
| `apps.customers` | Customers and identifiers |
| `apps.interactions` | Interaction lifecycle and events |
| `apps.telephony` | Provider ports, webhook ingestion |
| `apps.routing` | AI-default dispatch helpers, human handoff/transfer |
| `apps.voice_agents` | Agent config/versioning, sessions, tool proxy |
| `apps.integrations` | Thin mock/read backends for tools |
| `apps.campaigns` | **Agentic outbound:** audience list → AI agent dial; callbacks |
| `apps.audit` | Domain and security audit events |

## API surface

Routes under `/api/v1/` (`config/api.py`), mounted from `apps.*.views`:

| Mount | Purpose |
| --- | --- |
| `/auth/` | Identity sessions |
| `/organisations/` | Current org, invite / suspend members |
| `/contact-centres/` | Centres, escalation queues, voice channel connections |
| `/customers/` | Customer records |
| `/workforce/` | Teams and escalation agent profiles |
| `/agents/` | Escalation agent presence |
| `/interactions/` | Interaction list, read, disposition, transfer |
| `/voice-agents/` | Voice agent config lifecycle |
| `/internal/voice/` | Worker-facing session + tools |
| `/campaigns/` | Outbound campaign / audience / dial APIs |
| `/webhooks/telephony/` | Inbound telephony events |

### Greenfield migrations

```bash
dropdb kora && createdb -O kora kora
uv run python manage.py migrate
```

## Campaigns (agentic)

Operators upload an audience; the runner paces contacts; each attempt is an outbound `Interaction` for a published `VoiceAgentVersion`. Humans supervise and handle escalations — not the default dialer. Full Part 12 compliance depth follows the WhatsApp slice per research; architecture and agentic default live here.

## Voice layer

Control plane: `apps/voice_agents` (config, sessions, ID&V gates, tool allowlists).

Data plane: `voice_worker/` — separate deployable (Python 3.12 / LiveKit). Pending `AgentSession` rewrite; do not treat LangGraph supervisor as the target hot path.

## Local development

```bash
uv sync
cp .env.example .env
uv run python manage.py migrate
uv run python manage.py runserver
```

## Testing

Postgres + Redis via **testcontainers** (session-scoped). Docker required for the default suite.

```bash
make test                 # full suite (uv run python -m pytest)
make integration-test     # integration markers
uv run python -m pytest -m unit
uv run ruff check .
```

## Project layout

```text
config/            Django project + Ninja mount
apps/              Domain apps (Murya layering; per-app tests/)
workers/           Celery tasks
testkit/           Shared factories, containers, AuthenticatedTestClient
conftest.py        Root fixtures + testcontainers plugin
docs/              Architecture map
voice_worker/      Separate voice deployable (non-normative until rewrite)
```
