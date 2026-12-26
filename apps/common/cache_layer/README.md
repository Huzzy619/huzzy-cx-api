# Read-model cache layer

Keeps the answers to hot reads in Redis so pages and the phone app load
without waiting on the database. `BaseCacheRepository` is the cache's
counterpart to `BaseRepository`: concrete repositories say what they hold and
how long it stays, and services call them with the database read as the
builder.

```python
members = await members_cache.aget_or_build(build_members, scope_id=org_id)
```

## Files

| File | What it does |
|---|---|
| `base.py` | `BaseCacheRepository`: read-through, leases, early refresh, counters, hashes, sets, sorted sets, pipelines |
| `keys.py` | Key naming (`Scope`, `build_key`, parameter hashing) |
| `backends.py` | `RedisBackend` (raw redis-py) and `DjangoCacheBackend` (auth snapshots) |
| `serializers.py` | JSON through the repository's pydantic `schema`, plus pass-through for Django's cache |
| `invalidation.py` | `invalidates_on`, `notify_changed`, run-now-and-after-commit, purging |
| `metrics.py` | Logfire counters (`cache.lookup`, `cache.refresh`, `cache.error`, …) and the circuit breaker |
| `client.py` | Shared sync and per-event-loop async connection pools |

## Rules

- **Every key has a TTL.** The cache shares Redis with locks, presence and
  throttles, so no eviction policy runs. The API has no way to write without
  a TTL, and `workers.cache_tasks.audit_cache_ttls` logs any key without one
  every hour.
- **No secrets.** Auth snapshots hold ids, roles, scopes and flags. Tokens and
  API keys appear only as their jti or sha256 hash.
- **Fail open.** A Redis error or timeout makes a read a miss and skips the
  write. After 5 errors in a row Redis is skipped for 5 seconds.
  `CACHE_LAYER_ENABLED=false` turns the whole layer off.
- **Tenant-safe keys.** Organisation and user keys always contain the owner's
  id (`cache:v1:org:<id>:…`).

## Keys

`{CACHE_KEY_PREFIX}:v{CACHE_SCHEMA_VERSION}:{scope}[:{owner}]:{domain}[:{ident}][:g{generation}]`

Bump `CACHE_SCHEMA_VERSION` after changing what a cache stores in a way old
entries cannot be read as. Generation counters live at
`…:gen:{scope}:{owner}:{collection}`.

## Invalidation

Each app declares in `apps/<app>/cache/invalidators.py` which model writes
affect which caches:

```python
@invalidates_on(MessagingChannel)
def messaging_channel_changed(channel, *, deleted):
    messaging_channels_cache.invalidate(scope_id=channel.organisation_id)
```

`invalidate()` runs at once and again after the transaction commits. On a
repository with `generation` and no `ident` it bumps the collection's
generation, which retires every list, page and filter variant with one INCR.
`skip_created=True` skips inserts for caches keyed by the row's own id.

`QuerySet.update`, `bulk_create` and `bulk_update` send no signals. Use
`BaseRepository.update_where` / `bulk_update`, call `notify_changed(Model, rows)`,
or call the app's `*_changed(organisation_id)` helper after the write.

## What is cached

| Cache | Key | TTL | Refreshed by |
|---|---|---|---|
| `revoked_token_cache` | `auth:revoked:<jti>` | 60 s ("not revoked"); token life ("revoked") | written straight in on logout; `RevokedAccessToken` |
| `membership_snapshot_cache` | `auth:membership:<id>` | 5 min | membership, user, organisation |
| `service_account_snapshot_cache` | `auth:service-account:<client_id>` | 5 min | `ServiceAccount` |
| `api_key_snapshot_cache` | `auth:api-key:<sha256>` | 5 min | `APIKey`, organisation |
| `plan_code_cache` | `org:<id>:plan-code` | 10 min | `BillingCustomerLink` |
| `billing_read_cache` | `org:<id>:billing:<page>:g…` | 60 s (invoices 120 s) | wallet, ledger, link, payment, payment method, membership, organisation |
| `plan_catalog_cache` | `global:plans:<catalogue hash>` | 1 h | deploys that change `PLAN_CATALOG` |
| `profile_cache` | `user:<id>:profile` | 5 min | user, MFA factor, passkey |
| `user_organisations_cache` | `user:<id>:organisations` | 10 min | membership, organisation |
| `organisation_cache` | `org:<id>:organisation` | 10 min | organisation |
| `members_cache` | `org:<id>:members` | 10 min | membership, user (presence is added live) |
| routing (`contact_centres`, `contact_centre`, `queues`, `centre_channels`) | gen `routing` | 10 min | centre, queue, channel connection |
| `messaging_channels_cache` | `org:<id>:messaging-channels` | 10 min | `MessagingChannel` |
| `trunks_cache`, `whatsapp_connections_cache` | `org:<id>:trunks`, `…:whatsapp-connections` | 10 min | trunk, DID, WhatsApp connection, organisation |
| `voice_agents_cache`, `voice_agent_cache` | gen `voice-agents` | 10 min | agent, version |
| `workflow_definitions_cache`, `workflow_definition_cache` | gen `workflows` | 10 min | definition, version, trigger binding |
| `campaigns_cache`, `campaign_board_cache` | gen `campaigns` | 5 min / 30 s | campaign, audience, contact, dial attempt |
| `template_gallery_cache` | `global:agent-template-gallery` | 1 h | `AgentTemplate`, `AgentTemplateTest` (saved in the admin) |
| integrations (sources, tools, knowledge sources, mock tool names) | gen `integrations` | 10 min (knowledge 60 s) | source, tool, knowledge source, document |
| `analytics_cache` | gen `analytics` | 60 s live, 6 h past ranges | interaction, assignment, quality evaluation |
| `floor_cache` | `org:<id>:floor` | 3 s | every `floor_changed` |

## Adding a cache

1. Add a repository in `apps/<app>/cache/__init__.py` with `domain`, `scope`,
   `schema` (the response schema) and `ttl`, plus `generation` if it is a
   list with variants.
2. In the view or service, wrap the database read:
   `await my_cache.aget_or_build(build, ident, scope_id=org_id)`. The builder
   may return ORM rows; they are validated into `schema`.
3. Register invalidators in `apps/<app>/cache/invalidators.py` for every
   model the response reads, and look for bulk writes to those models.
4. Write a test that changes the data through the service and checks the next
   read is fresh.

## Operations

- `manage.py cache_purge --org <id>` / `--domain <name>` / `--all`
- Hit ratio per domain: the Logfire metric `cache.lookup` grouped by `domain`
  and `outcome`.
- Keys: the dj-redis-panel in the admin, under `cache:v1:*`.
