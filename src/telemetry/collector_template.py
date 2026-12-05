"""TEMPLATE: copy this file to `src/telemetry/<source>_collector.py` to add a new collector.

Checklist (full guide: README -> "Production Guide: Adding a New Collector"):
  1. Rename PREFIX and implement `fetch()` for your source.
  2. Map the result to a DataFrame with `tenant_id` + a timestamp + your metric columns.
  3. Register `PREFIX` in `SOURCE_SELECTS` (src/attribution/engine.py) to map columns -> RAW_COLUMNS.
  4. Run it on a schedule (make target now, Kubernetes CronJob in production).

This file is intentionally not wired into anything and is safe to leave unmodified.
"""

import os
from datetime import UTC, datetime

import httpx
import pandas as pd

from src.attribution.engine import AttributionEngine  # also loads deploy/manifests/.env

PREFIX = "my-source"  # -> s3://<bucket>/raw/my-source/batch_*.parquet
SOURCE_URL = os.getenv(
    "MY_SOURCE_URL", "http://localhost:8080"
)  # config via env, never hardcode secrets
SOURCE_TOKEN = os.getenv(
    "MY_SOURCE_TOKEN"
)  # secrets come from the environment / K8s Secret only


def fetch() -> list[dict]:
    """Pull raw records from the source. Each record must carry a tenant identifier."""
    headers = {"Authorization": f"Bearer {SOURCE_TOKEN}"} if SOURCE_TOKEN else {}
    resp = httpx.get(f"{SOURCE_URL}/usage", headers=headers, timeout=10.0)
    resp.raise_for_status()
    return resp.json()


def collect_batch() -> str | None:
    """Collect one batch; return its S3 URI, or None when there is nothing to write."""
    records = fetch()
    if not records:
        return None  # never write empty batches

    now = datetime.now(UTC)
    df = pd.DataFrame(
        {
            "timestamp": now,
            "tenant_id": [str(r["tenant"]) for r in records],
            # ...your metric columns; units must match what the SOURCE_SELECTS entry expects
            "value": [float(r["value"]) for r in records],
        }
    )
    return AttributionEngine().write_batch(PREFIX, df)


if __name__ == "__main__":
    print(f"Persisted telemetry batch: {collect_batch()}")
