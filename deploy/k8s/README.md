# Kora CX — Kubernetes (Kustomize)

Self-hosted in-cluster layout mirroring local Compose: data plane, LiveKit (+ SIP + egress), Temporal, Lago, and app process types.

```text
deploy/k8s/
  base/           # shared manifests
  overlays/
    local/        # Kind / Minikube
    staging/
    prod/
```

## Prerequisites

- `kubectl` and a cluster (Kind, Minikube, or managed)
- Ingress controller (`ingressClassName: nginx`)
- Container images built and loadable by the cluster

## Build images

From the API root (`huzzy-cx-api/`):

```bash
# API (uvicorn / celery)
docker build -t kora/api:local .

# Temporal worker
docker build -t kora/temporal-worker:local ./temporal_worker

# Voice worker
docker build -t kora/voice-worker:local ./voice_worker

# Web (Next.js standalone)
docker build -t kora/web:local \
  --build-arg NEXT_PUBLIC_API_BASE_URL=http://localhost:8000 \
  ../huzzy-cx
```

Kind:

```bash
kind load docker-image kora/api:local kora/temporal-worker:local \
  kora/voice-worker:local kora/web:local
```

Staging/prod overlays retag to `ghcr.io/huzzy/kora-*` — adjust `images:` in each overlay.

## Apply order

1. **Render / dry-run**

   ```bash
   kubectl kustomize deploy/k8s/overlays/local | less
   ```

2. **Apply** (creates namespace `kora`, infra, Lago, apps)

   ```bash
   kubectl apply -k deploy/k8s/overlays/local
   ```

3. **Wait for data plane**, then ensure migrate Jobs finished

   ```bash
   kubectl -n kora rollout status statefulset/postgres
   kubectl -n kora wait --for=condition=complete job/api-migrate --timeout=300s
   kubectl -n kora wait --for=condition=complete job/lago-migrate --timeout=300s
   kubectl -n kora wait --for=condition=complete job/minio-buckets --timeout=180s
   kubectl -n kora wait --for=condition=complete job/temporal-search-attributes --timeout=300s
   ```

4. **Apps** come up once Services resolve. Check probes:

   ```bash
   kubectl -n kora port-forward svc/api 8000:8000
   curl -s http://127.0.0.1:8000/healthz
   curl -s http://127.0.0.1:8000/readyz
   ```

Re-running migrate: delete the Job and re-apply (Jobs are immutable).

```bash
kubectl -n kora delete job api-migrate --ignore-not-found
kubectl apply -k deploy/k8s/overlays/local
```

## Port-forward (local without Ingress DNS)

| Service        | Command                                      |
|----------------|----------------------------------------------|
| API            | `kubectl -n kora port-forward svc/api 8000:8000` |
| Web            | `kubectl -n kora port-forward svc/web 3000:3000` |
| Temporal UI    | `kubectl -n kora port-forward svc/temporal-ui 8233:8080` |
| Lago front     | `kubectl -n kora port-forward svc/lago-front 8088:8080` |
| MinIO API      | `kubectl -n kora port-forward svc/minio 9000:9000` |
| RabbitMQ mgmt  | `kubectl -n kora port-forward svc/rabbitmq 15672:15672` |

Add hosts for Ingress: `app.kora.local`, `api.kora.local`, `lago.kora.local` → ingress IP.

## Workloads

| Name | Role |
|------|------|
| `postgres`, `redis`, `rabbitmq`, `minio` | Data plane |
| `temporal`, `temporal-ui`, `temporal-search-attributes` | Workflow plane (Postgres-backed auto-setup, not `start-dev`) |
| `livekit`, `livekit-sip`, `livekit-egress` | Telephony / RTC / recording |
| `lago-*` | Billing (own DB + Redis) |
| `mockoon` | Enterprise HTTP mocks (**local overlay only**; `overlays/local/core-banking.json`) |
| `api`, `celery-worker`, `celery-beat`, `temporal-worker`, `voice-worker`, `voice-worker-cloud`, `web` | App |
| `api-migrate` | Single migrator (`RUN_MIGRATIONS=true`); other pods keep migrations off |

`celery-beat` is always **replicas: 1** (Recreate).

## Networking caveats

Everything below is about exposing the stack beyond `localhost`. Docker Compose is a
development merge of the LiveKit server, SIP, and agent guides: it runs the server
with a narrow UDP range for Docker Desktop, no TURN, and no public TLS. Treat
Compose as dev-only and use this Kustomize tree (or a generated VM deployment)
when the deployment has to be reachable from carriers and browsers.

Reference: [Virtual machines](https://docs.livekit.io/transport/self-hosting/vm/),
[SIP server](https://docs.livekit.io/transport/self-hosting/sip-server/),
[Self-hosted agent deployments](https://docs.livekit.io/deploy/custom/deployments/).

### LiveKit UDP / RTC

The rendered config comes from `livekit-config` with placeholders filled from the
`kora-app` ConfigMap, so each overlay chooses its own media range:

| Key | Base (local) | staging / prod |
|-----|--------------|----------------|
| `LIVEKIT_RTC_PORT_START` / `_END` | `50000` / `50020` | `50000` / `60000` |
| `LIVEKIT_RTC_USE_EXTERNAL_IP` | `false` | `true` |
| `LIVEKIT_RTC_NODE_IP` | empty | empty — set to the LB IP behind NAT |

Browser/media UDP (`50000–60000`) does not work through ClusterIP alone.

- **Local overlay** patches LiveKit with `hostNetwork: true` so RTC binds on the node.
- **Staging/prod**: use MetalLB (or a cloud LB) with `externalTrafficPolicy: Local`
  on `livekit-rtc`, open the UDP range on the node firewall, or run LiveKit with
  `hostNetwork` on dedicated nodes. A Service cannot enumerate that many ports, so
  the LB must forward the range layer-4 or you must pin LiveKit to a node.

TCP signaling: Service `livekit` (`7880`/`7881`) or NodePort `30780`/`30781`.

Staging/prod also add `allow-livekit-rtc-ingress`, which admits untrusted
browsers and carriers on `7880`/`7881` TCP, `3478` UDP, `5349` TCP and
`50000–60000` UDP. The app/telephony-scoped policies above deliberately do not
cover the media edge.

### TURN / TLS

TURN is what lets browser and mobile clients behind restrictive NATs reach the
media plane, and it is not enabled by default. To turn it on:

1. Point a DNS name (for example `turn.kora.example`) at the node / LB.
2. Set `LIVEKIT_TURN_DOMAIN` in the overlay's `kora-app` ConfigMap patch. The
   Deployment then appends a `turn:` block with `tls_port: 5349`,
   `udp_port: 3478`, and `external_tls: true`.
3. Terminate TLS for `5349/tcp` at the LB (or Caddy) and forward plaintext to
   `5349`; forward `3478/udp` unchanged. Clients use the standard ports, so a
   `LoadBalancer` Service or `hostNetwork` is required — the NodePorts
   `30788`/`30789` are only a fallback for internal testing.

LiveKit SDK clients discover the TURN hostname from the server's ICE config, so
no client-side setting is needed once `LIVEKIT_TURN_DOMAIN` resolves publicly.

If you would rather serve TLS directly from LiveKit, mount the cert/key into the
pod and drop `external_tls` in the template.

### SIP / RTP

`livekit-sip` uses **`hostNetwork: true`** so carriers can reach SIP `5060`
(UDP/TCP) and RTP `10000–20000` on the node IP. NodePort cannot substitute for a
wide RTP range. Prefer a dedicated node / DaemonSet for production SIP.

- Overlaid secrets (`overlays/{staging,prod}/secrets.yaml`) run the SIP service
  with `rtp_port: 10000-20000` and `use_external_ip: true`; the local overlay
  keeps `10000-10020` and `use_external_ip: false` because Docker Desktop cannot
  publish the full range.
- Open `5060/udp`, `5060/tcp`, and `10000-20000/udp` on the node firewall (and any
  cloud security group). Narrow the RTP range only if the carrier documents a
  fixed set.
- `LIVEKIT_SIP_URI` must be the publicly routable `sip:<host>:5060` value the
  trunk points at — for Twilio that is the Elastic SIP Trunk origination URI.

### WebSockets

Ingress annotations enable Upgrade for Channels (`/ws/`). Confirm your ingress controller supports the snippet annotation (nginx).

## Telephony: dual plane

Two agent workers register the same agent name (`VOICE_AGENT_NAME`, default `kora-voice-agent`) against different LiveKit deployments:

| Plane | Room path | Worker | LiveKit URL |
|-------|-----------|--------|-------------|
| PSTN / Twilio | Twilio Elastic SIP → `livekit-sip` → `livekit` | `voice-worker` | `LIVEKIT_URL` (`ws://livekit:7880`) |
| WhatsApp | Meta → WhatsApp Connector → LiveKit Cloud rooms | `voice-worker-cloud` | `LIVEKIT_CLOUD_PROJECT_URL` |

Both planes call back to the same Kora API (`/internal/voice`). SIP/Twilio stays on the self-hosted plane — do not point Twilio PSTN at the Cloud worker.

### Cloud credentials

`voice-worker-cloud` and the API read the Cloud project from the `kora-app` Secret:

| Key | Used by |
|-----|---------|
| `LIVEKIT_CLOUD_PROJECT_URL` | Cloud worker `LIVEKIT_URL` |
| `LIVEKIT_CLOUD_API_KEY` | Cloud worker `LIVEKIT_API_KEY`, API webhook verification |
| `LIVEKIT_CLOUD_API_SECRET` | Cloud worker `LIVEKIT_API_SECRET`, API webhook verification |

The project URL sits in the Secret rather than the ConfigMap so the URL and its key pair stay together. Empty values disable the Cloud plane: `whatsapp_connector_configured()` returns false and `telephony_capabilities()` reports `whatsapp_voice_platform: false`.

The `api` Deployment already takes `envFrom` both `kora-app` resources, so it picks these up with no extra wiring.

### Cloud webhooks

In the LiveKit Cloud project settings, set the webhook URL to:

```text
{PUBLIC_WEBHOOK_BASE_URL}/api/v1/webhooks/telephony/livekit-cloud
```

The `livekit-cloud` provider verifies requests with the same Cloud key pair (`apps/telephony/registry.py`). Self-hosted rooms keep posting to `/api/v1/webhooks/telephony/livekit`.

Both workers must be running while WhatsApp is enabled — `telephony_capabilities()` exposes `cloud_worker_required` for that reason.

### Speech / LLM path (independent of LiveKit hosting)

Agent configs store canonical `provider` + `model` + `voice` only. Both worker Deployments share the same speech env (`kora-voice-worker` ConfigMap/Secret — see `configmap-voice-worker.example.yaml`):

| Env | Meaning |
|-----|---------|
| `VOICE_PIPELINE_MODE=plugins` | BYO LiveKit plugins + `OPENAI_API_KEY` / `DEEPGRAM_API_KEY` / … |
| `VOICE_PIPELINE_MODE=inference` | LiveKit Inference (uses LiveKit project credentials) |
| `CUSTOM_ENDPOINTS` | Named OpenAI-compatible / raw-audio endpoints (local models) |

Flip hosting (`LIVEKIT_URL`) or speech mode without republishing agents. Do **not** bind `plugins` to PSTN and `inference` to Cloud — both workers use the same `VOICE_PIPELINE_MODE`.

### Local overlay

`overlays/local` sets `voice-worker-cloud` to `replicas: 0`, mirroring Compose's `voice-cloud` profile. Scale it to 1 and fill the Cloud keys in `overlays/local/kora-app.env` to exercise the WhatsApp plane on Kind/Minikube.

### Worker drain, probes, and scaling

Both voice workers follow the LiveKit agent deployment guide:

- **Drain, don't kill.** `terminationGracePeriodSeconds: 1800` on both Deployments. The agent traps SIGTERM, stops accepting new jobs, and finishes running sessions. `AgentServer.drain_timeout` defaults to one hour, so the pod grace period is what actually bounds a rollout — a rolling update waits as long as the longest active call.
- **Probes.** `python -m voice_worker start` serves the agent status endpoint on `8081` (`GET /`, plus `/worker` for load). The startup probe allows ~2 minutes for model pre-warm; the liveness probe tolerates ~2.5 minutes of failures. The endpoint returns `503` while the worker is not connected to LiveKit, so a long LiveKit outage will eventually restart the pods — raise `failureThreshold` if you would rather keep them idle-but-running. `dev`/`console` mode binds no port, so this only applies to the container image.
- **Scaling.** Prod HPA targets 60% CPU for `voice-worker` (2–6) and `voice-worker-cloud` (2–4), deliberately below the agent's `load_threshold` (0.7) so LiveKit stops dispatching before a process is saturated. Scale-down is stabilised for 10 minutes to avoid dropping workers during a lull.
- **Sizing.** Current requests are 200m CPU / 512Mi with a 2Gi limit, which suits early traffic. The LiveKit guide sizes roughly 4 cores / 8GB per agent host for voice AI, and `NUM_IDLE_PROCESSES` loads the full model stack per pre-warmed process — raise requests and limits together before increasing that value.

## Voice release checks

- Both voice Deployments need the speech keys for their `VOICE_PIPELINE_MODE`; a worker
  that could not serve a call exits at startup (`../research/api/livekit.md`, section 1).
- `VOICE_WORKER_TOKEN` must be random and at least 32 characters with production settings.
- After upgrading, run `python manage.py reprovision_sip_dispatch --dry-run` in an API pod,
  then without `--dry-run`, so existing SIP dispatch rules bring an agent.
- Roll out the API and the voice workers together.

## Secrets

| Overlay | Mechanism |
|---------|-----------|
| `local` | `secretGenerator` from `kora-*.env`, `lago.env`, SIP/egress YAML files |
| `staging` / `prod` | Placeholder `secrets.yaml` — replace with SealedSecrets / ExternalSecrets before real deploy |

Production refuses to start while `DJANGO_SECRET_KEY`, `AUTH_JWT_SECRET`, `VOICE_WORKER_TOKEN`, `TEMPORAL_WORKER_TOKEN` or a set `MCP_*` secret is short, a development default or one of these placeholders. Make each one with `openssl rand -base64 48`.

Examples (not applied by base): `base/apps/secret-app.example.yaml`, `base/lago/secret.example.yaml`.

Generate a Lago RSA key:

```bash
openssl genrsa 2048 | base64 | tr -d '\n'
```

## Health endpoints

API probes (do not use `/admin/login/`):

- `GET /healthz` — liveness
- `GET /readyz` — readiness (DB ping)

## Capacity

Each API pod runs two processes, because one Python process uses at most one CPU core. A process with 100 requests already waiting (`MAX_WAITING_REQUESTS`) answers new ones with 503 and `Retry-After`, except health checks, sign-in, provider webhooks and the voice and workflow workers.

Database connections at the most pods the autoscalers allow. Keep the total under `max_connections` (300 in `base/infra/postgres.yaml`; check the limit of a managed service, or put a pooler in front and set `DB_EXTERNAL_POOLER=true`):

| Who | Sum | Connections |
| --- | --- | --- |
| API requests | 10 pods × 2 processes × `DB_POOL_MAX_SIZE` 5 | 100 |
| Ask Kora conversations | 10 pods × 2 processes × 4 | 80 |
| Celery | 8 pods × 4 | 32 |
| Temporal, migrations, admin and pods being replaced | allowance | 60 |

Turn off JIT on the database (`jit=off`, already set in `base/infra/postgres.yaml`). On a managed service run `ALTER DATABASE kora SET jit = off;` once. Compiling the report queries took three times as long as running them.

## Overlays summary

- **local** — single replicas, mockoon on, development Django settings, LiveKit hostNetwork, insecure Ingress, `voice-worker-cloud` scaled to 0 (enable it manually for WhatsApp), narrow RTC/SIP UDP ranges
- **staging** — 2× api/celery/temporal-worker/web, NetworkPolicies, staging hostnames, LiveKit RTC `50000-60000` + SIP RTP `10000-20000` with `use_external_ip`
- **prod** — 3× api, HPA on api/celery-worker and both voice workers, PDBs, TLS hosts, stricter resources, same widened telephony ranges as staging

## Out of scope

Terraform and CI deploy pipelines.

## Managed services

Each in-cluster backing service can be swapped for a managed one by adding a component to an overlay's `components:` list and setting env values. No code changes are needed:

- `components/managed-postgres`: Neon, RDS, Supabase or Cloud SQL. Set `DATABASE_URL` in the Secret, plus `DB_SSLMODE` and `DB_EXTERNAL_POOLER` as needed.
- `components/managed-redis`: Upstash, ElastiCache or Redis Cloud. Set `REDIS_URL` and `CELERY_RESULT_BACKEND` (use `rediss://` for TLS) in the Secret.
- `components/managed-object-storage`: AWS S3, R2 or Neon. Set `AWS_S3_*`, including `AWS_S3_REGION_NAME` and `AWS_S3_ADDRESSING_STYLE`.
- `components/managed-temporal`: Temporal Cloud. Set `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE`, plus `TEMPORAL_API_KEY` or the mTLS pair. Then run `scripts/temporal_register_search_attributes.sh` once.

Each component's header lists what else depends on the service. Self-hosted Temporal uses Postgres, and self-hosted LiveKit uses Redis. Prod's `postgres` PodDisruptionBudget stays behind, matching no pods. LiveKit Cloud needs no component: set `LIVEKIT_URL` and its keys (see the media-plane section above).
