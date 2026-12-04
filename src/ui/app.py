import subprocess
from datetime import UTC, datetime

import kubernetes
import plotly.express as px
import streamlit as st
import urllib3
from kubernetes.client.rest import ApiException

from src.attribution.engine import AttributionEngine

K8S_ERRORS = (
    ApiException,
    kubernetes.config.ConfigException,
    urllib3.exceptions.HTTPError,
    OSError,
)

st.set_page_config(
    page_title="kube-finops-guard | K8s Data & AI Chargeback", layout="wide"
)
engine = AttributionEngine()


def _get_custom_objects_api():
    try:
        kubernetes.config.load_incluster_config()
    except kubernetes.config.ConfigException:
        kubernetes.config.load_kube_config()
    return kubernetes.client.CustomObjectsApi()


st.title("kube-finops-guard: K8s Data & AI FinOps Engine")

# ==============================================================================
# SIDEBAR 1: SYNTHETIC COST-SPIKE SIMULATOR
# ==============================================================================
st.sidebar.header("1. Cost-Spike Simulator")
tenant = st.sidebar.selectbox(
    "Target Tenant", ["team-ml-search", "team-data-eng", "team-growth-ai"]
)
spike_type = st.sidebar.radio(
    "Inject Workload Event",
    [
        "Normal Spark ETL + Batch Inference",
        "LLM Prompt Loop Spike (GPT-4o)",
        "Uncompacted Iceberg Small-File Storm",
    ],
)

if st.sidebar.button(
    "Inject Telemetry Event", type="primary", use_container_width=True
):
    now = datetime.now(UTC)
    if spike_type == "Normal Spark ETL + Batch Inference":
        record = {
            "ts": now,
            "tenant_id": tenant,
            "pipeline_name": "daily-feature-backfill",
            "workload_type": "spark",
            "cpu_core_hrs": 40.0,
            "mem_gb_hrs": 160.0,
            "llm_model": "gpt-4o-mini",
            "prompt_tokens": 200_000,
            "completion_tokens": 50_000,
            "iceberg_file_count": 120,
            "iceberg_avg_file_mb": 128.0,
            "rows_processed": 15_000_000,
        }
    elif spike_type == "LLM Prompt Loop Spike (GPT-4o)":
        record = {
            "ts": now,
            "tenant_id": tenant,
            "pipeline_name": "rag-agent-reranker",
            "workload_type": "llm-gateway",
            "cpu_core_hrs": 12.0,
            "mem_gb_hrs": 32.0,
            "llm_model": "gpt-4o",
            "prompt_tokens": 45_000_000,
            "completion_tokens": 12_000_000,
            "iceberg_file_count": 0,
            "iceberg_avg_file_mb": 0.0,
            "rows_processed": 500_000,
        }
    else:
        record = {
            "ts": now,
            "tenant_id": tenant,
            "pipeline_name": "cdc-streaming-ingest",
            "workload_type": "flink",
            "cpu_core_hrs": 25.0,
            "mem_gb_hrs": 64.0,
            "llm_model": "none",
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "iceberg_file_count": 480_000,
            "iceberg_avg_file_mb": 0.4,
            "rows_processed": 2_000_000,
        }
    engine.ingest_metrics([record])
    st.sidebar.success(f"Ingested {spike_type} for {tenant}!")

# ==============================================================================
# SIDEBAR 2: LIVE K8S BUDGET ADJUSTER (TESTS AUTO-RECOVERY)
# ==============================================================================
st.sidebar.divider()
st.sidebar.header("2. Live Budget Policy Control")

policy_name = f"{tenant}-policy"
current_budget = 250.0
try:
    api = _get_custom_objects_api()
    policy_obj = api.get_namespaced_custom_object(
        group="finops.costallocator.io",
        version="v1alpha1",
        namespace="default",
        plural="tenantbudgetpolicies",
        name=policy_name,
    )
    current_budget = float(policy_obj["spec"].get("monthlyBudgetUsd", 250.0))
except K8S_ERRORS:
    pass

new_budget = st.sidebar.number_input(
    f"Monthly Budget for `{tenant}` ($)",
    min_value=50.0,
    max_value=50_000.0,
    value=current_budget,
    step=50.0,
)

col_btn1, col_btn2 = st.sidebar.columns(2)
update_clicked = col_btn1.button("Apply Budget", use_container_width=True)
boost_clicked = col_btn2.button("+$500 Boost", use_container_width=True)

if update_clicked or boost_clicked:
    target_budget = (current_budget + 500.0) if boost_clicked else float(new_budget)
    try:
        api = _get_custom_objects_api()
        api.patch_namespaced_custom_object(
            group="finops.costallocator.io",
            version="v1alpha1",
            namespace="default",
            plural="tenantbudgetpolicies",
            name=policy_name,
            body={"spec": {"monthlyBudgetUsd": target_budget}},
        )
        st.sidebar.success(
            f"Patched `{policy_name}` budget to **${target_budget:,.2f}**! Operator will reconcile within 15s."
        )
    except ApiException as e:
        st.sidebar.error(
            f"Could not find `{policy_name}` in default namespace (HTTP {e.status})."
        )
    except K8S_ERRORS as e:
        st.sidebar.error(f"Kubernetes connection error: {e}")

# ==============================================================================
# MAIN DASHBOARD: UNIT ECONOMICS & GUARDRAILS
# ==============================================================================
df = engine.compute_unit_economics()

if df.empty:
    st.info("No telemetry ingested yet. Use the sidebar simulator to inject workloads.")
else:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Allocated Spend", f"${df['total_cost_usd'].sum():,.2f}")
    c2.metric("LLM Token Spend", f"${df['llm_usd'].sum():,.2f}")
    c3.metric("Small-File Penalties", f"${df['storage_penalty_usd'].sum():,.2f}")
    c4.metric("Shared Idle Overhead", f"${df['shared_idle_usd'].sum():,.2f}")

    st.subheader("Unit Economics & Chargeback Breakdown")
    fig = px.bar(
        df,
        x="tenant_id",
        y=["direct_compute_usd", "llm_usd", "storage_penalty_usd", "shared_idle_usd"],
        title="Cost Attribution by Category (USD)",
        barmode="stack",
    )
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(df, use_container_width=True)

header_col, refresh_col = st.columns([5, 1])
header_col.subheader("Live Kubernetes TenantBudgetPolicy Guardrails")
refresh_col.button("Refresh Status", use_container_width=True)

try:
    out = subprocess.check_output(
        ["kubectl", "get", "tbp", "-o", "wide"],
        text=True,
    )
    st.code(out, language="text")
except (OSError, subprocess.CalledProcessError):
    st.caption(
        "Connect a Kind cluster via `make demo` to view live CRD enforcement states."
    )
