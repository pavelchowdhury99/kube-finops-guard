# Production Transformation Roadmap (`next-steps.md`)

**Objective:** Transition `kube-finops-guard` from a local single-node sandbox (relying on a local `.duckdb` file and synthetic UI telemetry) into a cloud-native, horizontally scalable Kubernetes FinOps platform backed by S3/MinIO Parquet storage and packaged via Helm.

---

## Current State & Milestone Progress

- [x] **Core Prototype Built:** CEL `ValidatingAdmissionPolicy`, `TenantBudgetPolicy` CRD, `kopf` reconciliation controller, Streamlit UI, and FastMCP server working locally in Kind.
- [x] **Object Storage Foundation:** MinIO deployed in Kind with credentials loaded securely from `deploy/manifests/.env` via Kubernetes `Secret` and automated `finops-telemetry` bucket initialization.
- [x] **Stateless Attribution Pipeline:** Prometheus compute collector writes Parquet batches to S3/MinIO; `AttributionEngine` (in-memory DuckDB + `httpfs`) serves the operator, UI and MCP server. UI simulator events share the same bucket (`raw/simulated-events/`).
- [ ] **LLM & Iceberg Telemetry:** Replace simulated LLM/Iceberg events with LiteLLM `/spend/logs` and PyIceberg manifest inspection in the collector.
- [ ] **In-Cluster Containerization & Helm Packaging:** Packaging the operator, telemetry `CronJob`, UI, and MCP server into a single multi-stage Docker image and Helm chart.
- [ ] **Production Guardrail Hardening:** Adding cooldown hysteresis, Spark/Flink CRD scaling support, leader election, and Prometheus observability metrics.
- [ ] **Enterprise Governance & CI Verification:** Enforcing GitOps immutability on budget caps, Slack approval workflows, and end-to-end Kind integration tests in GitHub Actions.

---

## Phase 1: Stateless Telemetry & S3/MinIO Data Lakehouse
**Goal:** Eliminate local disk dependencies (`data/finops.duckdb`) so any pod in the cluster can independently write and query multi-tenant cost telemetry.

1. **Telemetry Ingestion (`src/telemetry/collector.py`)** *(Prometheus compute done; LiteLLM, Iceberg and row throughput pending)*
   - Scrape container CPU core-hours, memory GB-hours, and pipeline row throughput from Prometheus (`kube-state-metrics` + `cAdvisor`).
   - Fetch per-tenant model token usage and USD spend from LiteLLM `/spend/logs`.
   - Inspect Apache Iceberg table manifests via PyIceberg (`table.inspect.files()`) to detect small-file (`<32 MB`) API overhead without scanning data files.
   - Persist each scrape batch as immutable Parquet files under `s3://finops-telemetry/raw/{compute,llm,iceberg}/` via `AttributionEngine.write_batch()`; register each prefix in `SOURCE_SELECTS` (see README "Adding a New Collector" and `src/telemetry/collector_template.py`).
2. **Stateless Attribution Engine (`src/attribution/engine.py`)**
   - Use in-memory DuckDB (`:memory:`) with `httpfs` to query `read_parquet('s3://finops-telemetry/raw/**/*.parquet')` on demand.
   - Compute direct compute, LLM burn, Iceberg small-file penalties, proportional idle-node overhead, and `cost_per_million_rows_usd`.
3. **Wire Existing Consumers to S3 Engine** *(done)*
   - `src/operator/controller.py`, `src/ui/app.py`, and `src/mcp_server/server.py` call `AttributionEngine().compute_unit_economics()`; no local DuckDB file remains.
   - The Streamlit simulator emits synthetic events via `AttributionEngine.ingest_metrics()`, so demo spikes and real scrapes share one S3 pipeline.

---

## Phase 2: Containerization & Helm Chart Packaging (`/deploy/helm`)
**Goal:** Run the entire platform inside Kubernetes pods with a single `helm install` command instead of local host processes.

1. **Multi-Stage `Dockerfile`**
   - Build a slim Python 3.11+ image using `uv` with DuckDB's `httpfs` extension pre-installed at build time (no runtime internet dependency).
2. **Helm Chart (`deploy/helm/kube-finops-guard/`)**
   - **CRDs & Policies:** Bundle `TenantBudgetPolicy` CRD and the CEL `ValidatingAdmissionPolicy`.
   - **RBAC:** Create a least-privilege `ClusterRole` scoped strictly to `tenantbudgetpolicies`, `deployments` (`get`/`list`, needed by `guardrailMode: CriticalOnly` to discover tenant workloads), `deployments/scale`, `configmaps`, and `clusterkopfpeerings`.
   - **Operator Deployment:** Run `kopf` inside the cluster reading `S3_*` credentials from Kubernetes `Secret`s.
   - **Collector `CronJob`:** Schedule `python -m src.telemetry.collector` every 5 minutes (`*/5 * * * *`) with `concurrencyPolicy: Forbid`.
   - **UI & MCP Services:** Deploy Streamlit UI and FastMCP (over HTTP/SSE transport) behind Kubernetes `Service`s.

---

## Phase 3: Production Guardrail Hardening
**Goal:** Prevent workload instability, support native data-engine CRDs, and ensure high availability for the operator.

1. **Hysteresis & Cooldown Windows**
   - Add `spec.cooldownMinutes` and `status.lastTransitionTime` to `TenantBudgetPolicy` so workloads hovering near the `80%` threshold do not flap rapidly between `gpt-4o` and `gpt-4o-mini`.
2. **Native Spark & Flink CRD Scaling**
   - Extend `src/operator/controller.py` beyond standard `Deployment` replicas to patch `.spec.executor.instances` on `SparkApplication` CRDs and trigger graceful savepoints on `FlinkDeployment` CRDs prior to scaling down.
3. **High Availability & Operator Observability**
   - Enable `kopf` peering for leader election across 2+ operator replicas.
   - Expose a Prometheus `/metrics` endpoint exporting `finops_tenant_spend_usd`, `finops_budget_utilization_pct`, and `finops_guardrail_state` gauges.

---

## Phase 4: FinOps Governance & Automated CI
**Goal:** Prevent unauthorized budget overrides and validate the full self-healing lifecycle automatically on every pull request.

1. **GitOps Budget Cap Protection**
   - Add a CEL `ValidatingAdmissionPolicy` blocking direct `kubectl patch` increases to `spec.monthlyBudgetUsd` unless submitted by the ArgoCD/Flux service account or an approved `BudgetIncreaseRequest` controller.
2. **Alerting & Self-Service Approval Loop**
   - Dispatch Slack webhook notifications when a tenant transitions into `SOFT_ALERT_DOWNGRADED` or `HARD_THROTTLED`.
   - Implement a `BudgetIncreaseRequest` CRD with interactive Slack approval cards for budget owners.
3. **End-to-End Kind CI Pipeline (`.github/workflows/quality-checks.yml`)**
   - Spin up an ephemeral Kind cluster in GitHub Actions, install the Helm chart + MinIO, inject a Parquet cost spike, and assert automated state transitions (`HEALTHY -> SOFT_ALERT_DOWNGRADED -> HARD_THROTTLED -> HEALTHY`).
