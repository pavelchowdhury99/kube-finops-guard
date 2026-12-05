"""Scrapes per-tenant, per-pod compute costs from OpenCost (backed by local CSV pricing) and writes Parquet batches to S3/MinIO."""

import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pandas as pd
from dotenv import load_dotenv

from src.attribution.engine import AttributionEngine

ENV_PATH = Path(__file__).resolve().parents[2] / "deploy" / "manifests" / ".env"
load_dotenv(ENV_PATH)

OPENCOST_URL = os.getenv("OPENCOST_URL", "http://localhost:9003")


def collect_opencost_batch(price_multiplier: float = 1.0) -> str | None:
    """Collect one 5-minute OpenCost allocation batch; return its S3 URI, or None if no data."""
    ts = datetime.now(UTC)
    resp = httpx.get(
        f"{OPENCOST_URL}/allocation/compute",
        params={
            "window": "5m",
            "aggregate": "label:tenant_id,pod",
            "includeIdle": "true",
        },
        timeout=10.0,
    )
    resp.raise_for_status()

    data = resp.json().get("data", [])
    allocations = data[0] if data else {}
    if not allocations:
        return None

    rows = []
    idle_cost_usd = 0.0

    # First pass: capture cluster-wide idle cost reported by OpenCost
    for key, metrics in allocations.items():
        if key == "__idle__":
            idle_cost_usd = float(metrics.get("totalCost", 0.0)) * price_multiplier

    # Second pass: extract tenant-labelled pods (skip __unallocated__ and __idle__)
    for key, metrics in allocations.items():
        if key.startswith("__"):
            continue

        # Aggregate key format from OpenCost: "<tenant_id>/<pod_name>"
        parts = key.split("/", 1)
        tenant_id = parts[0]
        pod = parts[1] if len(parts) > 1 else "k8s-workload"

        if not tenant_id or tenant_id == "__unallocated__":
            continue

        cpu_cost = float(metrics.get("cpuCost", 0.0)) * price_multiplier
        ram_cost = float(metrics.get("ramCost", 0.0)) * price_multiplier
        gpu_cost = float(metrics.get("gpuCost", 0.0)) * price_multiplier
        pv_cost = float(metrics.get("pvCost", 0.0)) * price_multiplier

        rows.append(
            {
                "timestamp": ts,
                "tenant_id": tenant_id,
                "pod": pod,
                "cpu_core_hours": float(metrics.get("cpuCoreHours", 0.0)),
                "mem_gb_hours": float(metrics.get("ramByteHours", 0.0)) / (1024**3),
                "compute_cost_usd": cpu_cost + ram_cost + gpu_cost + pv_cost,
                "cluster_idle_cost_usd": idle_cost_usd,
            }
        )

    if not rows:
        return None

    return AttributionEngine().write_batch("opencost", pd.DataFrame(rows))


if __name__ == "__main__":
    # Supports simulation multiplier via env var (e.g. SIMULATE_PRICE_MULTIPLIER=3.0)
    multiplier = float(os.getenv("SIMULATE_PRICE_MULTIPLIER", "1.0"))
    written = collect_opencost_batch(price_multiplier=multiplier)
    print(f"Persisted OpenCost telemetry batch: {written}")
