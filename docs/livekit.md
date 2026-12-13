# LiveKit: how voice works in Kora CX

Updated 26 November 2026. LiveKit behaviour was checked against LiveKit's documentation on that date and against `livekit-agents` 1.9.0. [Section 12](#12-what-has-and-has-not-been-verified) says what has run for real and what has only been tested with LiveKit's API faked.

**Contents**

1. [Before the first call](#1-before-the-first-call)
2. [The pieces](#2-the-pieces)
3. [How the system switches](#3-how-the-system-switches)
4. [Models: your keys or LiveKit Inference](#4-models-your-keys-or-livekit-inference)
5. [How agents are dispatched](#5-how-agents-are-dispatched)
6. [Call flows](#6-call-flows)
7. [Inside an agent job](#7-inside-an-agent-job)
8. [Credentials and trust](#8-credentials-and-trust)
9. [Configuration reference](#9-configuration-reference)
10. [Running and deploying](#10-running-and-deploying)
11. [Limits and what is not built](#11-limits-and-what-is-not-built)
12. [What has and has not been verified](#12-what-has-and-has-not-been-verified)

---

## 1. Before the first call

The voice worker checks its configuration when it starts and **exits with the reason** if it could not serve a call:

| Mode | It needs |
| --- | --- |
| `VOICE_PIPELINE_MODE=plugins` (default) | `OPENAI_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY` (the platform default LLM, speech-to-text and voice) |
| `VOICE_PIPELINE_MODE=inference` | `LIVEKIT_INFERENCE_API_KEY` and `_API_SECRET` from a LiveKit Cloud project, unless `LIVEKIT_URL` is itself a `*.livekit.cloud` project |

At startup it logs two lines, without secrets:

```
voice worker build: git=<sha> source=<hash of the source in the image>
voice worker: mode=plugins turn_detector=v1-mini interruption=vad noise_cancellation=unavailable
```

The `source` hash tells you whether the running image matches your checkout. The worker's source is not bind-mounted, so rebuild after changing it:

```bash
docker compose --profile voice up -d --build voice-worker
```

**If you have SIP trunks created before this release**, run `python manage.py reprovision_sip_dispatch --dry-run`, then without `--dry-run`. Older dispatch rules bring no agent.

---

## 2. The pieces

```mermaid
flowchart LR
  subgraph Clients
    BR[Browser: test call, desk, listen-in]
    PSTN[Carrier / Twilio / softphone]
    WA[Meta WhatsApp]
  end
  subgraph SelfHosted[Self-hosted media plane]
    LK[livekit-server]
    SIP[livekit-sip]
    EG[livekit-egress]
  end
  subgraph Cloud[LiveKit Cloud]
    LKC[Cloud project: rooms + WhatsApp Connector]
    INF[Inference gateway]
  end
  API[Django API]
  W1[voice-worker]
  W2[voice-worker-cloud]
  OBJ[(S3 / MinIO)]
  PROV[Model providers]

  BR <--> LK
  PSTN <--> SIP <--> LK
  WA -- webhook --> API
  API -- server API --> LK
  API -- server API --> LKC
  LK -- webhooks --> API
  W1 <--> LK
  W2 <--> LKC
  W1 -- internal voice API --> API
  W2 -- internal voice API --> API
  W1 --> PROV
  W1 -. only with Cloud credentials .-> INF
  EG --> OBJ
```

| Piece | Role |
| --- | --- |
| **API** (`apps/telephony`, `apps/voice_agents`, `apps/routing`) | Provisions SIP, creates dispatches, mints browser tokens, receives webhooks, runs every tool, owns the business rules |
| **Voice worker** (`voice_worker/`) | LiveKit agent server (`livekit-agents` 1.9.0, Python 3.12). Joins rooms and runs the conversation. No database |
| `livekit-server`, `livekit-sip`, `livekit-egress`, Redis | Self-hosted media, phone and recording |
| LiveKit Cloud | Needed for WhatsApp (Connectors are Cloud only), enhanced noise cancellation and agent simulations. Optional for models |

The worker image is built from `voice_worker/uv.lock` with `uv sync --locked` and runs as a non-root user.

---

## 3. How the system switches

There is no single "self-hosted or Cloud" switch. Three things are separate:

| Question | Decided by |
| --- | --- |
| Which LiveKit server holds this call? | The **media plane** stored on the voice session |
| Do speech and LLM calls use your keys or LiveKit Inference? | `VOICE_PIPELINE_MODE` on each worker |
| Which hosted audio features may a worker use? | What the worker is connected to and which credentials it has ([4.3](#43-what-cloud-credentials-change)) |

### 3.1 Media plane

Every `VoiceSession` has `media_plane`: `self_hosted` (browser tests, SIP, outbound) or `cloud` (WhatsApp). Everything done to a call later asks `apps/telephony/services/media_plane.py` for that session's server, public URL, key pair and recording storage: desk tokens, listen-in, removing the agent, hang-up and recording. There is no development-key fallback; a plane without credentials returns an error and leaves a desk offer open.

| Plane | Server settings | Recording storage |
| --- | --- | --- |
| `self_hosted` | `LIVEKIT_URL`, `LIVEKIT_PUBLIC_URL`, `LIVEKIT_API_KEY/SECRET` | `AWS_S3_ENDPOINT_URL` |
| `cloud` | `LIVEKIT_CLOUD_PROJECT_URL`, `LIVEKIT_CLOUD_API_KEY/SECRET` | `RECORDINGS_CLOUD_S3_ENDPOINT`. Empty means Cloud calls are not recorded, with the reason logged |

A worker connects to one server. To serve both planes, run `voice-worker` and `voice-worker-cloud`. Both register the same `VOICE_AGENT_NAME` and cannot take each other's jobs.

### 3.2 Moving the main plane to LiveKit Cloud

The "self-hosted" plane means "the one in `LIVEKIT_*`". To point it at a Cloud project: set `LIVEKIT_URL_DOCKER` (Compose) or `LIVEKIT_URL` (elsewhere), `LIVEKIT_API_KEY/SECRET` and `LIVEKIT_PUBLIC_URL`; add the webhook `https://<api>/api/v1/webhooks/telephony/livekit` in the Cloud project; set `LIVEKIT_SIP_URI`; recreate trunks (their IDs belong to the old server); and give recording storage Cloud can reach. LiveKit must enable `allowed_addresses` for a Cloud project before it is enforced. This move has not been tried.

---

## 4. Models: your keys or LiveKit Inference

### 4.1 The switch

`VOICE_PIPELINE_MODE` on the worker is the only switch: `plugins` (your provider keys) or `inference` (LiveKit Inference). Aliases `plugin`/`byo` and `livekit_inference`/`lk_inference` work. **Anything else stops the worker.** Change it and recreate the worker. Having a key never changes the mode.

```mermaid
flowchart TD
  A[One layer of an agent: LLM, STT or TTS] --> B{custom_openai?}
  B -- yes --> C[Worker's CUSTOM_ENDPOINTS entry, in either mode]
  B -- no --> D{VOICE_PIPELINE_MODE}
  D -- plugins --> E[Provider plugin with the worker's key]
  D -- inference --> F[LiveKit Inference with Cloud credentials]
```

The agent's settings choose **provider and model** per layer; never keys or the mode. Keys are platform-wide on the worker (no per-tenant keys). Defaults: `openai/gpt-6-sol`, `deepgram/nova-3`, `cartesia/sonic-3.6`. Other providers: Anthropic (LLM, plugins mode), OpenAI (STT, TTS), ElevenLabs (TTS, plugins mode). The catalog (`provider_catalog.py`) lists only models that work today, with the language codes and options each accepts; publish refuses a language the chosen STT or TTS model does not list. When a non-default provider is chosen, the platform default is its fallback.

### 4.2 Inference credentials

The SDK uses `LIVEKIT_INFERENCE_API_KEY` / `_API_SECRET` when set, otherwise `LIVEKIT_API_KEY/SECRET`. A self-hosted `devkey` is not a Cloud credential, so a self-hosted worker needs the inference pair. Compose and Kubernetes pass the three `LIVEKIT_INFERENCE_*` variables through; blank ones are removed at startup (the SDK would otherwise use an empty key instead of falling back).

### 4.3 What Cloud credentials change

| Feature | With no Cloud credentials (self-hosted default) | With the inference pair, or on Cloud transport |
| --- | --- | --- |
| Turn detection | `inference.TurnDetector(version="v1-mini")`, runs locally inside the SDK | `v1`, hosted |
| Interruption handling | `vad` | `adaptive`, hosted |
| Answering-machine detection | The agent's own LLM and transcripts | LiveKit's default models |
| Noise cancellation | Unavailable, or ai-coustics with `AI_COUSTICS_API_KEY` | Only if the agent turns it on. On **Cloud transport** (`*.livekit.cloud`): Krisp, the telephony model for SIP callers. Self-hosted: ai-coustics Voice Focus S with your own licence key (billed by ai-coustics); without a key each such call logs that denoising is off |

> **Setting the inference pair turns on the hosted turn detector and adaptive interruption in `plugins` mode too**, and LiveKit meters them for self-hosted agents. Leave the pair blank to keep a self-hosted worker free of LiveKit Cloud.

`v1-mini` needs about 310–340 MB per loaded copy. On Linux the agent server loads it once and shares it with job processes.

### 4.4 Custom endpoints

```bash
CUSTOM_ENDPOINTS='{"my-llm":{"kind":"llm","base_url":"https://llm.example/v1","api_key":"…","default_model":"local"},
                   "yoruba-asr":{"kind":"stt","base_url":"https://stt.example","transport":"raw_audio"}}'
```

- Bad JSON or a missing `base_url` stops the worker.
- An endpoint without `api_key` is sent the word `unused`, never another provider's key.
- **No third-party fallback.** If the endpoint fails, the call does not move your data to OpenAI, Deepgram or Cartesia, unless the entry sets `"allow_platform_fallback": true`.
- Give the API the IDs (not the URLs or keys) in `VOICE_CUSTOM_ENDPOINT_IDS`. Publishing an agent that names any other ID fails.

### 4.5 AI outside the worker

Chat test, prompt refine and call summaries use `AI_MODEL` in the API. Live handoff triage uses TypeSafe (`TYPESAFE_API_KEY`). A chat test says nothing about the voice pipeline. If the model does not answer, chat test returns an error; there is no canned reply.

---

## 5. How agents are dispatched

The worker registers with an `agent_name`, so LiveKit dispatches it only when asked (explicit dispatch, which LiveKit recommends).

| Call | Who asks | How |
| --- | --- | --- |
| Inbound SIP | **The SIP dispatch rule itself** | `room_config.agents` on the rule; static metadata `{"source":"sip_rule","channel":"voice"}` |
| Browser test | API | `create_dispatch` before the browser joins |
| Outbound | API (dialler) | `create_dispatch` with the number and outbound trunk |
| WhatsApp | API | `agents` on `AcceptWhatsAppCall` (Cloud) |

API-created dispatches retry up to three times, only when the server cannot have received the request (connection refused or `unavailable`), so a retry cannot put two agents on a call. `VOICE_AGENT_NAME` must match on the API and every worker.

The tenant is always decided by the API: from the provider connection, from the dialled number and its trunk (SIP), or from the dial attempt (outbound). Never from an organisation ID in metadata.

---

## 6. Call flows

### 6.1 Inbound SIP

```mermaid
sequenceDiagram
  participant S as livekit-sip
  participant L as livekit-server
  participant W as voice-worker
  participant A as API
  S->>L: caller joins room call-…
  L->>W: job (from the dispatch rule)
  L-->>A: webhook participant_joined
  W->>W: read sip.callID, trunk and dialled number
  W->>A: sessions/initialize (sip block)
  Note over A: webhook and worker run the same idempotent open-call.<br/>Whichever is first runs the workflow and room metadata once.
  A-->>W: tenant, agent config, tools
  W->>L: speak and listen
  L-->>A: participant_left / room_finished
  W->>A: report, then end
```

The call is answered **even if the webhook is late or never arrives**. Inbound trunks must have allowed addresses or a username **and** password; otherwise provisioning is refused. "Connect Twilio" allows only Twilio's published signalling ranges (`TWILIO_SIP_SIGNALLING_CIDRS`), because Twilio sends no SIP credentials inbound.

### 6.2 Outbound

1. The dialler applies consent, contact-hour and attempt rules, then dispatches an agent into room `out-<attempt id>`. A number needs an outbound trunk ("Connect Twilio" creates one).
2. The worker opens the session, starts, and dials with `create_sip_participant(wait_until_answered=True)`.
3. It reports `answered`, `busy` (486, 600, 603), `no_answer` (408, 480, 487) or `failed`. The attempt closes once; later reports change nothing.
4. The person who answers speaks first. Recording and any disclosure start after the answer.
5. With **voicemail detection** on, LiveKit's `AMD` starts before dialling. A voicemail gets a short message and the call ends.

The webhook ignores the SIP participant of an `out-` room, so a dialled number is not mistaken for an inbound caller. Cancelling deletes the room. WhatsApp outbound is not built.

### 6.3 Browser test call

Designer → API creates a dispatch on the self-hosted plane and returns a browser token (lifetime `LIVEKIT_ROOM_TOKEN_TTL_SECONDS`, one hour). No credits are charged.

### 6.4 Handoff to a human

Started by the model (`request_human_handoff`) or by triage on a final transcript (confidence ≥ 0.7). A human is reserved first; only then is the agent's handoff message spoken. If the agent has a transfer number, a SIP REFER is tried.

**Accept:** the API checks the plane's credentials, accepts the offer, **marks the voice session as handed off**, mints a token for the same room, and removes only participants of kind `AGENT`. Callers, supervisors and recorders stay. If removal fails, the desk is told.

After a handoff, **the agent leaving is not the call ending**: the worker's end report stores its transcript and changes nothing else. When the caller hangs up, the interaction moves to **After call** (`wrap_up`); the human's wrap-up completes it. Confirming wrap-up while the caller is still connected hangs up. A call that is never wrapped up stays in After call.

### 6.5 Hanging up

Leaving a room does not disconnect a phone caller, so every ending deletes the room: the maximum length, the silence limit, and `end_interaction` (LiveKit's `EndCallTool(delete_room=True)`). On **WhatsApp** the worker asks the API, which disconnects Meta's leg as `BUSINESS_INITIATED` with the tenant's token, then deletes the room. When Meta reports the user hung up, the API calls `DisconnectWhatsAppCall` as `USER_INITIATED`.

### 6.6 Recording

**Nothing is recorded unless the agent enables it.** The platform checks this wherever recording starts:

| Agent setting | Records |
| --- | --- |
| `recording_required` ("Record every call from the start") | Yes, from the start (after the answer on outbound) |
| `recording_disclosure` with `read_recording_disclosure` | Yes; the disclosure is read |
| `simulation_recording` | Test calls only |
| none | No |

With `recording_required` and a disclosure both set, recording starts just before the disclosure is read. Egress writes `recordings/<interaction id>.ogg`. The API sends the storage keys in the egress request, so the media plane receives them.

### 6.7 WhatsApp (LiveKit Cloud)

Meta's `connect` webhook must carry a valid signature: **without `META_APP_SECRET` every webhook is refused.** The API holds credits, accepts the call on Cloud with the agent dispatch, and settles on `terminate`. Business-initiated calls are ignored.

---

## 7. Inside an agent job

| Behaviour | Setting | Detail |
| --- | --- | --- |
| Response delay and interruption length | `speech_config.responsiveness`, `interruption_sensitivity` | 1.0–0.2 s and 0.8–0.2 s |
| First turn | `welcome_config` | The agent speaks first only if `user_speak_first` is false. Never on outbound |
| Silence | `silence_reminder_interval`, `end_call_after_silence` | After each interval of silence the agent asks whether the caller is there. With a limit, it repeats until the limit, then hangs up. Without one, it asks twice and stays on. Paused once a human is reserved. With neither, LiveKit's away timer is off |
| Maximum length | `max_call_seconds` (600) | Hangs up |
| Voicemail detection | `call_config.voice_mail_detection` | Outbound only |
| Handoff line | `escalation_config.handoff_message` | Used by both triage and the tool |

**Tools.** Only allow-listed tools are registered, and the API re-checks every call (allow-list, identity verification, tenant, idempotency). Integration tools are registered with their own JSON schema and description (`raw_schema`); one the API did not describe is not offered. Keypad digits during a call are submitted as identity verification and not sent to the model.

**Graded simulations.** The Designer exports one `scenarios.yaml` per agent for LiveKit's CLI. Each scenario carries `userdata.kora.voice_agent_id`, which is how the worker knows which agent to load. See `voice_worker/scenarios.example.yaml`. Simulations run on a LiveKit Cloud project. There is no in-app runner.

**Stuck sessions.** Every five minutes, sessions still `initializing` after ten minutes whose room no longer exists are marked `failed`. If LiveKit cannot be reached, nothing is changed.

---

## 8. Credentials and trust

| Credential | Where | Reach |
| --- | --- | --- |
| `LIVEKIT_API_KEY/SECRET` | API, worker, SIP, egress, server | The self-hosted plane |
| `LIVEKIT_CLOUD_*` | API, cloud worker | The Cloud plane |
| `VOICE_WORKER_TOKEN` (shared) | API and workers | **Only** `sessions/initialize` and `credentials` |
| Session token | Worker, per job | Only its own session, and integration tools only on its own interaction. Lives `max(900 s, max call + 300 s)` |
| `TEMPORAL_WORKER_TOKEN` | Temporal worker | Its own internal routes, including the tool proxy for chat |
| Browser room token | Browser | One room. Listen-in is hidden and subscribe-only |

With production settings, the API refuses to start if `VOICE_WORKER_TOKEN` is the development default or shorter than 32 characters.

**Remaining risk:** whoever holds the shared token can still start a session for any provider connection and then ask for that session's token. Treat it like a master key to voice; keep it only on workers. Browser tokens are not revoked when a call ends; they expire.

---

## 9. Configuration reference

### API

| Variable | Default | Purpose |
| --- | --- | --- |
| `LIVEKIT_URL` | empty (Compose `ws://livekit:7880`, override with `LIVEKIT_URL_DOCKER`) | Server API |
| `LIVEKIT_PUBLIC_URL` | `ws://127.0.0.1:7880` | What browsers connect to |
| `LIVEKIT_API_KEY` / `_SECRET` | empty (Compose dev pair) | Must match `livekit.yaml`; server 1.13+ needs 32+ character secrets |
| `LIVEKIT_SIP_URI` | empty | Given to carriers |
| `VOICE_AGENT_NAME` | `kora-voice-agent` | Dispatch name |
| `LIVEKIT_ROOM_TOKEN_TTL_SECONDS` | 3600 | Browser join tokens |
| `LIVEKIT_CLOUD_PROJECT_URL` / `_API_KEY` / `_API_SECRET` | empty | Cloud plane |
| `RECORDINGS_BUCKET`, `AWS_*` | `recordings` | Recording storage |
| `RECORDINGS_CLOUD_S3_ENDPOINT` | empty | Storage LiveKit Cloud can reach |
| `TELEPHONY_PROVIDER` | `livekit` | Default webhook adapter |
| `TWILIO_SIP_SIGNALLING_CIDRS` | Twilio's eight published ranges | Allowed on Twilio inbound trunks. Check [Twilio's list](https://www.twilio.com/docs/sip-trunking/ip-addresses) when it changes |
| `VOICE_WORKER_TOKEN` | development value | Override everywhere real |
| `VOICE_WORKER_TOKEN_TTL_SECONDS` | 900 | Minimum session token lifetime |
| `VOICE_CUSTOM_ENDPOINT_IDS` | empty | IDs of the workers' custom endpoints |
| `META_APP_SECRET` | empty | Required for WhatsApp webhooks |

Removed: `LIVEKIT_HOST`, `TELEPHONY_WEBHOOK_SECRET`, `CLOUD_SIMULATIONS_PLATFORM_ENABLED`, `CLOUD_SIM_CREDITS_PER_*`, `LIVEKIT_CLOUD_PROJECT_ID`, `LIVEKIT_CLOUD_URL`.

### Worker

| Variable | Purpose |
| --- | --- |
| `KORA_API_BASE_URL`, `VOICE_WORKER_TOKEN` | Control plane |
| `LIVEKIT_URL` / `_API_KEY` / `_API_SECRET` | Server to register with |
| `LIVEKIT_INFERENCE_URL` / `_API_KEY` / `_API_SECRET` | Cloud credentials for Inference and hosted models |
| `VOICE_PIPELINE_MODE` | `plugins` or `inference` |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`, `ELEVEN_API_KEY` | Plugin keys |
| `CUSTOM_ENDPOINTS` (and legacy `CUSTOM_LLM_*`, `CUSTOM_SPEECH_ENDPOINTS`) | Custom endpoints |
| `VOICE_AGENT_NAME`, `NUM_IDLE_PROCESSES`, `TOOL_TIMEOUT_SECONDS` | Dispatch name, pre-warmed jobs, API timeout |

The API and the worker share one `.env`, at the repository root. Under Compose the worker has no `env_file`: only variables listed in `docker-compose.yml` reach it, and `NUM_IDLE_PROCESSES` is set there as `VOICE_NUM_IDLE_PROCESSES`.

To run the worker on the host, start it from the repository root:

```bash
uv run --project voice_worker --env-file .env python -m voice_worker dev
```

Keep `--env-file`: the LiveKit SDK reads `LIVEKIT_URL` and its keys from the process environment.

Automated tests never place calls or use provider credit: both suites ignore the credentials in `.env` and refuse outbound connections. Only a worker you start yourself, and `lk agent simulate`, use real services.

---

## 10. Running and deploying

| Command | Starts |
| --- | --- |
| `docker compose up -d` | API, data services, `livekit`, `livekit-sip` |
| `docker compose --profile voice up -d --build` | Plus the agent server |
| `docker compose --profile egress up -d` | Plus recording |
| `docker compose --profile voice-cloud up -d --build` | Plus the Cloud agent server |

Ports: 7880/7881 TCP and 50000–50020 UDP (LiveKit); 5060 and 10000–10020 UDP (SIP). No TURN or TLS locally. To test a phone call without a carrier, see `research/linphone-livekit-local-call.md` and `scripts/dev_linphone_registrar.py`.

**Local SIP from the host (Linphone).** A softphone on the Mac signals through the registrar on `127.0.0.1:5062`, so its SDP offers `127.0.0.1`. livekit-sip runs in a container and would send the agent's audio to its own loopback; `symmetric_rtp: true` in its config (`SIP_CONFIG_BODY` in `docker-compose.yml`, and the local k8s overlay) sends it back to where the caller's RTP really comes from. The registrar also listens on `5070` for LiveKit's outbound INVITEs (the local outbound trunk points at `host.docker.internal:5070`) and relays them to the registered Linphone. `scripts/dev_sip_media_probe.py` checks both directions without a softphone: `call <DID>` counts the RTP the agent sends back, and `answer --wait` answers a campaign test-call.

**A silent call:** check the worker log for the startup lines and `registered worker`; that the dispatch rule has an agent (run the re-provision command); `VoiceSession.hook_error`; the worker log for `received job`; then model authentication errors.

**Kubernetes** (`deploy/k8s/`): both workers load the `kora-voice-worker` ConfigMap and Secret; SIP uses `hostNetwork`; workers drain for up to 1800 s; probes use port 8081. Allow memory for `v1-mini` (section 4.3).

---

## 11. Limits and what is not built

- Warm transfer between people, whisper and barge-in are not built.
- WhatsApp outbound is not built.
- Per-tenant provider keys are not built.
- Graded simulations run only from LiveKit's CLI on a Cloud project.
- Automatic quality grading and deep call extraction are not built. Those post-call stages record "skipped" and write nothing.
- Overflow is recorded and a message spoken; no callback is dialled and no SMS sent.
- Triage runs only with a TypeSafe key; without one every turn continues with the agent.
- A handed-off call stays in After call until someone wraps it up.

---

## 12. What has and has not been verified

Run on 27 November 2026 against the Compose stack (`livekit-server` 1.13.11, `livekit-sip`, `livekit-egress`, MinIO) with the rebuilt images.

**How:** the speech keys for the platform defaults were not available, so a temporary worker was started with placeholder Deepgram and Cartesia values, and the test agents used OpenAI for the model, speech-to-text and voice. The caller was a script that joined over LiveKit and played synthesised speech. **The default Deepgram and Cartesia path has not been run**, and no person has tested with a real microphone.

| Verified on real calls | Result |
| --- | --- |
| Browser-style call: greeting, spoken question, reply, transcript | Passed |
| Handoff: spoken request, desk offer, accept | Only the agent left; caller and human heard each other; interaction stayed in progress |
| Caller leaves after handoff, then wrap-up | After call, then completed exactly once |
| Silence limit, 30 s maximum length, goodbye tool | Server deleted the room and disconnected the caller |
| Recording off by default; `recording_required`; test-call recording | No file by default; audio files stored in MinIO otherwise |
| SIP call through `livekit-sip` (loopback): outbound dial and inbound rule dispatch | One agent on each side, one interaction each, attempt completed |
| Dial to a trunk that does not allow the address; unknown number | Attempt failed (SIP 404), no inbound call created |
| `inference` without Cloud credentials; misspelt mode | Worker refused to start |
| Self-hosted call with the inference URL pointed at a listener | No request was made to it |
| `reprovision_sip_dispatch` on existing trunks | All nine active rules gained the agent |

**Tested only with LiveKit's or a provider's API faked:** anything on LiveKit Cloud (WhatsApp, noise cancellation, hosted turn and interruption models, Inference calls, Cloud recording, simulations), real carriers and Twilio, busy and no-answer SIP results, answering-machine detection, SIP REFER transfer, custom endpoints against a live server, and a SIP call with the webhook withheld (covered by tests, not by switching the webhook off).

The real calls found three defects the tests had missed, now fixed: no speech-to-text fallback with a non-streaming provider; the accept response dropping `assistant_removed`; and, older than this work, **transcripts never being saved** because the session report nests turns under `chat_history.items`.

**Console in a browser (headed Cypress, full suite):** 112 of 112 passed on the final run. Earlier runs exposed two more product defects, now fixed: the Designer's chat test rejected models stored as `provider/model` (the canned reply had hidden it), and the voice agent page could be edited and saved before the agent had loaded, so a save could replace its settings with defaults. The suite does not place a real voice call.

**Automated suites:** see the results at the end of this section. The browser run above predates the lint, tracing and code-review fixes and was not repeated.

**The 17 API failures that used to remain** are fixed. Fourteen were messaging tests written before plan limits (one of them also hid a real bug: a redelivered WhatsApp message caused a server error), two failed because the test suite was sending real email through MailerSend and the account had reached its daily quota, and one used an event id that was not a UUID. Test settings now keep every message local and blank outbound credentials.

**"Failed to detach context" in API logs** was caused by clients disconnecting mid-request: `opentelemetry-instrumentation-django` (0.66b2, the latest release) never closes the span of a cancelled request. `config/tracing_fixes.py` closes it; remove that file once upstream does. In a probe of 60 dropped connections the errors went from 40 to none.

### Code review (27 November 2026)

A review of the uncommitted work found 11 defects. Ten are fixed, each reproduced by a test first:

| Defect | Fix |
| --- | --- |
| An answered outbound call could not be handed to a person and wrapped up, and held its dialling slot | `active` may move to `queued`; a completed interaction closes its dial attempt |
| A dial report arriving before the dialler's own result, or after an unknown dispatch, was lost | Matched by call id; accepted while the attempt is requested, dialling or unknown |
| A workflow that failed to start cost the caller their agent and was never retried | The call continues, the error is recorded and another report may retry |
| The post-call draft ignored the disposition chosen during after-call work | The draft is redone when the disposition differs |
| With voicemail detection, a full mailbox counted as answered | The outcome is reported after the verdict; a message left still counts as answered |
| A failed WhatsApp hang-up could leave the caller with no agent | Retried, then the room is deleted; the failure is recorded on the session |
| If removing the assistant failed, it could later end the person's call | The assistant leaves when the desk agent joins, and the platform refuses its hang-up |
| Workflow-bound numbers and messaging channels raised `SynchronousOnlyOperation` | The binding is resolved off the event loop |
| WhatsApp setup could erase the recording's egress id | Only `hook_error` is written |
| A hang-up while the worker was starting could leave the interaction unfinished | A just-ended session still gets a credential for five minutes |

**Left open (minor):** after a handoff offer is rejected or times out, silence reminders and the silence hang-up stay paused; the maximum call length still ends the call. Separately, `campaigns/services/dialler_audience.py` queries inside a failed transaction after a duplicate import, which would hide the original error.

**Known rough edges seen in logs:** LiveKit logs "failed to send session event" and data-channel errors when a room is deleted. A live voice session stays `initializing` until it ends. Disabling a trunk in the console does not delete it from LiveKit.

**Event loop stalls at call start (fixed 7 December 2026):** the worker used to import onnxruntime and build a Silero ONNX session on each call's event loop (over a second, cold), and load the CA bundle for `KoraClient`. Sessions and transcript jobs now use the SDK's bundled `inference.VAD`, which LiveKit preloads once before any job ([Local model preloading](https://docs.livekit.io/agents/logic/turns/turn-detector/#audio-preload)), with `min_silence_duration` kept at the plugin's 0.55 s. `KoraClient` shares one TLS context, built in the worker's `setup_fnc` prewarm ([Prewarm function](https://docs.livekit.io/agents/server/options/#prewarm)). Do not import `livekit.plugins.silero` in the worker: `tests/test_event_loop_warmup.py` fails if onnxruntime is loaded.

---

## Appendix: defects fixed on 26 November 2026

| ID | Defect | Fix |
| --- | --- | --- |
| D1 | Running worker was stale | Rebuilt; image logs git SHA and a source hash |
| D2 | Accepting a handoff removed callers too | Removes only kind `AGENT` |
| D3 | WhatsApp handoff used the wrong server | Media plane stored per session |
| D4 | Outbound called a URL LiveKit does not serve | Agent dispatch plus `create_sip_participant` |
| D5 | Unsigned WhatsApp webhooks accepted | Refused without a valid signature |
| D6 | Cloud simulations broken; the mock passed everything | In-app runner removed; CLI export |
| D7 | Turn-detector weights missing | `inference.TurnDetector`; local model ships in the SDK |
| D8 | One shared token reached everything | Shared token only starts sessions |
| D9 | OpenAI key could go to a custom endpoint | Never borrows a key |
| D10 | Calls recorded by default | Off unless enabled |
| D11 | Ending the agent left phone callers in silence | Room deleted; WhatsApp disconnected |
| D12 | Twilio inbound trunk had no protection | Allowed addresses required |
| D13 | Worker builds ignored the lockfile | `uv sync --locked` |
| D14 | Accepting a handoff completed the live call | Agent leaving is separate from the call ending. A related race that left calls at `ended` is also fixed |
| D15 | Inbound calls got an agent only if the webhook arrived | Dispatch on the SIP rule |
| D16 | Cloud-only features requested on self-hosted | Chosen from credentials and transport |
