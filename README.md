<div align="center">

# kube-finops-guard

**Kubernetes-native FinOps, chargeback and self-healing budget governance for multi-tenant data & AI platforms.**


[![Quality & Manifest Checks](https://img.shields.io/github/actions/workflow/status/pavelchowdhury99/kube-finops-guard/quality-checks.yml?style=for-the-badge&logo=githubactions&logoColor=white&label=Quality%20%26%20Manifest%20Checks)](https://github.com/pavelchowdhury99/kube-finops-guard/actions/workflows/quality-checks.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Operator-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-Unit%20Economics-FFF000?style=for-the-badge&logo=duckdb&logoColor=black)
![Apache Iceberg](https://img.shields.io/badge/Apache%20Iceberg-FinOps-1E90FF?style=for-the-badge)
![FastMCP](https://img.shields.io/badge/MCP-AI%20Cost%20Copilot-10B981?style=for-the-badge)

[![M8ven Score](https://m8ven.ai/badge/mcp/pavelchowdhury99-kube-finops-guard-3y82de?v=9ef12842dadb6c24fd3633ed04ca8c6c)](https://m8ven.ai/mcp/pavelchowdhury99-kube-finops-guard-3y82de?s=readme)

[Demo](#demo) • [Architecture](#architecture) • [Capabilities](#key-capabilities) • [Quickstart](#quickstart) • [Add a Collector](#adding-a-collector) • [Roadmap](#roadmap)

</div>

---

Cloud billing dashboards are passive. `kube-finops-guard` attributes shared Kubernetes compute, Iceberg storage metadata overhead and LLM token burn to individual **tenants and pipelines**, then **enforces budgets automatically** through a custom operator, before a runaway workload blows the monthly cap.

## Demo

A `TenantBudgetPolicy` reconciles live telemetry spikes through four stages and heals itself when the budget is raised:

| Stage | Trigger | Replicas | LLM model |
|---|---|---|---|
| Healthy | `< 80%` | `3` | `gpt-4o` |
| Soft breach | `80%+` | `3 → 1` | `gpt-4o → gpt-4o-mini` |
| Hard breach | `100%+` | `→ 0` (critical SLA pods untouched) | `gpt-4o-mini` |
| Auto-recovery | budget boosted | `→ 3` | `→ gpt-4o` |

<div align="center">
  <img src="docs/assets/demo.gif" alt="Self-healing Kubernetes FinOps operator demo" width="100%" />
</div>

---

## Architecture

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
        S3[("<b>MinIO / S3</b><br/>raw/opencost<br/>raw/simulated-events")]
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

**Throttle set:** the `targetBestEffortDeployments` list (`BestEffortShrink`), or every tenant Deployment except `targetCriticalSLAs` (`CriticalOnly`).

---

## Key Capabilities

### 1. Multi-tenant unit economics: `src/attribution/engine.py`
A stateless engine reads immutable Parquet batches from S3/MinIO through in-memory DuckDB (`httpfs`). There is no local database file, so any operator, UI or MCP replica queries the same data. Four cost vectors per tenant and pipeline:

* **Direct compute & LLM spend:** CPU core-hours, memory GB-hours, and per-model input/output token cost (`gpt-4o`, `gpt-4o-mini`, `claude-3-5-sonnet`).
* **Iceberg small-file penalty:** charges tables whose average file size falls below `32 MB` for `LIST`/`GET` overhead: `(file_count / 10,000) * rate * (32 / avg_file_mb)`.
* **Proportional idle overhead:** `total_infra_bill - total_allocated_compute`, spread across tenants by compute footprint.
* **Efficiency metric:** `cost_per_million_rows_usd`, so cost is judged against data throughput.

### 2. Zero-trust attribution: `deploy/policies/require-tenant-label.yaml`
A CEL `ValidatingAdmissionPolicy` rejects any `Deployment`, `StatefulSet`, `Job` or `CronJob` without a non-empty `tenant_id` label on both the workload and its Pod template. No unattributed "mystery spend".

### 3. Self-healing guardrails: `src/operator/controller.py`
A `kopf` operator reconciles `TenantBudgetPolicy` (`tbp`) resources every 15 seconds.

* **Auto-onboarding:** creating a policy provisions a `<tenantId>-llm-routing` ConfigMap.
* **Snapshot before mutate:** live `ACTIVE_MODEL` and replica counts are saved to `status.savedBaseline` in etcd, so the operator is stateless and crash-safe.
* **Soft breach (`>= softThresholdPct`, default 80%):** downgrades to `llmFallbackModel` and shrinks the throttle set by `softReplicaShrinkPct` (default 50%, e.g. `3 → 1`) with no downtime.
* **Hard breach (`>= hardThresholdPct`, default 100%):** shrinks by `hardReplicaShrinkPct` (default 100%, i.e. `0` replicas) and sets `BUDGET_STATE=HARD_THROTTLED`. Critical SLA workloads stay up.
* **Bidirectional recovery (`< softThresholdPct`):** when the cap is raised or a new cycle starts, the exact snapshotted model and replica counts are restored, including workloads discovered mid-breach in `CriticalOnly` mode.

**Guardrail modes (`spec.guardrailMode`)**

| Mode | Throttles | Use when |
|---|---|---|
| `BestEffortShrink` (default) | Only `targetBestEffortDeployments` | You know which workloads are expendable |
| `CriticalOnly` | Every `tenant_id=<tenantId>` Deployment **except** `targetCriticalSLAs` | New tenant workloads should be protected from overspend automatically |

CRD validation (CEL) rejects an empty `targetCriticalSLAs` in `CriticalOnly` (it would freeze the whole tenant) and rejects the *other* mode's list, so switching modes means removing the old list.

```yaml
spec:
  guardrailMode: CriticalOnly
  targetCriticalSLAs: ["team-ml-search-must-not-die"]   # everything else the tenant owns is throttled
```

<details>
<summary><b>Policy reference (<code>spec</code>)</b></summary>

| Field | Default | Purpose |
|---|---|---|
| `tenantId`, `monthlyBudgetUsd` | required | Tenant to meter and its monthly cap |
| `softThresholdPct` / `softReplicaShrinkPct` | `80` / `50` | Utilization that triggers LLM downgrade + partial shrink |
| `hardThresholdPct` / `hardReplicaShrinkPct` | `100` / `100` | Utilization that triggers full throttle (`100` = scale to 0) |
| `llmFallbackModel` | `gpt-4o-mini` | Model written to `<tenantId>-llm-routing` on breach |
| `guardrailMode` | `BestEffortShrink` | `BestEffortShrink` or `CriticalOnly` |
| `targetBestEffortDeployments` | `[]` | Throttle list for `BestEffortShrink` (may be empty for LLM-downgrade-only); must be empty in `CriticalOnly` |
| `targetCriticalSLAs` | `[]` | Allow-list for `CriticalOnly` (required, non-empty); must be empty in `BestEffortShrink` |

</details>

### 4. Stateless telemetry pipeline: `src/telemetry/opencost_collector.py`
Everything is immutable Parquet under `s3://finops-telemetry/raw/<source>/`, and the engine unions all sources.

* **OpenCost collector (`make collect`):** per-tenant, per-pod CPU core-hours, memory GB-hours and OpenCost-priced compute cost (CSV pricing), plus cluster idle cost, from the OpenCost allocation API. One batch per scrape goes to `raw/opencost/` via `AttributionEngine.write_batch()`.
* **Manual Prometheus collector (`make collect-manual`):** `src/telemetry/manual_collector.py` computes CPU/memory usage from Prometheus and writes to `raw/compute/`, priced with the engine's static rates. Kept as a fallback; avoid running it alongside the OpenCost collector or the same pods are counted twice.
* **Simulator events:** the UI spike simulator writes to `raw/simulated-events/` via `ingest_metrics()`, so demo spikes and real scrapes share one pipeline.
* **MinIO in Kind:** `deploy/manifests/minio.yaml` deploys MinIO and a bucket-init Job. Credentials come from a git-ignored `.env`, turned into a `Secret` by `make deploy-minio`.

### 5. Chargeback & budget control UI: `src/ui/app.py`
Streamlit dashboard with:
* **Cost-spike simulator:** normal Spark ETL, runaway `gpt-4o` prompt loops, or Iceberg small-file storms on demand.
* **Live budget control:** edit `monthlyBudgetUsd` or hit **`+$500 Boost`** to patch the `TenantBudgetPolicy` and trigger recovery.
* **Guardrail status:** live `kubectl get tbp -o wide` columns beside the cost breakdown.

<div align="center">
  <img src="docs/assets/streamlit_ui.png" alt="Streamlit chargeback and budget control UI" width="100%" />
</div>

### 6. AI cost copilot: `src/mcp_server/server.py`
An MCP server exposing `get_tenant_spend`, `detect_waste_anomalies` and `simulate_budget_impact`, so you can investigate spend and run what-if forecasts from Cursor, Claude Desktop or Slack bots.

---

## Quickstart

**Prerequisites:** Docker, [Kind](https://kind.sigs.k8s.io), `kubectl`, Helm, Python 3.12+ and [uv](https://docs.astral.sh/uv/).

### 1. Configure credentials
MinIO credentials are never committed (the file is git-ignored):
```bash
cp deploy/manifests/.env.example deploy/manifests/.env
# edit MINIO_ROOT_USER / MINIO_ROOT_PASSWORD
```
`make deploy-minio` turns it into the `minio-credentials` `Secret`, and the Python services read it via `python-dotenv`. Optional overrides: `S3_ENDPOINT_URL` (`http://localhost:9000`), `FINOPS_S3_BUCKET` (`finops-telemetry`), `PROMETHEUS_URL` (`http://localhost:9090`).

### 2. Launch
```bash
make demo
```
This syncs dependencies, creates an isolated Kind cluster (credentials go to `./.kubeconfig`, so `~/.kube/config` stays untouched), applies the CRD and admission policy, deploys MinIO and `kube-prometheus-stack`, applies demo workloads, port-forwards MinIO, starts the operator and opens the dashboard at **http://localhost:8501**.

| Target | What it does |
|---|---|
| `make demo` | Full stack, end to end |
| `make collect` | Scrape Prometheus → Parquet in MinIO (needs a few minutes of pod activity) |
| `make view-stats` | Inspect raw MinIO Parquet + unified unit economics |
| `make stop` | Stop local processes (`kopf`, `streamlit`, port-forwards) |
| `make clean` | `stop` + delete the Kind cluster (telemetry goes with it) |

### 3. Verify admission enforcement
```bash
kubectl --kubeconfig ./.kubeconfig create deployment rogue-job --image=busybox -- sleep 3600
# Error: ValidatingAdmissionPolicy 'require-tenant-id-label' denied request
```

### 4. Watch the full lifecycle
In two extra terminals:
```bash
kubectl --kubeconfig ./.kubeconfig get pods -w                    # A: pods shrink and recover (3 -> 1 -> 0 -> 3)
kubectl --kubeconfig ./.kubeconfig logs -l app=ai-rag-service -f  # B: gpt-4o -> gpt-4o-mini
```

Then, in the Streamlit UI:

1. **Soft guardrail (80%+):** select `team-ml-search`, choose **LLM Prompt Loop Spike (GPT-4o)**, click **Inject Telemetry Event**. Within 15s, A shows `team-ml-search-spark-best-effort` shrinking `3 → 1`, and B flips to `ACTIVE_MODEL=gpt-4o-mini` (`BUDGET_STATE=SOFT_ALERT_DOWNGRADED`).
2. **Hard guardrail (100%+):** inject the spike again to cross the `$250` budget. `spark-best-effort` goes to `0`, while `team-ml-search-must-not-die` stays `3/3 Running`. Follow status with `kubectl --kubeconfig ./.kubeconfig get tbp -w`.
3. **Auto-recovery (`< 80%`):** click **`+$500 Boost`** under *Live Budget Policy Control*, or patch from the CLI:
   ```bash
   kubectl --kubeconfig ./.kubeconfig patch tbp team-ml-search-policy \
     --type=merge -p '{"spec":{"monthlyBudgetUsd": 1000.0}}'
   ```
   Within 15s the pods return to `3/3`, the model returns to `gpt-4o`, and `STATE` goes back to `HEALTHY`.

### 5. Connect the AI copilot (MCP)
Add to Cursor or Claude Desktop:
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
Try: *"Which tenants have Iceberg small-file penalties right now?"* or *"Simulate team-ml-search spend at 3x traffic if we switch to gpt-4o-mini."*

---

## Adding a Collector

Every source (LiteLLM, PyIceberg, OpenCost, Spark/Flink metrics, a billing export…) follows one contract, so a new one never touches the operator, UI or MCP server:

```text
source API ──▶ collector (fetch → DataFrame) ──▶ AttributionEngine.write_batch(prefix, df)
                                                        │  s3://finops-telemetry/raw/<prefix>/batch_*.parquet
                                                        ▼
        SOURCE_SELECTS[prefix] (maps your columns → RAW_COLUMNS) ──▶ raw_usage view ──▶ unit economics
```

**Step 1: copy the template.**
```bash
cp src/telemetry/collector_template.py src/telemetry/litellm_collector.py
```
Set `PREFIX` (e.g. `"llm"`) and implement `fetch()`. Collector rules:

| Rule | Why |
|---|---|
| Include a string `tenant_id` and a UTC timestamp | Attribution joins on tenant; idle cost is bucketed hourly |
| Write only via `AttributionEngine().write_batch(PREFIX, df)` | Shared credentials, endpoint and `batch_<UTC>_<uuid>.parquet` naming |
| Return `None` and write nothing when there is no data | Empty Parquet files break schema inference |
| Never overwrite or delete batches | Keeps replicas and re-runs idempotent |
| Config from env vars; secrets only from env or a K8s `Secret` | Nothing sensitive is committed |

**Step 2: register it in `src/attribution/engine.py`.** The `SELECT` must return **exactly** the `RAW_COLUMNS` (names and types) and read from `{path}`. Sources with no data yet are skipped automatically.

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
A new cost *vector* (not just new columns) also needs the column added to `RAW_COLUMNS` in every entry, plus SQL and rates in `compute_unit_economics()`.

**Step 3: run locally.**
```bash
uv run python -m src.telemetry.litellm_collector   # with port-forwards open
make view-stats                                    # file count and tenant totals should grow
```

**Step 4: schedule in production** as one `CronJob` per source (one failure domain each), reusing the platform image:

<details>
<summary><b>Example CronJob manifest</b></summary>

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
              image: <registry>/kube-finops-guard:<tag>   # see Roadmap: Containerization & Helm
              command: ["python", "-m", "src.telemetry.litellm_collector"]
              env:
                - { name: S3_ENDPOINT_URL, value: "http://minio.default.svc:9000" }
                - { name: MY_SOURCE_URL, value: "http://litellm.default.svc:4000" }
              envFrom:
                - secretRef: { name: minio-credentials }    # S3 credentials
                - secretRef: { name: litellm-credentials }  # source token
```
</details>

**Production checklist**
* **Cadence:** match the source's rate window (Prometheus queries use `[5m]`, so run every 5 minutes).
* **Credentials:** a dedicated S3 user with write access to `raw/<prefix>/` only; read access stays with the operator, UI and MCP identities.
* **Alerting:** alert when no batch lands for 2 intervals. Stale data silently under-reports spend and delays guardrails.
* **Retention:** an S3 lifecycle rule per prefix (e.g. expire after 90 days) and periodic compaction.
* **Cost:** one small file per scrape per source adds up on `LIST` calls. Raise the interval or compact once file counts reach the tens of thousands.

---

## Repository Structure

```text
kube-finops-guard/
├── Makefile                          # Sandbox lifecycle (uv, kind, MinIO, Prometheus, collector)
├── pyproject.toml                    # Python 3.12+ deps & Hatch build config
├── deploy/
│   ├── crds/tenantbudgetpolicy-crd.yaml    # CRD (tbp): budgets, thresholds, guardrailMode
│   ├── policies/require-tenant-label.yaml  # CEL ValidatingAdmissionPolicy
│   └── manifests/                          # demo-workloads, minio, .env.example
├── docs/assets/                      # demo.gif, demo.tape (VHS script), streamlit_ui.png
├── scripts/inspect_telemetry.py        # Inspect raw Parquet + unified unit economics
├── src/
│   ├── attribution/engine.py         # S3 + DuckDB unit economics, SOURCE_SELECTS registry
│   ├── telemetry/                    # opencost_collector.py, manual_collector.py, collector_template.py
│   ├── operator/controller.py        # Kopf reconciliation controller
│   ├── mcp_server/server.py          # FastMCP cost copilot
│   └── ui/app.py                     # Streamlit UI, spike simulator, budget control
└── .github/workflows/quality-checks.yml   # Ruff lint/format + manifest validation
```

---

## Roadmap

**Done**
- [x] Core prototype: CEL admission policy, `TenantBudgetPolicy` CRD, Kopf operator, Streamlit UI, FastMCP server.
- [x] S3/MinIO foundation with `Secret`-based credentials and automated bucket init.
- [x] Prometheus compute collector (`kube-prometheus-stack`) writing Parquet to MinIO, queried statelessly by engine, operator, UI and MCP.

**Next**
- [ ] **LLM & Iceberg telemetry:** LiteLLM `/spend/logs` and PyIceberg `table.inspect.files()` as new [collectors](#adding-a-collector), replacing simulated events.
- [ ] **Containerization & Helm:** multi-stage image (DuckDB `httpfs` pre-installed) and a Helm chart for operator, 5-minute collector `CronJob`, UI and MCP, with least-privilege RBAC.
- [ ] **Guardrail hardening:** cooldown hysteresis against threshold flapping, Spark/Flink CRD scaling, `kopf` peering for leader election, and Prometheus gauges (`finops_tenant_spend_usd`, `finops_budget_utilization_pct`, `finops_guardrail_state`).
- [ ] **Governance & CI:** GitOps-only budget increases (ArgoCD/Flux + `CODEOWNERS`, enforced by a `ValidatingAdmissionPolicy`), a `BudgetIncreaseRequest` CRD with Slack approval cards, and an end-to-end Kind pipeline in GitHub Actions.

<!-- sync check: 2026-12-26 #2 -->
