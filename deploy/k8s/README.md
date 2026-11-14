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
| `api`, `celery-worker`, `celery-beat`, `temporal-worker`, `voice-worker`, `web` | App |
| `api-migrate` | Single migrator (`RUN_MIGRATIONS=true`); other pods keep migrations off |

`celery-beat` is always **replicas: 1** (Recreate).

## Networking caveats

### LiveKit UDP / RTC

Browser/media UDP (`50000–50020`) does not work through ClusterIP alone.

- **Local overlay** patches LiveKit with `hostNetwork: true` so RTC binds on the node.
- **Staging/prod**: use MetalLB (or cloud LB) with `externalTrafficPolicy: Local` on `livekit-rtc`, open the UDP range on the node firewall, or run LiveKit with `hostNetwork` on dedicated nodes.

TCP signaling: Service `livekit` (`7880`/`7881`) or NodePort `30780`/`30781`.

### SIP / RTP

`livekit-sip` uses **`hostNetwork: true`** so carriers can reach SIP `5060` and RTP `10000–10020` on the node IP. NodePort cannot substitute for a wide RTP range. Prefer a dedicated node / DaemonSet for production SIP.

### WebSockets

Ingress annotations enable Upgrade for Channels (`/ws/`). Confirm your ingress controller supports the snippet annotation (nginx).

## Secrets

| Overlay | Mechanism |
|---------|-----------|
| `local` | `secretGenerator` from `kora-*.env`, `lago.env`, SIP/egress YAML files |
| `staging` / `prod` | Placeholder `secrets.yaml` — replace with SealedSecrets / ExternalSecrets before real deploy |

Examples (not applied by base): `base/apps/secret-app.example.yaml`, `base/lago/secret.example.yaml`.

Generate a Lago RSA key:

```bash
openssl genrsa 2048 | base64 | tr -d '\n'
```

## Health endpoints

API probes (do not use `/admin/login/`):

- `GET /healthz` — liveness
- `GET /readyz` — readiness (DB ping)

## Overlays summary

- **local** — single replicas, mockoon on, development Django settings, LiveKit hostNetwork, insecure Ingress
- **staging** — 2× api/celery/temporal-worker/web, NetworkPolicies, staging hostnames
- **prod** — 3× api, HPA on api/celery-worker, PDBs, TLS hosts, stricter resources

## Out of scope

Terraform, CI deploy pipelines, managed Postgres/Redis/Temporal Cloud / LiveKit Cloud cutover (use ExternalName Services later if needed).
