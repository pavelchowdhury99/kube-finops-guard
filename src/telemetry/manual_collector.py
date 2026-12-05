"""Scrapes per-tenant compute usage from Prometheus and writes Parquet batches to S3/MinIO."""

import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pandas as pd
from dotenv import load_dotenv

from src.attribution.engine import AttributionEngine

ENV_PATH = Path(__file__).resolve().parents[2] / "deploy" / "manifests" / ".env"
load_dotenv(ENV_PATH)

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")

CPU_QUERY = """
sum by (label_tenant_id, namespace, pod) (
  increase(container_cpu_usage_seconds_total{container!="", image!=""}[5m]) / 3600
) * on(namespace, pod) group_left(label_tenant_id) kube_pod_labels{label_tenant_id!=""}
"""

MEM_QUERY = """
sum by (label_tenant_id, namespace, pod) (
  avg_over_time(container_memory_working_set_bytes{container!="", image!=""}[5m]) / 1073741824 * (5 / 60)
) * on(namespace, pod) group_left(label_tenant_id) kube_pod_labels{label_tenant_id!=""}
"""

IDLE_CAPACITY_QUERY = """
sum(kube_node_status_allocatable{resource="cpu"}) * (5 / 60)
"""


def _query_prom_vector(promql: str) -> dict[tuple[str, str, str], float]:
    resp = httpx.get(
        f"{PROMETHEUS_URL}/api/v1/query", params={"query": promql}, timeout=10.0
    )
    resp.raise_for_status()
    out: dict[tuple[str, str, str], float] = {}
    for item in resp.json()["data"]["result"]:
        m = item["metric"]
        out[(m["label_tenant_id"], m["namespace"], m["pod"])] = float(item["value"][1])
    return out


def _query_prom_scalar(promql: str) -> float:
    resp = httpx.get(
        f"{PROMETHEUS_URL}/api/v1/query", params={"query": promql}, timeout=10.0
    )
    resp.raise_for_status()
    result = resp.json()["data"]["result"]
    return float(result[0]["value"][1]) if result else 0.0


def collect_compute_batch() -> str | None:
    """Collect one 5-minute compute batch; return its S3 URI, or None if no tenant-labelled pods."""
    ts = datetime.now(UTC)
    cpu_map = _query_prom_vector(CPU_QUERY)
    mem_map = _query_prom_vector(MEM_QUERY)
    cluster_cpu_cap_hrs = _query_prom_scalar(IDLE_CAPACITY_QUERY)

    keys = sorted(set(cpu_map) | set(mem_map))
    if not keys:
        return None

    rows = [
        {
            "timestamp": ts,
            "tenant_id": tenant_id,
            "namespace": namespace,
            "pod": pod,
            "cpu_core_hours": cpu_map.get((tenant_id, namespace, pod), 0.0),
            "mem_gb_hours": mem_map.get((tenant_id, namespace, pod), 0.0),
            "cluster_cpu_capacity_hours": cluster_cpu_cap_hrs,
        }
        for (tenant_id, namespace, pod) in keys
    ]

    return AttributionEngine().write_batch("compute", pd.DataFrame(rows))


if __name__ == "__main__":
    written = collect_compute_batch()
    print(f"Persisted telemetry batch: {written}")
