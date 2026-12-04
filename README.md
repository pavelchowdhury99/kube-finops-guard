<div align="center">

# kube-finops-guard


**A Kubernetes-native FinOps, Chargeback, and Self-Healing Budget Governance Engine for Multi-Tenant Data & AI Platforms.** 

[![Quality & Manifest Checks](https://img.shields.io/github/actions/workflow/status/pavelchowdhury99/kube-finops-guard/quality-checks.yml?style=for-the-badge&logo=githubactions&logoColor=white&label=Quality%20%26%20Manifest%20Checks)](https://github.com/pavelchowdhury99/kube-finops-guard/actions/workflows/quality-checks.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Operator-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-Unit%20Economics-FFF000?style=for-the-badge&logo=duckdb&logoColor=black)
![Apache Iceberg](https://img.shields.io/badge/Apache%20Iceberg-FinOps-1E90FF?style=for-the-badge)
![FastMCP](https://img.shields.io/badge/MCP-AI%20Cost%20Copilot-10B981?style=for-the-badge)

[Architecture](#architecture--closed-loop-control-plane) • [Live Demo](#live-self-healing-guardrails-demo) • [Key Capabilities](#key-capabilities) • [Quickstart Demo](#quickstart-local-sandbox-demo) • [Production Roadmap](#production-architecture-roadmap)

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
    subgraph L1["1. Zero-Trust Admission & Telemetry"]
        direction LR
        VAP["<b>ValidatingAdmissionPolicy</b><br/>Enforces mandatory <code>tenant_id</code> label"]
        TEL["<b>Telemetry Sources</b><br/>Prometheus / OpenCost • LLM Gateway • Iceberg Metadata"]
    end

    subgraph L2["2. Unit Economics Engine (DuckDB)"]
        DDB["<b>Multi-Vector Cost Attribution SQL</b><br/>• Direct Compute (CPU/Mem hrs) + LLM Token Spend<br/>• Iceberg Small-File API Penalty (&lt;32MB S3/GCS tax)<br/>• Proportional Idle Split + Business Unit Cost ($/1M rows)"]
    end

    subgraph L3["3. Self-Healing K8s Operator (Kopf)"]
        direction TB
        TBP["<b>TenantBudgetPolicy (CRD)</b><br/>15s Reconciliation Loop + etcd Snapshot"]
        SOFT["<b>&ge; 80% Soft Breach</b><br/>Downgrade LLM (gpt-4o &rarr; mini)<br/>Shrink Best-Effort Replicas 50%"]
        HARD["<b>&ge; 100% Hard Breach</b><br/>Scale Best-Effort Replicas to 0<br/>Protect Critical SLA Workloads"]
        HEAL["<b>&lt; 80% Auto-Recovery</b><br/>Restore Exact Model &amp; Replica Snapshot"]

        TBP --> SOFT
        TBP --> HARD
        TBP --> HEAL
    end

    subgraph L4["4. AI Cost Copilot (FastMCP)"]
        MCP["<b>Natural-Language FinOps Server</b><br/>Cursor • Claude Desktop • Slack<br/>• <code>get_tenant_spend()</code><br/>• <code>detect_waste_anomalies()</code><br/>• <code>simulate_budget_impact()</code>"]
    end

    VAP --> DDB
    TEL --> DDB
    DDB --> TBP
    DDB --> MCP
```

---

## Key Capabilities

### 1. True Multi-Tenant Unit Economics (`src/attribution/engine.py`)
Raw cloud invoices obscure shared infrastructure waste. The concurrency-safe DuckDB analytical engine computes four distinct cost vectors per tenant and pipeline:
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
* **Soft Breach (`>= softThresholdPct`, default `80%`):** Downgrades `ACTIVE_MODEL` to `llmFallbackModel` (`gpt-4o-mini`) and shrinks `targetBestEffortDeployments` replicas by `softReplicaShrinkPct` (default `50%`, e.g., `3 -> 1` replica) with zero service downtime.
* **Hard Breach (`>= hardThresholdPct`, default `100%`):** Shrinks `targetBestEffortDeployments` replicas by `hardReplicaShrinkPct` (default `100%`, scaling down to `0` replicas) and sets `BUDGET_STATE=HARD_THROTTLED`, while leaving critical SLA workloads (`must-not-die`) untouched.
* **Bidirectional Auto-Recovery (`< softThresholdPct`):** When a budget cap is raised (or a new billing cycle begins), the operator automatically restores the exact snapshotted LLM model and original pod replica counts.

### 4. Interactive Chargeback & Budget Control UI (`src/ui/app.py`)
A Streamlit dashboard featuring:
* **Cost-Spike Simulator:** Inject normal Spark ETL, runaway `gpt-4o` prompt loops, or uncompacted Iceberg small-file storms on demand.
* **Live Budget Policy Control:** Adjust `monthlyBudgetUsd` in real time or click **`+$500 Boost`** in the sidebar to patch the Kubernetes `TenantBudgetPolicy` and trigger auto-recovery live.
* **Real-Time Guardrail Status:** Displays live `kubectl get tbp -o wide` status columns directly below unit-economics cost breakdowns.

<div align="center">
  <img src="docs/assets/streamlit_ui.png" alt="Interactive Chargeback and Budget Control Streamlit UI" width="100%" />
</div>

### 5. AI Cost Copilot (`src/mcp_server/server.py`)
Exposes FinOps telemetry via the **Model Context Protocol (MCP)** (`get_tenant_spend`, `detect_waste_anomalies`, `simulate_budget_impact`) so engineers can investigate spend anomalies and run what-if forecasts directly inside Cursor, Claude Desktop, or Slack bots.

---

## Repository Structure

```text
kube-finops-guard/
├── Makefile                                  # One-command sandbox lifecycle (uv + kind)
├── pyproject.toml                            # Python 3.11+ dependencies & Hatch build config
├── docs/
│   └── assets/
│       ├── demo.gif                          # Live self-healing K8s guardrail recording
│       ├── demo.tape                         # VHS terminal recording script
│       └── streamlit_ui.png                  # Streamlit chargeback & budget control UI
├── deploy/
│   ├── crds/
│   │   └── tenantbudgetpolicy-crd.yaml       # CustomResourceDefinition (`tbp`) with printer columns
│   ├── policies/
│   │   └── require-tenant-label.yaml         # Native CEL ValidatingAdmissionPolicy
│   └── manifests/
│       └── demo-workloads.yaml               # Best-effort, critical-SLA & live RAG workloads
├── src/
│   ├── attribution/
│   │   └── engine.py                         # DuckDB unit economics & idle allocation SQL
│   ├── operator/
│   │   └── controller.py                     # Self-healing Kopf K8s reconciliation controller
│   ├── mcp_server/
│   │   └── server.py                         # FastMCP server for AI cost debugging
│   └── ui/
│       └── app.py                            # Streamlit Chargeback UI, Spike Simulator & Budget Control
└── data/                                     # Local DuckDB state volume
```

---

## Quickstart: Local Sandbox Demo

### Prerequisites
* **Docker** (running locally)
* **Kind** (`brew install kind`) & **kubectl**
* **Python 3.11+** & **[uv](https://astral.sh)** (Astral's high-performance Python package and project manager)

### 1. Launch the Stack
`make demo` syncs dependencies via `uv`, creates an isolated local Kind cluster (saving credentials to `./.kubeconfig` so your existing `~/.kube/config` remains untouched), applies the CRD, admission policy, and workloads, starts the operator, and opens the Streamlit dashboard:

```bash
make demo
```
Open **`http://localhost:8501`** in your browser.

### 2. Verify Admission Enforcement
Confirm Kubernetes blocks untagged workloads at the front door:
```bash
kubectl --kubeconfig ./.kubeconfig create deployment rogue-job --image=busybox -- sleep 3600
# Error: ValidatingAdmissionPolicy 'require-tenant-id-label' denied request
```

### 3. Watch Live Pod Shrinking, Model Switching & Auto-Recovery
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

### 4. Connect the AI Cost Copilot (MCP)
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

### 5. Tear Down
Stop local processes (`kopf` and `streamlit`), delete the Kind cluster, and wipe local DuckDB state:
```bash
make clean
```

---

## Production Architecture Roadmap

* **Telemetry Ingestion:** Replace the synthetic UI simulator with a 5-minute Kubernetes CronJob scraping Prometheus + OpenCost (node-level Spot/On-Demand pricing), LiteLLM gateway logs, and PyIceberg catalog manifest tables.
* **Storage Backend:** Persist raw telemetry to an Apache Iceberg table on S3/GCS and query it directly from stateless Operator and MCP replicas via DuckDB's `iceberg_scan()` extension.
* **Observability Stack:** Deploy `kube-prometheus-stack` and `loki-stack` with Prometheus Gauge metrics exported from `src/operator/controller.py` for unified Grafana dashboards.
* **Budget Increase Approval Mechanism:** Replace direct `kubectl patch` / UI budget boosts with a two-tier FinOps governance workflow:
  * **GitOps PR & CODEOWNERS Gate:** Manage `TenantBudgetPolicy` manifests in Git synced via ArgoCD/Flux, requiring FinOps/Engineering Director `CODEOWNERS` approval on pull requests that raise `monthlyBudgetUsd` (enforced by a `ValidatingAdmissionPolicy` blocking direct non-GitOps edits).
  * **Self-Service `BudgetIncreaseRequest` CRD + Slack Approval:** Introduce a `BudgetIncreaseRequest` custom resource that posts an interactive Slack approval card (showing current burn rate, root-cause anomaly summary, and projected ROI) to budget owners—automatically patching `TenantBudgetPolicy.spec.monthlyBudgetUsd` only once an authorized approver signs off.
