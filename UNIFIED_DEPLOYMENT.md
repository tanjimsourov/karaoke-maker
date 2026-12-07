# Unified Karaoke + K2-Horizon API deployment

This privacy update includes the unified v2.1 REST release and its deployment changes. It keeps the original song conversion code and uses the existing automatic-export workflow instead of waiting for manual approval. No FTP is required by the new client. Only automatic processing, not human-reviewed quality, is asserted. No service was installed on your live Vast.ai machine by this release.

## One-time preparation

1. Merge the **patch ZIP** into your existing local repository root (or use the complete source ZIP). The cumulative patch includes v2.1, the unified changes, and the API privacy update. Preserve your private configuration and local input/output folders. Commit/push the non-secret files to your own Git repository. The code ZIP is not a live Git push.
2. Copy the separately supplied `unified-api-secret.env` into the project root on **both** the client PC and the server, naming it `.env.unified.secret`. It contains the fixed bearer credential requested by the operator. It is intentionally not included in the Git/build source package; `.gitignore` and `.dockerignore` exclude it. Because this credential has been disclosed in chat, rotate it before unrestricted Internet exposure if possible. All services must use the same key. Never commit it, print it in logs or publish it.
3. On Vast.ai, click the IP/Port Info button. Verify which **unused internal TCP port** is mapped externally. The default internal TLS port is 8443. If not mapped, change `UNIFIED_HTTPS_PORT` in `.env.unified` to a mapped internal port that is not Jupyter (8080), SSH (22), or the backend API ports (8081/8090). The requested public IP is configured as `158.181.52.18`; verify it is still yours. If the externally assigned port is not 443, the public URL must include that port. Neither a Dockerfile nor nginx can claim port 443 on the physical host.
4. On an already deployed old version, gracefully stop the existing API before upgrading and preserve the database/workspaces. Do not destroy the instance. Existing `batch-data/api.pid` or `unified-runtime/supervisor.pid` is checked before starting.

## Two commands on the current Vast.ai instance

In the Git checkout on the GPU instance, after the one-time setup:

```bash
git pull --ff-only
bash install_unified.sh
```

This is the correct path for the **existing** Vast PyTorch container. Docker-in-Docker is disabled there. The installer installs multimedia/SSL/compiler dependencies, isolated Python environments, compiles CUDA-enabled llama.cpp (Blackwell sm_120), downloads and verifies the official Q6_K GGUF, prepares common English-song models, starts the native supervisor, and waits for both authenticated HTTPS health checks. It requires `nvcc`, working NVIDIA video drivers, 2 visible GPUs, network access to the repositories and model sources, and sufficient disk. It is not a substitute for a working driver or GPU runtime. Model availability depends on upstream services; language-specific alignment models may still download on first use. Startup can be long and will report failure/timeouts rather than falsely declare readiness.

The supervisor restarts crashed child services with backoff; K2 startup is allowed a head start, but a failed K2 will not indefinitely block karaoke. To restart services after a full container restart, configure your Vast on-start script (or manually run) `cd /path/to/repository && bash unified/launch_native.sh`. This is not automatically installed in the provider's settings. Do not launch multiple supervisors.

For a real Docker-capable GPU host (not the existing Vast container), the same installer uses Compose. Equivalently:

```bash
git pull --ff-only
docker compose --env-file .env.unified -f compose.unified.yml up -d --build --wait --wait-timeout 3600
```

This requires a Docker daemon, Compose v2 supporting `gpus: all`, and NVIDIA Container Toolkit. The three services are built separately, communicate on a private Compose network, and only the TLS gateway has a published port. `docker build` by itself does not start any service. `Dockerfile.batch-api`, `Dockerfile.k2`, `Dockerfile.gateway`, `compose.unified.yml` and the private environment file form the deployment. On a host with more than two GPUs, restrict visible devices to the two assigned GPUs before deploying.

## Resource targets

| Resource | K2 24% | Karaoke 73% | Reserve 3% |
|---|---:|---:|---:|
| 32 vCPU | 7.68 | 23.36 | 0.96 |
| 128.9 GB reported RAM | 30.936 GB | 94.097 GB | 3.867 GB |
| 31.9 GB reported aggregate VRAM | 7.656 GB | 23.287 GB | 0.957 GB |

Compose applies exact CPU quotas and conservative decimal-byte memory limits to both compute services; the gateway uses 0.5 CPU and 256 MB from the reserve. Native mode attempts delegated cgroup v2 quotas if writable and reports the actual result in `unified-runtime/resource-plan.json`; otherwise it uses disjoint CPU affinity (8 logical CPUs for K2, 23 for karaoke, 1 for the supervisor/gateway) and worker/thread limits. In fallback mode there is no per-service hard RAM ceiling. Parent provider limits remain unchanged. CPU thread count and CPU quota are not the same thing.

These consumer GPUs do not support enforceable 24/73 GPU-compute or VRAM partitions via Docker. K2 uses GPU 1 and partial CPU offload, one inference slot, 40,960 tokens of context, high reasoning, 32,768 default generation budget, and a 9,500 MiB fit margin on that GPU. The fit margin is conservative and may use less than 24% aggregate VRAM. CPU KV offload preserves the Q6_K weights. The karaoke service uses GPU 0 and available GPU 1 memory, 10 workflow workers per GPU, one guarded heavy stage per GPU, and a 4,096 MiB free-memory admission threshold. One explicitly detected CUDA-memory failure on GPU 1 is retried on GPU 0. This is best-effort memory management; actual peak VRAM and concurrency must be measured. Twenty jobs in flight is not twenty simultaneous heavy CUDA operations. Neither 97% constant utilization nor crash-free operation can be guaranteed. No stress-load is generated just to consume idle capacity. A 20 GiB free-disk guard is intentionally more conservative than a 3% disk reserve.

## TLS and API endpoints

Default: nginx generates a persistent private CA and an IP-SAN server certificate for `158.181.52.18`. Clients must trust the public CA certificate (`unified-runtime/tls/ca.pem` in native mode; `/tls/ca.pem` inside the gateway in Docker mode). Copy **only** `ca.pem` via your authenticated SSH connection, never `ca.key`, `server.key` or the generated nginx config. With a Docker-capable host, use `docker compose --env-file .env.unified -f compose.unified.yml cp gateway:/tls/ca.pem ./ca.pem`. Keep the CA private key and cert volume backed up and rotate the server certificate before its one-year expiration; it is not a publicly trusted certificate. For publicly trusted IP certificates, use an ACME IP certificate with short-lived renewal (e.g. Certbot 5.4+), if you control the necessary public ports. Supply `TLS_CERT_FILE` and `TLS_KEY_FILE` to the gateway (mount certificate paths into Compose if needed); do not disable TLS verification. No automatic public certificate issuance or external port assignment was possible in the sandbox.

Base URL: `https://158.181.52.18` only if external port 443 is assigned; otherwise `https://158.181.52.18:<external-port>`. All exposed routes require `Authorization: Bearer <shared key>`.

| Method | Path | Function |
|---|---|---|
| POST | `/process` | K2 OpenAI-compatible chat completions; JSON `messages` |
| GET | `/check` | K2 readiness |
| POST | `/v1/chat/completions` | Equivalent standard OpenAI-compatible route |
| GET | `/v1/models` | K2 model list |
| GET | `/health` | Karaoke readiness |
| POST | `/v1/jobs/upload` | Raw streaming song upload |
| POST | `/v1/jobs` | Multipart song upload |
| GET | `/v1/jobs/{id}` | Song status |
| GET | `/v1/jobs/{id}/output` | Download MP4 |
| GET | `/v1/jobs/{id}/evidence` | Warnings and automated evidence before receipt |
| POST | `/v1/jobs/{id}/ack` | Confirm verified local receipt; delete server-side job data |

K2 request example (Python):

```python
from pathlib import Path
import requests
key = next(line.split('=',1)[1] for line in Path('.env.unified.secret').read_text().splitlines() if line.startswith('UNIFIED_API_KEY='))
base = 'https://158.181.52.18'  # append assigned external port if not 443
headers = {'Authorization': 'Bearer ' + key}
print(requests.get(base + '/check', headers=headers, verify='ca.pem', timeout=30).json())
r = requests.post(base + '/process', headers=headers, verify='ca.pem', timeout=(30,14400), json={
    'model':'k2-horizon','messages':[{'role':'user','content':'Explain this topic clearly.'}],
    'temperature':1.0,'top_p':0.95,'max_tokens':8192,'cache_prompt':False,
})
r.raise_for_status()
print(r.json()['choices'][0]['message']['content'])
```

For the Windows karaoke client, keep the two preconfigured folder paths in `batch_api/client.py`. Install requests once, copy the CA to the project root, then:

```powershell
py -3.11 -m pip install requests
py -3.11 .\batch_api\client.py --api https://158.181.52.18 --ca-bundle .\ca.pem --parallel 20
```

Add the external port if needed. The client discovers both folders together, fills available slots up to 20, returns each finished MP4 to its own `karaoke` subfolder, verifies SHA256 and length, and only then acknowledges successful receipt. The server removes the acknowledged UUID workspace and retains a lightweight database receipt. Unacknowledged outputs are retained for retry; the client does not delete local source files. Temporary disk-pressure HTTP 507 and queue pressure 429 are retried. Failed songs do not stop the other songs. The existing `--retry-failed` option starts a new attempt after resolving the problem.

## API privacy mode (enabled by default)

The managed HTTPS gateway does not write access logs or error logs. Its runtime configuration and temporary directories are created under `/dev/shm` and removed when the gateway exits normally. Nginx request/response buffering, proxy caching and proxy storage are disabled; large karaoke media is streamed. Nginx removes common forwarding/IP, cookie and referrer headers before proxying, and returns `Cache-Control: no-store` on successful and error responses. The private certificate and key files remain on disk so clients can continue to verify the same server identity.

The native supervisor does not write service stdout/stderr files; the unified Compose services use `logging.driver: none`. Uvicorn access logging is disabled. K2 startup requests llama.cpp `--log-disable --no-cache-prompt --cache-ram 0 --no-slots` and checks that the pinned binary supports the options. Send `cache_prompt: false` in K2 generation requests rather than explicitly asking the backend to retain a reusable prompt cache. Prompt caching is disabled by default, but ordinary working memory/KV tensors and any request-level overrides are not equivalent to secure memory erasure. There is no application conversation-history database in the K2 route. Turning off the prompt cache may slow repeated prompts.

The karaoke job queue, uploads, workspaces and results necessarily exist until verified delivery and acknowledgement. Job-specific logs and evidence are part of that temporary workspace. Failed or unacknowledged jobs may remain for recovery. The lightweight completion receipt remains to support reliable retry and deduplication. Model weights, certificates, private settings and non-request resource configuration also remain. This change does not erase old files, hosting-provider telemetry, OS/security logs, crash dumps or other services' logs; it applies to this newly deployed unified stack. It does not guarantee forensic zero retention, even in RAM. No live deployment or deletion of existing records has been performed.

There is no new client command or endpoint. Continue using `/process`, `/check`, and the existing karaoke routes with the private bearer credential and certificate verification. Readiness and failure results are returned by the API. Since persistent service logging is intentionally disabled, use health checks, GPU/resource monitoring and controlled local startup checks for troubleshooting; do not turn on verbose request logging for private production data.

## Automatic export and failure handling

There is no human approval gate in the REST export path. A successful MP4 is returned automatically, marked `approval=automatic_unreviewed`. Optional timing, audio comparison, branding-verification operational failures and delivery-audit failures can be recorded as warnings and skipped. Explicit branding findings, required source/content validation, missing instrumental/lyrics/alignment, failed render, and invalid output are still job failures rather than falsely reporting a valid karaoke result. If a crucial artifact is absent, skipping the step cannot produce the requested karaoke file. The rest of the queue continues. NVENC is mandatory for final encoding and necessary re-encoding; some filters, audio processing and lyric composition still use CPU. GPU encoding is checked with a real NVENC probe at server startup. Human approval is never fabricated.

## Verification before production

```bash
nvidia-smi
cat unified-runtime/resource-plan.json
curl --version
# Native local readiness (uses the private CA, same bearer key, correct IP-SAN)
python3 -m unified.wait_ready --timeout 60
watch -n 1 nvidia-smi
```

Check authenticated `/check` and `/health` responses and the startup readiness command; service log files and Compose log collection are disabled in this release. Run two actual songs, then a real mixed-folder batch of 20, while also calling `/process`. Check peak RAM and VRAM, output accuracy, throughput and cleanup. If GPU 1 has insufficient headroom, increase `K2_GPU_RESERVE_MIB` or lower `K2_CONTEXT` in `.env.unified` and restart. If GPU0 also runs out of VRAM or CPU memory, reduce `BATCH_WORKERS_PER_GPU` only after measuring. The Docker and GPU runtime were not available in the sandbox; no real CUDA throughput or model-answer quality is certified.

Official references: https://docs.vast.ai/ (Docker-in-Docker and assigned port behavior), https://huggingface.co/IFM/K2-Horizon-7B-GGUF (model and release requirement), https://letsencrypt.org/2026/03/11/shorter-certs-certbot (public IP certificates).
