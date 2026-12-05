<div align="center">

# kube-finops-guard


**A Kubernetes-native FinOps, Chargeback, and Self-Healing Budget Governance Engine for Multi-Tenant Data & AI Platforms.** 

[![Quality & Manifest Checks](https://img.shields.io/github/actions/workflow/status/pavelchowdhury99/kube-finops-guard/quality-checks.yml?style=for-the-badge&logo=githubactions&logoColor=white&label=Quality%20%26%20Manifest%20Checks)](https://github.com/pavelchowdhury99/kube-finops-guard/actions/workflows/quality-checks.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Operator-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-Unit%20Economics-FFF000?style=for-the-badge&logo=duckdb&logoColor=black)
![Apache Iceberg](https://img.shields.io/badge/Apache%20Iceberg-FinOps-1E90FF?style=for-the-badge)
![FastMCP](https://img.shields.io/badge/MCP-AI%20Cost%20Copilot-10B981?style=for-the-badge)

[Architecture](#architecture--closed-loop-control-plane) • [Live Demo](#live-self-healing-guardrails-demo) • [Key Capabilities](#key-capabilities) • [Quickstart Demo](#quickstart-local-sandbox-demo) • [Add a Collector](#production-guide-adding-a-new-collector) • [Production Roadmap](#production-architecture-roadmap)

</div>

---

`kube-finops-guard` bridges the gap between passive cloud billing dashboards and active cluster enforcement. It attributes shared Kubernetes compute, Apache Iceberg storage metadata overhead, and LLM gateway token burn down to individual tenants and pipelines—and automatically enforces multi-stage budget guardrails via a custom Kubernetes Operator before runaway workloads blow monthly budgets.

---

## Live Self-Healing Guardrails Demo

Watch `TenantBudgetPolicy` reconcile live telemetry spikes across four stages—from soft breach (`80%+` LLM downgrade & `3 -> 1` replica shrink) to hard breach (`100%+` scaling best-effort workloads to `0` while keeping critical SLA pods untouched) and self-healing auto-recovery when the budget is boosted (`3 -> 1 -> 0 -> 3` & `gpt-4o -> gpt-4o-mini -> 0 -> gpt-4o`):

<div align="center">
  <img src="docs/assets/demo.gif" alt="Self-Healing Kubernetes FinOps Operator Demo" width="100%" />
</div>

---

## Architecture & Closed-Loop Control Plane

```mermaid
flowchart TD
    subgraph SRC["1. Sources"]
        direction TB
        VAP["<b>Admission Policy</b><br/>requires tenant_id label"]
        PROM["<b>Prometheus</b><br/>CPU / memory per tenant"]
        SIM["<b>UI Spike Simulator</b><br/>synthetic events"]
        COL["<b>Collector</b><br/>make collect"]
        PROM --> COL
    end

    subgraph LAKE["2. Lakehouse & Engine"]
        direction TB
        S3[("<b>MinIO / S3</b><br/>raw/compute<br/>raw/simulated-events")]
        ENG["<b>AttributionEngine</b><br/>in-memory DuckDB<br/>compute, LLM, Iceberg, idle<br/>cost per 1M rows"]
        S3 --> ENG
    end

    subgraph OP["3. Operator (Kopf)"]
        direction TB
        TBP["<b>TenantBudgetPolicy</b><br/>15s reconcile loop"]
        SOFT["<b>Soft breach, 80%+</b><br/>downgrade LLM<br/>shrink throttle set 50%"]
        HARD["<b>Hard breach, 100%+</b><br/>throttle set to 0<br/>critical SLAs untouched"]
        HEAL["<b>Below 80%</b><br/>restore snapshot"]
        TBP --> SOFT
        TBP --> HARD
        TBP --> HEAL
    end

    subgraph USE["4. Consumers"]
        direction TB
        UI["<b>Streamlit UI</b><br/>costs + budget control"]
        MCP["<b>FastMCP Copilot</b><br/>spend, anomalies, what-if"]
    end

    COL --> S3
    SIM --> S3
    ENG --> TBP
    ENG --> UI
    ENG --> MCP
    UI -->|patch budget| TBP
```

**Throttle set:** the `targetBestEffortDeployments` list (`BestEffortShrink`) or every tenant Deployment except `targetCriticalSLAs` (`CriticalOnly`).

---

## Key Capabilities

### 1. True Multi-Tenant Unit Economics (`src/attribution/engine.py`)
Raw cloud invoices obscure shared infrastructure waste. The stateless engine reads immutable Parquet batches from S3/MinIO through an in-memory DuckDB (`httpfs`)—no local database file, so any operator, UI or MCP replica can query the same data. It computes four distinct cost vectors per tenant and pipeline:
* **Direct Compute & LLM Spend:** Calculates exact CPU core-hours, memory GB-hours, and model-specific input/output token spend (`gpt-4o`, `gpt-4o-mini`, `claude-3-5-sonnet`).
* **Iceberg Small-File API Penalty:** Penalizes uncompacted streaming tables where average file size drops below `32 MB`, reflecting S3/GCS `LIST`/`GET` metadata overhead (`(file_count / 10,000) * rate * (32 / avg_file_mb)`).
* **Proportional Idle Overhead:** Computes unallocated node pool capacity (`total_infra_bill - total_allocated_compute`) and distributes it across tenants weighted by their active compute footprint.
* **Business Efficiency Metric:** Tracks `cost_per_million_rows_usd` so platform teams measure cost efficiency relative to data throughput.

### 2. Zero-Trust Attribution (`deploy/policies/require-tenant-label.yaml`)
Uses a Kubernetes-native CEL `ValidatingAdmissionPolicy` to reject any `Deployment`, `StatefulSet`, `Job`, or `CronJob` missing a non-empty `tenant_id` label on both the workload metadata and Pod template—preventing unattributed "mystery spend" at admission time.

### 3. Self-Healing Kubernetes Guardrails (`src/operator/controller.py`)
A `kopf`-based Kubernetes Operator reconciles custom `TenantBudgetPolicy` (`tbp`) resources every 15 seconds:
* **Auto-Onboarding (`@kopf.on.create`):** Automatically provisions `<tenantId>-llm-routing` ConfigMaps when a new `TenantBudgetPolicy` is created.
* **Snapshot-Before-Mutate (`status.savedBaseline`):** Captures the tenant's live `ACTIVE_MODEL` and exact replica counts in Kubernetes `etcd` prior to throttling so the operator remains stateless and crash-safe.
* **Soft Breach (`>= softThresholdPct`, default `80%`):** Downgrades `ACTIVE_MODEL` to `llmFallbackModel` (`gpt-4o-mini`) and shrinks the throttle set (see guardrail modes below) by `softReplicaShrinkPct` (default `50%`, e.g., `3 -> 1` replica) with zero service downtime.
* **Hard Breach (`>= hardThresholdPct`, default `100%`):** Shrinks the throttle set by `hardReplicaShrinkPct` (default `100%`, scaling down to `0` replicas) and sets `BUDGET_STATE=HARD_THROTTLED`, while leaving critical SLA workloads (`must-not-die`) untouched. The *throttle set* is the Deployments chosen by `guardrailMode`.
* **Two Guardrail Modes (`spec.guardrailMode`):** `BestEffortShrink` (default) throttles only the Deployments in `targetBestEffortDeployments`. `CriticalOnly` inverts it into an allow-list: every Deployment labelled `tenant_id=<tenantId>` is shrunk/frozen **except** those in `targetCriticalSLAs`, so new tenant workloads are protected from overspend automatically. CRD validation (CEL) rejects a `CriticalOnly` policy with an empty `targetCriticalSLAs` (it would freeze the whole tenant), and rejects setting the list of the *other* mode, so switching modes means removing the old list.
  ```yaml
  spec:
    guardrailMode: CriticalOnly
    targetCriticalSLAs: ["team-ml-search-must-not-die"]   # everything else owned by the tenant is throttled
  ```
* **Policy Reference (`spec`):**

  | Field | Default | Purpose |
  |---|---|---|
  | `tenantId`, `monthlyBudgetUsd` | required | Tenant to meter and its monthly cap |
  | `softThresholdPct` / `softReplicaShrinkPct` | `80` / `50` | Utilization that triggers LLM downgrade + partial shrink |
  | `hardThresholdPct` / `hardReplicaShrinkPct` | `100` / `100` | Utilization that triggers full throttle (`100` = scale to 0) |
  | `llmFallbackModel` | `gpt-4o-mini` | Model written to `<tenantId>-llm-routing` on breach |
  | `guardrailMode` | `BestEffortShrink` | `BestEffortShrink` or `CriticalOnly` (see above) |
  | `targetBestEffortDeployments` | `[]` | Throttle list for `BestEffortShrink` (may be empty for an LLM-downgrade-only policy); must be empty in `CriticalOnly` |
  | `targetCriticalSLAs` | `[]` | Protected allow-list for `CriticalOnly` (required and non-empty in that mode); must be empty in `BestEffortShrink` |
* **Bidirectional Auto-Recovery (`< softThresholdPct`):** When a budget cap is raised (or a new billing cycle begins), the operator automatically restores the exact snapshotted LLM model and original pod replica counts (including workloads discovered mid-breach in `CriticalOnly` mode).

### 4. Stateless Telemetry Pipeline (`src/telemetry/collector.py`, MinIO)
All telemetry lives in object storage as immutable Parquet; every collector writes to `s3://finops-telemetry/raw/<source>/` and the engine unions them:
* **Prometheus Collector (`make collect`):** Queries per-tenant CPU core-hours, memory GB-hours and cluster allocatable-CPU capacity (joined to pod `tenant_id` labels exposed by `kube-state-metrics`) and writes one Parquet batch per scrape to `raw/compute/` via `AttributionEngine.write_batch()`.
* **Simulator Events:** The UI spike simulator writes to `raw/simulated-events/` through `AttributionEngine.ingest_metrics()`, so demo spikes and real scrapes share one pipeline.
* **MinIO in Kind:** `deploy/manifests/minio.yaml` deploys MinIO plus a bucket-init Job; credentials come from a git-ignored `.env` turned into a Kubernetes `Secret` by `make deploy-minio`.

### 5. Interactive Chargeback & Budget Control UI (`src/ui/app.py`)
A Streamlit dashboard featuring:
* **Cost-Spike Simulator:** Inject normal Spark ETL, runaway `gpt-4o` prompt loops, or uncompacted Iceberg small-file storms on demand.
* **Live Budget Policy Control:** Adjust `monthlyBudgetUsd` in real time or click **`+$500 Boost`** in the sidebar to patch the Kubernetes `TenantBudgetPolicy` and trigger auto-recovery live.
* **Real-Time Guardrail Status:** Displays live `kubectl get tbp -o wide` status columns directly below unit-economics cost breakdowns.

<div align="center">
  <img src="docs/assets/streamlit_ui.png" alt="Interactive Chargeback and Budget Control Streamlit UI" width="100%" />
</div>

### 6. AI Cost Copilot (`src/mcp_server/server.py`)
Exposes FinOps telemetry via the **Model Context Protocol (MCP)** (`get_tenant_spend`, `detect_waste_anomalies`, `simulate_budget_impact`) so engineers can investigate spend anomalies and run what-if forecasts directly inside Cursor, Claude Desktop, or Slack bots.

---

## Repository Structure

```text
kube-finops-guard/
├── Makefile                                  # Sandbox lifecycle (uv, kind, MinIO, Prometheus, collector)
├── pyproject.toml                            # Python 3.12+ dependencies & Hatch build config
├── next-steps.md                             # Production roadmap & milestone tracker
├── docs/
│   └── assets/
│       ├── demo.gif                          # Live self-healing K8s guardrail recording
│       ├── demo.tape                         # VHS terminal recording script
│       └── streamlit_ui.png                  # Streamlit chargeback & budget control UI
├── deploy/
│   ├── crds/
│   │   └── tenantbudgetpolicy-crd.yaml       # CRD (`tbp`): budgets, thresholds, guardrailMode, printer columns
│   ├── policies/
│   │   └── require-tenant-label.yaml         # Native CEL ValidatingAdmissionPolicy
│   └── manifests/
│       ├── demo-workloads.yaml               # Best-effort, critical-SLA & live RAG workloads
│       ├── minio.yaml                        # MinIO Deployment/Service + bucket-init Job
│       └── .env.example                      # MinIO credential template (copy to .env, git-ignored)
├── scripts/
│   └── test_duckdb_s3.py                     # Inspect raw MinIO Parquet + unified unit economics
├── src/
│   ├── attribution/
│   │   └── engine.py                         # Stateless S3 + in-memory DuckDB unit economics SQL + SOURCE_SELECTS registry
│   ├── telemetry/
│   │   ├── collector.py                      # Prometheus -> Parquet -> MinIO scraper
│   │   ├── collector_template.py             # Copy-me skeleton for new collectors
│   │   └── .env.example                      # Collector env template
│   ├── operator/
│   │   └── controller.py                     # Self-healing Kopf K8s reconciliation controller
│   ├── mcp_server/
│   │   └── server.py                         # FastMCP server for AI cost debugging
│   └── ui/
│       └── app.py                            # Streamlit Chargeback UI, Spike Simulator & Budget Control
└── .github/workflows/quality-checks.yml      # Ruff lint/format + manifest validation
```

---

## Quickstart: Local Sandbox Demo

### Prerequisites
* **Docker** (running locally)
* **Kind** (`brew install kind`), **kubectl** & **Helm** (`brew install helm`)
* **Python 3.12+** & **[uv](https://astral.sh)** (Astral's high-performance Python package and project manager)

### 1. Configure Credentials
MinIO credentials are never committed. Copy the template and set your own values (the file is git-ignored):
```bash
cp deploy/manifests/.env.example deploy/manifests/.env
# edit MINIO_ROOT_USER / MINIO_ROOT_PASSWORD
```
`make deploy-minio` turns this file into the `minio-credentials` Kubernetes `Secret`, and the Python services read the same file via `python-dotenv`. Optional overrides: `S3_ENDPOINT_URL` (default `http://localhost:9000`), `FINOPS_S3_BUCKET` (default `finops-telemetry`), `PROMETHEUS_URL` (default `http://localhost:9090`).

### 2. Launch the Stack
`make demo` syncs dependencies via `uv`, creates an isolated local Kind cluster (saving credentials to `./.kubeconfig` so your existing `~/.kube/config` remains untouched), applies the CRD and admission policy, deploys MinIO (S3 telemetry store) and `kube-prometheus-stack`, applies the demo workloads, port-forwards MinIO to `localhost:9000`, starts the operator, and opens the Streamlit dashboard:

```bash
make demo
```
Open **`http://localhost:8501`** in your browser.

### 3. Verify Admission Enforcement
Confirm Kubernetes blocks untagged workloads at the front door:
```bash
kubectl --kubeconfig ./.kubeconfig create deployment rogue-job --image=busybox -- sleep 3600
# Error: ValidatingAdmissionPolicy 'require-tenant-id-label' denied request
```

### 4. Watch Live Pod Shrinking, Model Switching & Auto-Recovery
Open two extra terminal windows to observe pod scaling and live model routing updates in real time:

* **Terminal A — Watch Pods Shrink & Recover Live (`3 -> 1 -> 0 -> 3`):**
  ```bash
  kubectl --kubeconfig ./.kubeconfig get pods -w
  ```
* **Terminal B — Stream Simulated AI RAG Service Logs (`gpt-4o` -> `gpt-4o-mini`):**
  ```bash
  kubectl --kubeconfig ./.kubeconfig logs -l app=ai-rag-service -f
  ```

Now trigger the full lifecycle from the Streamlit UI (`http://localhost:8501`):

1. **Trigger Soft Guardrail (`80%+`):** In the Streamlit sidebar, select `team-ml-search`, choose **LLM Prompt Loop Spike (GPT-4o)**, and click **Inject Telemetry Event**. Within 15 seconds:
   * **Terminal A (`get pods -w`):** `team-ml-search-spark-best-effort` shrinks by 50%, terminating 2 pods (`3 -> 1` replica).
   * **Terminal B (`logs -f`):** `ai-rag-service` logs flip live from `ACTIVE_MODEL=gpt-4o` to **`ACTIVE_MODEL=gpt-4o-mini`** (`BUDGET_STATE=SOFT_ALERT_DOWNGRADED`).
2. **Trigger Hard Guardrail (`100%+`):** Inject the spike a second time to cross the `$250` budget:
   * **Terminal A (`get pods -w`):** `team-ml-search-spark-best-effort` scales down to **`0` replicas**, while `team-ml-search-must-not-die` remains protected at **`3/3` Running**.
   * Watch the live `TenantBudgetPolicy` status columns at any time:
     ```bash
     kubectl --kubeconfig ./.kubeconfig get tbp -w
     ```
3. **Trigger Self-Healing Auto-Recovery (`< 80%`):**
   * In the Streamlit sidebar under **2. Live Budget Policy Control**, click **`+$500 Boost`** (or enter a higher dollar amount and click **Apply Budget**)—or patch via CLI:
     ```bash
     kubectl --kubeconfig ./.kubeconfig patch tbp team-ml-search-policy \
       --type=merge -p '{"spec":{"monthlyBudgetUsd": 1000.0}}'
     ```
   * Within 15 seconds, **Terminal A** shows `team-ml-search-spark-best-effort` spinning back up to `3/3 Running`, **Terminal B** switches back to `ACTIVE_MODEL=gpt-4o`, and `STATE` returns to `HEALTHY`.

### 5. Collect Real Cluster Telemetry (Optional)
Scrape per-tenant CPU/memory usage from Prometheus into MinIO as Parquet (port-forwards are opened and closed automatically):
```bash
make collect                              # needs a few minutes of pod activity first
uv run python scripts/test_duckdb_s3.py   # inspect raw files + unified unit economics
```

### 6. Connect the AI Cost Copilot (MCP)
Add this server configuration to Cursor or Claude Desktop to query live spend in plain English:

```json
{
  "mcpServers": {
    "kube-finops-guard": {
      "command": "uv",
      "args": ["run", "python", "-m", "src.mcp_server.server"]
    }
  }
}
```

Example prompts:
* *"Which tenants have Iceberg small-file penalties right now?"*
* *"Simulate team-ml-search spend at 3x traffic if we switch to gpt-4o-mini."*

### 7. Tear Down
Stop local processes (`kopf`, `streamlit`, port-forwards) and delete the Kind cluster (telemetry lives in the cluster's MinIO, so it goes with it):
```bash
make clean
```

---

## Production Guide: Adding a New Collector

Every telemetry source (LiteLLM, PyIceberg, OpenCost, Spark/Flink metrics, a cloud billing export…) follows the same contract, so adding one never touches the operator, UI or MCP server:

```text
source API ──▶ collector (fetch → DataFrame) ──▶ AttributionEngine.write_batch(prefix, df)
                                                        │  s3://finops-telemetry/raw/<prefix>/batch_*.parquet
                                                        ▼
        SOURCE_SELECTS[prefix] (maps your columns → RAW_COLUMNS) ──▶ raw_usage view ──▶ unit economics
```

### Step 1: Copy the template
```bash
cp src/telemetry/collector_template.py src/telemetry/litellm_collector.py
```
Set `PREFIX` (e.g. `"llm"`), implement `fetch()`, and shape the result into a DataFrame. Rules every collector must follow:

| Rule | Why |
|---|---|
| Include a `tenant_id` column (string) and a UTC timestamp | Attribution joins on tenant; the engine buckets idle cost by hour |
| Write only through `AttributionEngine().write_batch(PREFIX, df)` | Shared credentials, endpoint and immutable `batch_<UTC>_<uuid>.parquet` naming |
| Return `None` and write nothing when the source has no data | Empty Parquet files break schema inference |
| Never overwrite or delete batches | Immutable batches keep every replica and re-run idempotent |
| Read config from env vars (`MY_SOURCE_URL`, …); secrets only from env / a K8s `Secret` | Nothing sensitive is committed; `.env` files are git-ignored |

### Step 2: Register the source in the engine
Add one entry to `SOURCE_SELECTS` in `src/attribution/engine.py`. The key is your S3 prefix; the `SELECT` must return **exactly** the `RAW_COLUMNS` (names and types) and read from `{path}`:

```python
SOURCE_SELECTS["llm"] = """
    SELECT
        CAST(timestamp AS TIMESTAMP)              AS ts,
        CAST(tenant_id AS VARCHAR)                AS tenant_id,
        CAST(model AS VARCHAR)                    AS pipeline_name,
        'llm-gateway'                             AS workload_type,
        CAST(0.0 AS DOUBLE)                       AS cpu_core_hrs,
        CAST(0.0 AS DOUBLE)                       AS mem_gb_hrs,
        CAST(model AS VARCHAR)                    AS llm_model,
        CAST(prompt_tokens AS BIGINT)             AS prompt_tokens,
        CAST(completion_tokens AS BIGINT)         AS completion_tokens,
        CAST(0 AS BIGINT)                         AS iceberg_file_count,
        CAST(0.0 AS DOUBLE)                       AS iceberg_avg_file_mb,
        CAST(0 AS BIGINT)                         AS rows_processed
    FROM read_parquet('{path}')
"""
```
Sources with no data yet are skipped automatically. If the source needs a new cost vector (not just new columns), add the column to `RAW_COLUMNS` in every `SOURCE_SELECTS` entry and extend the SQL and rates in `compute_unit_economics()`.

### Step 3: Run it locally
```bash
# add a Makefile target modelled on `collect`, or run directly with port-forwards open
uv run python -m src.telemetry.litellm_collector
uv run python scripts/test_duckdb_s3.py        # raw files + unified unit economics
```
Expect the `raw/<prefix>/` file count to increase and the tenant totals to include the new vector.

### Step 4: Schedule it in production
Run each collector as its own Kubernetes `CronJob` (one failure domain per source), reusing the platform image:

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: finops-collector-llm
  labels: { tenant_id: platform-infra }        # required by the admission policy
spec:
  schedule: "*/5 * * * *"
  concurrencyPolicy: Forbid                    # no overlapping scrapes
  successfulJobsHistoryLimit: 1
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 2
      template:
        metadata:
          labels: { tenant_id: platform-infra }
        spec:
          restartPolicy: Never
          containers:
            - name: collector
              image: <registry>/kube-finops-guard:<tag>   # see next-steps.md, Phase 2
              command: ["python", "-m", "src.telemetry.litellm_collector"]
              env:
                - { name: S3_ENDPOINT_URL, value: "http://minio.default.svc:9000" }
                - { name: MY_SOURCE_URL, value: "http://litellm.default.svc:4000" }
              envFrom:
                - secretRef: { name: minio-credentials }    # S3 credentials
                - secretRef: { name: litellm-credentials }  # source token
```
Production checklist:
* **Cadence:** match the source's rate window (the Prometheus queries use `[5m]`, so run every 5 minutes).
* **Credentials:** use a dedicated S3 user with write access to `raw/<prefix>/` only; keep read access on the operator, UI and MCP identities.
* **Alerting:** alert when no new batch lands for 2 cadence intervals (stale data silently under-reports spend and delays guardrails).
* **Retention:** add an S3 lifecycle rule per prefix (e.g. expire raw batches after 90 days) and compact old batches periodically.
* **Cost:** one small file per scrape per source adds up on `LIST` calls—raise the interval or compact if the file count grows into the tens of thousands.

---

## Production Architecture Roadmap

Full phase breakdown lives in [`next-steps.md`](next-steps.md).

**Done**
* [x] Core prototype: CEL admission policy, `TenantBudgetPolicy` CRD, Kopf operator, Streamlit UI, FastMCP server.
* [x] S3/MinIO object-storage foundation with `Secret`-based credentials and automated bucket init.
* [x] Prometheus compute collector (`kube-prometheus-stack`) writing Parquet to MinIO; engine, operator, UI and MCP query it statelessly via in-memory DuckDB.

**Next**
* **LLM & Iceberg Telemetry:** Add LiteLLM `/spend/logs` and PyIceberg manifest inspection (`table.inspect.files()`) as new collectors using the [collector template](#production-guide-adding-a-new-collector), replacing the simulated LLM/Iceberg events.
* **Containerization & Helm:** Multi-stage image (DuckDB `httpfs` pre-installed) and a Helm chart packaging the operator, 5-minute collector `CronJob`, UI and MCP server with least-privilege RBAC.
* **Guardrail Hardening:** Cooldown hysteresis to stop threshold flapping, Spark/Flink CRD scaling, `kopf` peering for leader election, and Prometheus gauges (`finops_tenant_spend_usd`, `finops_budget_utilization_pct`, `finops_guardrail_state`).
* **Governance & CI:** GitOps-only budget increases (ArgoCD/Flux + `CODEOWNERS`, enforced by a `ValidatingAdmissionPolicy`), `BudgetIncreaseRequest` CRD with Slack approval cards, and an end-to-end Kind pipeline in GitHub Actions.
