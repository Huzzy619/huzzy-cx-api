## Review outcome

## Critical gaps before a fintech pilot

### P0 — must resolve first

1. **No production authentication**

   [`SessionMembershipAuth`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/organisations/auth.py#L46-L62) explicitly ignores the bearer token and authenticates through the Django session. That is suitable only as a temporary local mechanism; it cannot secure a React enterprise console.

   Implement OIDC/OAuth2 or validated JWTs, short-lived access tokens, refresh/session policy, CSRF posture, tenant selection, revocation, and audit attribution.

2. **Telephony is provider-neutral in design, but only mock in implementation**

   The webhook endpoint hard-rejects any provider except `mock`, and the registry only returns the mock adapter. See [`telephony/api.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/telephony/api.py#L22-L25) and [`telephony/registry.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/telephony/registry.py#L15-L23).

   Select and prove one production path: carrier/SIP provider → LiveKit SIP trunk/dispatch rule → LiveKit room → Kora CX session initialisation. Add signature verification, replay defence, provider event mapping, transfer, disconnect, recording policy, and sandbox contract tests.

3. **LangGraph exists but is not in the live voice path**

   The live `AgentSession` uses LiveKit STT/LLM/TTS directly, built through [`builders/session.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/voice_worker/src/voice_worker/builders/session.py#L27-L51). The runtime creates that session and agent directly; it does not invoke `SupervisorAgentGraph` or adapt it as the session LLM. See [`runtime.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/voice_worker/src/voice_worker/runtime.py#L78-L88).

   The graph code is currently disconnected. Also, both supervisor and RAG graphs instantiate a fresh `InMemorySaver` per invocation, so there is no durable conversational checkpointing despite accepting a thread ID. See [`supervisor_graph.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/voice_worker/src/voice_worker/graph/supervisor_graph.py#L54-L70).

   Make one explicit choice:

   - Use LangGraph as the actual LiveKit LLM adapter; or
   - Invoke LangGraph explicitly for every conversational turn.

   Then use a PostgreSQL-backed checkpointer, a stable `voice_session_id` thread ID, and deterministic graph nodes for authentication, transaction support, human handoff, and safe fallbacks.

4. **Transaction verification is modeled but cannot occur in a real call**

   `mark_authentication_verified()` is a backend service, but there is no identity-verification workflow, tool, or internal endpoint that proves a caller owns the requested customer record. [`mark_authentication_verified`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/voice_agents/services.py#L231-L258) can be called in tests, but not safely completed by the voicebot.

   Do not enable `get_transaction_status` until the voice flow can run the fintech-approved verification process and bind the verified caller to `VoiceSession.verified_customer`.

5. **Human handoff can mislead callers and does not route to an agent**

   The routing service records a request and checks only whether any enabled agent belongs to the queue; it does not use Redis presence, capacity, reservations, assignment records, or actual call transfer. [`request_human_handoff`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/routing/services.py#L37-L101).

   More importantly, the LiveKit tool ignores the returned handoff status and tells the caller to hold before an actual transfer succeeds. [`functions.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/voice_worker/src/voice_worker/builders/tools/functions.py#L130-L148). That conflicts with the PRD’s requirement not to claim a transfer before confirmation.

   Implement queue selection, presence/capacity checks, atomic assignment reservation, agent notification, accept/timeout/retry, actual LiveKit/SIP transfer or bridge, then provider-confirmed completion.

6. **Fintech and knowledge integrations are currently stubs**

   The transaction provider always returns `unknown`; knowledge search always returns no documents. [`voice_agents/providers.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/apps/voice_agents/providers.py#L49-L82). We would be using milvus as our vector store, same was used in the Murya project for the knowledge base and search, we can implement that.

   Build tenant-scoped adapters for the pilot fintech’s transaction API and an approved knowledge repository before evaluating bot quality.

## P1 — required for the original MVP scope

- **Real-time agent operations are absent.** Redis presence helpers exist, but no presence API, WebSocket consumers, dashboard events, assignment flow, or agent accept/reject lifecycle. The ASGI file explicitly says WebSocket routing is still to be added: [`config/asgi.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/config/asgi.py#L1-L13).
- **Post-call AI is unimplemented.** The summary task is intentionally a no-op: [`workers/ai_tasks.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/workers/ai_tasks.py#L1-L21).
- **Recordings, transcripts, retention, review and quality management are not implemented.** The schemas mention disclosures and configuration, but there is no media storage model, transcript processing, consent/retention enforcement, QA scorecard, or supervisor review workflow.
- **Managed deployment is not implemented.** No container definitions, CI workflow, infrastructure-as-code, health/readiness plan, secret-manager integration, deployment manifests, worker autoscaling, or operational runbooks are in the repository. Implement this using docker, docker compose, github actions. 

- **Outbox recovery is incomplete.** Failed publications move directly to `FAILED`; there is no retry/backoff/re-drive policy, periodic publisher scheduling, or alerting. See [`workers/outbox_tasks.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/workers/outbox_tasks.py#L20-L79).
- **Internal worker authentication is a shared static token.** This is documented as a placeholder. Replace it with workload identity or short-lived signed service credentials, and bind worker requests to the assigned LiveKit job/session.

## P2 — product and architecture completion

- Queue configuration APIs, agent APIs, reporting, interaction list/search, callback workflows, and operational metrics endpoints.
- Workflow engine and versioned deterministic flow builder from the original PRD.
- Customer CRM linking and controlled integration credential model.
- Object storage for recordings and signed-access enforcement.
- AI evaluation datasets, regression tests by Nigerian English/accent, latency/cost monitoring, and transcript quality review.
- Multi-country country/routing/compliance configuration.
- Workforce management, QA coaching, omnichannel messaging, and advanced analytics.

## LangGraph-specific assessment

The repository contains useful early graph work—supervisor, RAG, intent classification, retrieval, and summarisation—but it is currently experimental rather than production-integrated.

Two immediate graph issues:

- `set_knowledge_search()` is defined, but no runtime code registers the Kora API search function. Retrieval therefore returns an empty list by default. [`retriever.py`](https://github.com/Huzzy619/huzzy-cx-api/blob/5cf525c089c14f2a311ed8b5920118dbdfaca237/voice_worker/src/voice_worker/graph/nodes/retriever.py#L21-L54)
- The graph only classifies `general_chat` and `knowledge_base_inquiry`; it does not model fintech transaction requests, verification state, escalation, tool result state, policy rejection, or safe recovery.

Recommended target graph:

```text
caller turn
  → intent / safety decision
  → FAQ ───────────────→ approved knowledge → spoken answer
  → transaction request → identity verification → Django fintech tool → answer / escalation
  → human request ─────→ routing reservation → confirmed handoff / fallback
  → unsupported / low confidence ───────────→ safe human handoff
```

Django must remain the source of truth for identity, tenant access, queue availability, transaction state, and tool authorisation.


## Recommended implementation order

1. Choose and prove the production SIP/carrier + LiveKit inbound-call path.
2. Replace placeholder user and worker authentication.
3. Wire LangGraph into the actual LiveKit call loop with persistent session state.
4. Implement fintech identity verification and one real read-only transaction-status integration.
5. Build real queue routing, presence, reservation, agent acceptance, and confirmed LiveKit/SIP handoff.
6. Build the React agent/supervisor console and WebSocket updates.
7. Add recording/transcript consent, retention, post-call summaries, and evaluation.
8. Add managed deployment, CI, observability, runbooks, backups, and load/failure tests.
