# Kora CX — Backend Engineering Standards

Research docs under `../research/` (especially `mvp.md` and `main_features.md`) supersede this file on product intent. This file defines **code structure**.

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

**Request flow:** `views` → `services` / `usecases` → `repositories` → models.

| Layer | Rules |
| --- | --- |
| **views** | Auth, validation schemas, call one service/use case, map errors. No ORM. Prefer `async def`. |
| **services** | Subclass `apps.common.base_service.BaseService`; entrypoint `async def process`. Business rules live here. |
| **usecases** | Multi-step orchestration with `async def execute`; inject repositories via constructor defaults (test seam). |
| **repositories** | Subclass `apps.common.base_repository.BaseRepository`; module-level singleton (e.g. `user_repository`). |
| **models** | Persistence + simple invariants. No HTTP, no Celery. |

Shared primitives: `apps.common.base_service`, `base_repository`, `responses`, `exceptions`, `security`, `outbox`, `tenancy`.

Ninja API composition: `config/api.py` mounts routers from `apps.*.views`.

---

## 2. Product defaults (agentic CX)

- Specialized **AI agents** are the default execution path; humans escalate and oversee.
- **Outbound campaigns:** humans supply an audience list; AI agents dial (`apps.campaigns` → `VoiceAgentVersion`). Not a human predictive dialler first.
- Hot voice path: LiveKit `AgentSession` (see research). `voice_worker/` LangGraph code is **non-normative** until rewritten.
- Tools always go through Django `/internal/...` tool proxy — never worker → tenant secrets.
- Tenant isolation: every cross-record link calls `assert_same_organisation`.
- State changes: `transaction.atomic` + `select_for_update` + transactional outbox.

---

## 3. Testing

- Session testcontainers: Postgres 16.4 + Redis (`tests/containers.py`), always loaded from root `conftest`.
- Per-app integration tests under `apps/<domain>/tests/integration/`.
- Use `tests.client.AuthenticatedTestClient` for authenticated async/sync API calls.
- Markers: `unit`, `integration`, `contract`, `security`.

---

## 4. Non-goals in structure

- Nested Clean Architecture folders (`presentation/`, `domain/`, `infrastructure/`) — use the Murya layout above.
- Building WhatsApp / full Part 12 compliance / billing in the same PR as layering unless scoped.
