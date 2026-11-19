# Kora CX — Backend Engineering Standards

Research docs under `../research/` (especially `mvp.md` and `main_features.md`) supersede this file on product intent. This file defines **code structure**.

Async / transaction detail lives in [`docs/architecture.md`](../docs/architecture.md) (`scripts/check_async_conventions.py` enforces the checked rules).

---

## 1. Layering (Murya-style)

Every domain app under `apps/<domain>/` uses:

```text
apps/<domain>/
  models.py | models/
  enums.py                 # optional
  schemas.py | schema/
  repositories/            # ORM access only
  services/                # *Service(BaseService).process()
  usecases/                # optional *UseCase.execute() for multi-step flows
  views/                   # django-ninja Router — thin HTTP
  tests/integration/
  admin.py, apps.py, migrations/
```

**Request flow:** thin Ninja operation → `BaseService.process()` → repository → `@atomic_core` sync domain.

Reference façade: [`apps/campaigns/services/board.py`](../apps/campaigns/services/board.py) (async repo reads + await `@atomic_core` writes).

| Layer | Rules |
| --- | --- |
| **views** | Auth, call one service/use case, map errors via `apps.common.http.kora_http`. **No ORM. No `Schema` classes. No helper bodies.** Prefer `async def`. Keep `request` as the first Ninja param. |
| **schemas** | All Ninja `Schema` / `ModelSchema` live in `apps/<domain>/schemas.py` (or `schema/`). Views only import them. |
| **utils** | Small view helpers (`principal_ids`, response shaping, permission gates) live in `apps/<domain>/utils.py`. Shared HTTP mapping → `apps.common.http`. |
| **services** | Subclass `apps.common.base_service.BaseService`; entrypoint `async def process`. Business rules live here. Take **explicit DTOs / primitives**, not a live `HttpRequest`. |
| **usecases** | Multi-step orchestration with `async def execute`; inject repositories via constructor defaults (test seam). |
| **repositories** | Subclass `apps.common.base_repository.BaseRepository`; module-level singleton (e.g. `user_repository`). Org-scoped helpers belong here. |
| **models** | Persistence + simple invariants. No HTTP, no Celery. |

Shared primitives: `apps.common.base_service`, `base_repository`, `db.atomic_core`, `responses`, `exceptions`, `security`, `outbox`, `tenancy`, `phone`.

Ninja API composition: `config/api.py` mounts routers from `apps.*.views`.

---

## 2. Do's and don'ts (Django apps)

### Do

- **Keep operations thin.** Permission check → call `SomeService(...).process()` → return / map schema. List/detail aggregation belongs in a service + repository, not the view. Put request/response `Schema` classes in `schemas.py`; put tiny helpers in `utils.py`.
- **One transactional boundary — only when needed.** Put multi-row / lock / outbox writes in a short sync function decorated with `@atomic_core`. Await it from the async service. Use `other_core.sync(...)` when one core calls another so they share the transaction. Single `acreate`/`asave` and read-only paths use the async ORM directly — see `apps/common/db.py`.
- **Extract HTTP concerns at the edge.** In the view (or thin `BaseService` wrapper), pull `correlation_id` / IP / UA into a small DTO (e.g. identity `ClientRequestMeta`), then call domain helpers with plain data.
- **Split large modules by concern.** Prefer focused modules (`dialler_lifecycle`, `session_init`, …) plus a thin re-export façade when import stability matters. Match surrounding style; absolute imports across apps.
- **Reuse shared helpers.** Phone normalisation → `apps.common.phone`. Repeated Jev plumbing → `apps.ai_core.decisions.run_jev_decision`. Don't copy-paste normalisation or SDK boilerplate.
- **Keep contracts stable when refactoring.** Same HTTP paths, auth, response shapes, and OpenAPI field names unless a bug fix is explicitly in scope. Prefer move-only splits + thin wrappers.
- **Use explicit Ninja `Schema` / `ModelSchema` fields.** Never silent `__all__` expansions that widen the public contract by accident.
- **Org-scope every query** via repository helpers (`in_organisation`, `for_organisation`, …) and `assert_same_organisation` on cross-record links.

### Don't

- **Don't put ORM in views** (`Model.objects…`, aggregations, joins). That is Feature Envy; move it into a service/repository (see integrations sources + interactions quality/tool lists).
- **Don't thread `HttpRequest` through domain services** so business logic can only run with a live HTTP call. Views keep `request`; services take DTOs.
- **Don't use `@atomic_core` as a sync-ORM hammer.** Not for reads, previews, lists, or a lone create/update. Prefer `await Model.objects.acreate(...)` / repository `acreate`. Keep plain sync helpers (no decorator) only when another core must call them via direct call / former `.sync`.
- **Don't nest `transaction.atomic()` inside `@atomic_core`.** The decorator is already the transaction. Nested atomics break the single-boundary convention and confuse async checks.
- **Don't grow god modules.** If a service file owns lifecycle + audience + engine + metrics (or init + verification + simulation + events), split before adding more.
- **Don't invent a new framework layer** (extra “managers”, “handlers”, parallel DI containers). Stay consistent with `BaseService` / `BaseRepository` / `@atomic_core`.
- **Don't do network I/O inside `@atomic_core`.** No HTTP, provider SDKs, Celery `.delay`, or cache. Record intent in a core → I/O outside → record outcome in a second core (dialler pattern in `docs/architecture.md`).
- **Don't drive-by reformat or rename OpenAPI fields** while splitting files. No unrelated black/isort churn in the same PR as a structural move.
- **Don't bypass repositories** in new code when the app already has them (`voice_agents` control/session path is the model).

---

## 3. Product defaults (agentic CX)

- Specialized **AI agents** are the default execution path; humans escalate and oversee.
- **Outbound campaigns:** humans supply an audience list; AI agents dial (`apps.campaigns` → `VoiceAgentVersion`). Not a human predictive dialler first.
- Hot voice path: LiveKit `AgentSession` in `voice_worker/` (greeting owned by agent `on_enter`; tools via Django `/internal/...` — never worker → tenant secrets).
- Tenant isolation: every cross-record link calls `assert_same_organisation`.
- State changes: `@atomic_core` (+ `select_for_update` where needed) + transactional outbox in the same core.

---

## 4. Testing

- Session testcontainers: Postgres 16.4 + Redis (`testkit/containers.py`), always loaded from root `conftest`.
- Per-app tests under `apps/<domain>/tests/` (`unit`, `integration`, `security`, …).
- Use `testkit.client.AuthenticatedTestAsyncClient` for authenticated API calls.
- Markers: `unit`, `integration`, `contract`, `security`.
- After layering or ingest/transaction changes, run `scripts/check_async_conventions.py` / `tests/test_async_conventions.py`.

---

## 5. Non-goals in structure

- Nested Clean Architecture folders (`presentation/`, `domain/`, `infrastructure/`) — use the Murya layout above.
- Building WhatsApp / full Part 12 compliance / billing in the same PR as layering unless scoped.
- Renames that change OpenAPI field names “for cleanliness” without an explicit API change.
