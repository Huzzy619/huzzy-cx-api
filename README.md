# Kora CX API

Agentic CX control plane for Kora CX. Specialized AI agents execute customer work by default; humans escalate and oversee. This API owns organisations, identity, interactions, telephony ingress, voice-agent configuration, gated tools, escalation workspace APIs, and **outbound campaigns** (audience list → AI agents dial).

A separate LiveKit agent server (`voice_worker/`) is the real-time voice data plane. See [../research/api/livekit.md](../research/api/livekit.md).

## Architecture

Modular monolith: Django project in `config/`, bounded contexts under `apps/`.

**Layering (Murya-style)** — see [`.cursor/rules.md`](.cursor/rules.md):

```text
views/ → services/ (or usecases/) → repositories/ → models
```

Product intent and MVP cut live in research (`../research/main_features.md`, `../research/mvp.md`). Part → app map: [`../research/api/architecture.md`](../research/api/architecture.md).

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
| `/internal/temporal/` | Signal, update, query and cancel for the caller's own workflows. `approval.*` signals are refused (403) |

High-risk approvals are decided only through `/actions/{id}/approve` and `/actions/{id}/reject`, which enforce roles, separation of duties and quorum before signalling the workflow.

### Greenfield migrations

```bash
dropdb kora && createdb -O kora kora
uv run python manage.py migrate
```

## Campaigns (agentic)

Operators upload an audience; the runner paces contacts; each attempt is an outbound `Interaction` for a published `VoiceAgentVersion`. Humans supervise and handle escalations — not the default dialer. Full Part 12 compliance depth follows the WhatsApp slice per research; architecture and agentic default live here.

## Voice layer

**[../research/api/livekit.md](../research/api/livekit.md)** describes the LiveKit setup end to end: self-hosted vs Cloud, how models and keys are chosen, agent dispatch, call flows, security and what has not been verified.

Control plane: `apps/voice_agents` (config, sessions, ID&V gates, tool allowlists).

Data plane: `voice_worker/` — separate deployable (Python 3.12) built on LiveKit `AgentSession`. Rebuild its image after source changes; it is not bind-mounted.

## Local development

The local platform is Docker Compose: API, Postgres, Redis, RabbitMQ, MinIO, LiveKit, a LiveKit SIP service on the same Redis, Temporal (`start-dev`, not for production), a Temporal worker that registers `HealthPingWorkflow` and `PostCallEnrichmentWorkflow`, and Celery. Celery beat publishes the transactional outbox. When `TEMPORAL_POSTCALL` is `dual` or `temporal`, that consumer starts `PostCallEnrichmentWorkflow`. The default `off` keeps the Celery summary. Stack choices live in [`../research/00-stack-lock.md`](../research/00-stack-lock.md); this slice is [`../research/sprints/S02-local-platform-compose.md`](../research/sprints/S02-local-platform-compose.md) and [`../research/sprints/S03-voice-ingress-livekit.md`](../research/sprints/S03-voice-ingress-livekit.md).

```bash
cp .env.example .env
docker compose up -d --build
```

Postgres is published on 5432 and Redis on 6379. If another process already has one of those ports, set `POSTGRES_PUBLISH_PORT` or `REDIS_PUBLISH_PORT`.

The API container runs migrations on startup. Create an admin user when you need one:

```bash
docker compose exec api python manage.py createsuperuser
```

| Surface | URL | Local credentials |
| --- | --- | --- |
| API | http://localhost:8000 | |
| Temporal UI | http://localhost:8233 | namespace `default` |
| Mockoon (profile `mocks`, off by default) | http://localhost:3001 | `GET /health`, `GET /v1/transactions/txn_demo_001` |
| RabbitMQ | http://localhost:15672 | `kora` / `kora` |
| MinIO console | http://localhost:9001 | `minioadmin` / `minioadmin_secret` (`pgsty/silo`; upstream community images no longer pull) |
| LiveKit | http://localhost:7880 | key `devkey`, secret `secret_dev_key_koracx_32chars_min` |
| LiveKit SIP | `localhost:5060` (UDP/TCP), RTP `10000-10020/udp` | same key; local range is narrower than production `10000-20000` |

Compose profiles:

| Profile | Adds |
| --- | --- |
| `voice` | The agent server for browser tests, SIP and the desk. Rebuild it after changing `voice_worker/` (`--build`) |
| `voice-cloud` | A second agent server connected to LiveKit Cloud, for WhatsApp. Needs the `LIVEKIT_CLOUD_*` variables |
| `egress` | Call recording into the MinIO bucket `recordings` |
| `knowledge` | `docling-serve`, which converts uploaded documents (about 7 GB on disk). Also set `DOCLING_SERVE_URL=http://docling-serve:5001` in `.env` |
| `mocks` | A fake core-banking server (Mockoon) for trying integrations and refunds; also set the variables listed in `.env.example` |

The agent server **stops at startup** if it could not serve a call: in `VOICE_PIPELINE_MODE=plugins` (the default) it needs `OPENAI_API_KEY`, `DEEPGRAM_API_KEY` and `CARTESIA_API_KEY`; in `inference` mode it needs a LiveKit Cloud pair in `LIVEKIT_INFERENCE_API_KEY` / `_API_SECRET`. Calls are not recorded unless the voice agent enables it.

This Compose file merges the LiveKit server, SIP, and agent guides for **development**: it runs one LiveKit server on shared Redis with a narrow UDP range, no TURN, and no public TLS. Anything reachable from carriers or browsers should follow [`deploy/k8s/README.md`](deploy/k8s/README.md), which wires TURN/TLS, RTC `50000-60000`, SIP RTP `10000-20000`, external IP discovery, and agent drain/scaling.

Run one health ping (prints `pong:local`):

```bash
docker compose exec temporal-worker python -m temporal_worker.health.ping
```

To check that a killed worker recovers the same workflow, start a ping that sleeps in the activity, kill the worker, then start it again:

```bash
docker compose run --rm --no-deps temporal-worker \
  python -m temporal_worker.health.ping --delay-seconds 15 --workflow-id health-ping-chaos
# other shell, while that command is waiting. Kill only the worker
# container. `docker compose kill temporal-worker` also kills the client.
docker kill huzzy-cx-temporal-worker
docker compose start temporal-worker
```

The waiting command should still print `pong:local`. `run` keeps the client out of the worker container.

Without Compose, the API can still run against Postgres and Redis on the host:

```bash
uv sync
cp .env.example .env
uv run python manage.py migrate
uv run python manage.py runserver
```

Install the Git hooks once per checkout. Each commit then runs ruff and pyright, and its message must follow [Conventional Commits](https://www.conventionalcommits.org), such as `fix: keep the call open`. Pyright also reads the voice worker's packages, so install those too:

```bash
uv run pre-commit install
(cd voice_worker && uv sync)
```

CI runs ruff and pyright again on every push to `main` and every pull request.

### Knowledge documents

Uploads and URL imports answer with a `pending` document. Short Celery tasks (`workers/knowledge_tasks.py`) hand the file to `docling-serve`, poll it, save the Markdown and index it.

- **Object storage is required.** The original is stored first and the converter reads it from there; without storage an upload returns 503.
- **URL imports must be public `https`.** The API downloads them through the egress guard, so `docling-serve` never fetches anything.
- **A failed document says why** in `last_error_class`: `DoclingNotConfigured`, `DoclingUnavailable`, `ConversionFailed` (also over 100 pages), `ConversionLost` (the converter restarted), `ConversionTimeout`, `NoExtractableText`, `FetchBlocked`, `FetchFailed`, `FileTooLarge`, `StorageUnavailable` or `KnowledgeSearchNotConfigured` (converted and saved, but search is not set up).
- **Run one `docling-serve` replica.** It keeps tasks in memory. It converts one document at a time here, so large files queue; a 100-page text PDF took 3 to 4 minutes locally.
- The API image has no conversion libraries. Do not add `docling` back to `pyproject.toml`; a test rejects it.

### Database connections

The API uses a psycopg pool (`DB_POOL_MAX_SIZE`, 10 in Compose and Kubernetes, off when unset). Celery keeps persistent connections instead. Keep API replicas x uvicorn workers x pool size, plus Celery and admin sessions, under Postgres `max_connections`. To turn the pool off, set `DB_POOL_MAX_SIZE=0`.

A pooled connection is otherwise held until the request ends. **Before any slow network call, `await release_db_connection()`** (`apps/common/db.py`). Without it, a few slow tool or model calls use up the pool and other requests fail.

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
workers/           Celery tasks (outbox publisher runs from beat)
temporal_worker/   Temporal worker (health ping and post-call)
deploy/            Deployment assets
  livekit/         LiveKit local config (server, shared Redis, webhook)
  lago/            Self-hosted Lago billing stack (own Compose project)
  k8s/             Kustomize base + local/staging/prod overlays
mocks/             Mockoon environment and OpenAPI stub
testkit/           Shared factories, containers, AuthenticatedTestClient
conftest.py        Root fixtures + testcontainers plugin
docs/              Developer docs (Mintlify), published at /docs
voice_worker/      LiveKit agent server (separate deployable)
```
