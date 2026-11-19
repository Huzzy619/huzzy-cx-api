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

See [`.cursor/rules.md`](../.cursor/rules.md) for Murya layout and **do's / don'ts** (thin Ninja → `BaseService` → repository → `@atomic_core`; no ORM in views; no nested `transaction.atomic` inside cores; services take DTOs, not `HttpRequest`). Shared: `apps.common.base_service`, `base_repository`, `db.atomic_core`, `responses`.

## Async conventions

The API runs under ASGI and is async end to end. `scripts/check_async_conventions.py` enforces the rules marked *(checked)*; it runs in CI and in `make lint`.

```mermaid
flowchart LR
    View["async Ninja handler"] --> Svc["async service"]
    Svc -->|"await"| Core["@atomic_core: short sync transaction"]
    Core --> DB[(Postgres)]
    Svc -->|"outside any transaction"| IO["httpx.AsyncClient, aiosmtplib, provider SDKs"]
    Celery["Celery task (sync)"] -->|"async_to_sync"| Svc
```

### Handlers and services

- Ninja handlers are `async def` *(checked)*. Services are `async def` and use the async ORM: `aget`, `afirst`, `acreate`, `asave`, `aupdate`, `acount`, `aexists`, `async for`.
- Lazy foreign-key access raises `SynchronousOnlyOperation` in async code. Load every relation the code or response schema touches with `select_related`/`prefetch_related`, or read the `*_id` column.
- `BaseService` subclasses keep `async def process(self, *args, **kwargs)`, which awaits the async implementation directly.
- Outbound HTTP uses `httpx.AsyncClient`. Blocking HTTP calls and `time.sleep` are banned inside `async def` *(checked)*.

### Transactions: `@atomic_core`

Django has no async transaction API, so a transactional unit of work is a short sync function decorated with `apps.common.db.atomic_core`. Awaiting it runs the whole function in one transaction on the thread-sensitive executor.

**When to use it:** multi-row commits, `select_for_update` then write, state change + outbox/audit together, or `other_core.sync(...)` nesting. **When not to:** read-only queries, previews/lists, or a single `acreate`/`asave` — use the async ORM instead (see docstring on `apps.common.db.atomic_core`).

- `transaction.atomic` and `on_commit` never appear inside an `async def` *(checked)*. Nested sync helpers defined inside one are fine.
- Inside a core, use the plain sync ORM. Lock rows that are read and then written with `select_for_update()`; when the query joins nullable foreign keys, use `select_for_update(of=("self",))`. Lock several rows in sorted primary-key order.
- Write outbox rows in the same core as the state change.
- A core that calls another core uses `other_core.sync(...)`, so both share one transaction. Sync callers outside a transaction (Celery tasks) may also use `.sync(...)`.
- **No network I/O inside a core.** That covers HTTP, provider SDKs (LiveKit, Svix, Temporal, boto3), Celery `.delay`, and cache calls. Split the flow instead: one core records the intent, the network call runs outside any transaction, and a second core records the outcome. The dialler is the reference example:
  1. `_reserve_contact_dial` / `_reserve_callback_dial` lock the contact or callback, run every gate, and stage a `requested` `DialAttempt`. A `requested` attempt blocks redialling and counts against concurrency budgets (`HELD_STATES`).
  2. `adapter.place_call(...)` runs with no transaction open.
  3. `_record_dial_result` locks the attempt and moves it to `dialing`, `failed` or `unknown`. If the worker dies between steps, stale reconciliation moves the orphaned `requested` attempt to `unknown`.

### `sync_to_async`

Only use it for blocking third-party libraries that have no async API, such as boto3, the Svix SDK, pymilvus, Celery broker publishes and password hashing. Pass `thread_sensitive=False` unless the wrapped code touches the ORM. Every use outside `atomic_core` needs an entry in `SYNC_TO_ASYNC_ALLOWED`, keyed by file and wrapped callable *(checked)*. Don't use it to call app code that could itself be async.

### Celery

Tasks stay sync. They call async services through `async_to_sync(service)(...)` and cores through `core.sync(...)`.

### Tests

- Tests are `async def`. The root `conftest.py` runs them through `async_to_sync`, so the async ORM shares the test's connection and `django_db` rollback isolation still applies. Fixtures stay sync and build data with `async_to_sync(Factory.create)(...)`.
- Endpoint tests use `testkit.client.AuthenticatedTestAsyncClient`, which calls Ninja operations directly. Pass `token=` for a ready-made bearer token, or `user_id` and `organisation_id` to mint one. `django.test.Client` is banned in tests except for the plain-Django admin and control-room pages in `tests/test_dcr_panels.py` and `tests/test_backoffice.py` *(checked)*.

## Backoffice

Staff operations live in `backoffice/`, rendered by django-unfold.

- `UNFOLD` in `backoffice/unfold_settings.py` is the sidebar, tabs, and site branding. Model links are gated on `view_<model>`; superuser consoles use `backoffice/permissions.py`.
- The admin index is the operations dashboard (`dashboard_callback`). Domain section dashboards are `/admin/dashboard/<slug>/`, cached for 15 minutes in Redis and rebuilt by POSTing `/admin/dashboard/refresh/`.
- ModelAdmins share `apps/common/admin_base.py` (`BaseAdmin`, status labels, dropdown and range filters). Audit and log models are read-only. Operational row and detail actions (retry, redrive, provision, rediscover) are superuser-only and write a staff audit event.
- The five Django Control Room panels live in `backoffice/control_room/<panel>/` with app labels `dcr_<panel>` unchanged, so their URL namespaces, MCP tools, and permission scopes stay the same. Their pages extend `control_room/base.html` and use Unfold components; `LOAD_DEFAULT_CSS` is off so the old panel CSS does not load.
- Factories are `AsyncFactory` subclasses (`testkit/async_factory.py`): `await Factory.create(...)`.
- The client skips middleware. Test middleware behaviour with `AsyncRequestFactory` unit tests.
