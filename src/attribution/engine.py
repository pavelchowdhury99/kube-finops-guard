"""Stateless unit-economics engine: Parquet telemetry on S3/MinIO, queried via in-memory DuckDB."""

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import s3fs
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parents[2] / "deploy" / "manifests" / ".env"
load_dotenv(ENV_PATH)

# Illustrative unit rates (USD); replace with real billing data in production.
CPU_CORE_HR_RATE = 0.048
MEM_GB_HR_RATE = 0.0064
CLUSTER_TOTAL_HOURLY_COST = 12.50
S3_API_10K_REQ_RATE = 0.005

LLM_RATES = {
    "gpt-4o": {"in": 2.50 / 1e6, "out": 10.00 / 1e6},
    "gpt-4o-mini": {"in": 0.15 / 1e6, "out": 0.60 / 1e6},
    "claude-3-5-sonnet": {"in": 3.00 / 1e6, "out": 15.00 / 1e6},
}

RAW_COLUMNS = [
    "ts",
    "tenant_id",
    "pipeline_name",
    "workload_type",
    "cpu_core_hrs",
    "mem_gb_hrs",
    "llm_model",
    "prompt_tokens",
    "completion_tokens",
    "iceberg_file_count",
    "iceberg_avg_file_mb",
    "rows_processed",
    "compute_cost_usd",  # NULL unless the source prices compute itself (OpenCost)
]


# Source registry: one entry per collector, keyed by its S3 prefix (`raw/<prefix>/*.parquet`).
# Each SELECT must return exactly the RAW_COLUMNS below (same names/types) and read from `{path}`.
# See "Production Guide: Adding a New Collector" in the README.
SOURCE_SELECTS: dict[str, str] = {
    "opencost": """
        SELECT
            CAST(timestamp AS TIMESTAMP) AS ts,
            CAST(tenant_id AS VARCHAR) AS tenant_id,
            COALESCE(regexp_replace(pod, '-[a-z0-9]{{8,10}}-[a-z0-9]{{5}}$', ''), 'k8s-workload') AS pipeline_name,
            'k8s-pod' AS workload_type,
            CAST(COALESCE(cpu_core_hours, 0.0) AS DOUBLE) AS cpu_core_hrs,
            CAST(COALESCE(mem_gb_hours, 0.0) AS DOUBLE) AS mem_gb_hrs,
            'none' AS llm_model,
            CAST(0 AS BIGINT) AS prompt_tokens,
            CAST(0 AS BIGINT) AS completion_tokens,
            CAST(0 AS BIGINT) AS iceberg_file_count,
            CAST(0.0 AS DOUBLE) AS iceberg_avg_file_mb,
            CAST(0 AS BIGINT) AS rows_processed,
            CAST(compute_cost_usd AS DOUBLE) AS compute_cost_usd
        FROM read_parquet('{path}')
    """,
    "compute": """
        SELECT
            CAST(timestamp AS TIMESTAMP) AS ts,
            CAST(tenant_id AS VARCHAR) AS tenant_id,
            COALESCE(regexp_replace(pod, '-[a-z0-9]{{8,10}}-[a-z0-9]{{5}}$', ''), 'k8s-workload') AS pipeline_name,
            'k8s-pod' AS workload_type,
            CAST(COALESCE(cpu_core_hours, 0.0) AS DOUBLE) AS cpu_core_hrs,
            CAST(COALESCE(mem_gb_hours, 0.0) AS DOUBLE) AS mem_gb_hrs,
            'none' AS llm_model,
            CAST(0 AS BIGINT) AS prompt_tokens,
            CAST(0 AS BIGINT) AS completion_tokens,
            CAST(0 AS BIGINT) AS iceberg_file_count,
            CAST(0.0 AS DOUBLE) AS iceberg_avg_file_mb,
            CAST(0 AS BIGINT) AS rows_processed,
            CAST(NULL AS DOUBLE) AS compute_cost_usd
        FROM read_parquet('{path}')
    """,
    "simulated-events": """
        SELECT
            CAST(ts AS TIMESTAMP) AS ts,
            CAST(tenant_id AS VARCHAR) AS tenant_id,
            CAST(COALESCE(pipeline_name, 'default-pipeline') AS VARCHAR) AS pipeline_name,
            CAST(COALESCE(workload_type, 'batch') AS VARCHAR) AS workload_type,
            CAST(COALESCE(cpu_core_hrs, 0.0) AS DOUBLE) AS cpu_core_hrs,
            CAST(COALESCE(mem_gb_hrs, 0.0) AS DOUBLE) AS mem_gb_hrs,
            CAST(COALESCE(llm_model, 'none') AS VARCHAR) AS llm_model,
            CAST(COALESCE(prompt_tokens, 0) AS BIGINT) AS prompt_tokens,
            CAST(COALESCE(completion_tokens, 0) AS BIGINT) AS completion_tokens,
            CAST(COALESCE(iceberg_file_count, 0) AS BIGINT) AS iceberg_file_count,
            CAST(COALESCE(iceberg_avg_file_mb, 0.0) AS DOUBLE) AS iceberg_avg_file_mb,
            CAST(COALESCE(rows_processed, 0) AS BIGINT) AS rows_processed,
            CAST(NULL AS DOUBLE) AS compute_cost_usd
        FROM read_parquet('{path}')
    """,
}


def _sql_quote(value: str | None) -> str:
    """Render a value as a single-quoted SQL string literal."""
    return "'" + (value or "").replace("'", "''") + "'"


class AttributionEngine:
    def __init__(self):
        self.raw_endpoint = os.getenv("S3_ENDPOINT_URL", "http://localhost:9000")
        self.s3_endpoint = self.raw_endpoint.replace("http://", "").replace(
            "https://", ""
        )
        self.use_ssl = self.raw_endpoint.startswith("https://")
        self.access_key = os.getenv("MINIO_ROOT_USER")
        self.secret_key = os.getenv("MINIO_ROOT_PASSWORD")
        self.bucket = os.getenv("FINOPS_S3_BUCKET", "finops-telemetry")

    def _get_s3_fs(self) -> s3fs.S3FileSystem:
        return s3fs.S3FileSystem(
            key=self.access_key,
            secret=self.secret_key,
            client_kwargs={"endpoint_url": self.raw_endpoint},
        )

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(":memory:")
        con.execute("INSTALL httpfs; LOAD httpfs;")
        # DuckDB SET statements cannot be parameterised, so escape single quotes.
        endpoint, key, secret = (
            _sql_quote(v) for v in (self.s3_endpoint, self.access_key, self.secret_key)
        )
        con.execute(f"""
            SET s3_endpoint={endpoint};
            SET s3_access_key_id={key};
            SET s3_secret_access_key={secret};
            SET s3_use_ssl={"true" if self.use_ssl else "false"};
            SET s3_url_style='path';
        """)
        return con

    def write_batch(self, prefix: str, df: pd.DataFrame) -> str:
        """Write one immutable Parquet batch to `s3://<bucket>/raw/<prefix>/` and return its URI.

        Shared by every collector so batch naming and credentials stay identical.
        `prefix` must be a key of SOURCE_SELECTS or the engine will not read the batch.
        """
        ts_tag = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = (
            f"{self.bucket}/raw/{prefix}/batch_{ts_tag}_{uuid.uuid4().hex[:8]}.parquet"
        )
        with self._get_s3_fs().open(path, "wb") as f:
            pq.write_table(pa.Table.from_pandas(df), f)
        return f"s3://{path}"

    def ingest_metrics(self, records: list[dict]) -> None:
        """Persist simulated UI telemetry events (`raw/simulated-events/`)."""
        if not records:
            return
        df = pd.DataFrame(records)
        for col in RAW_COLUMNS:
            if col not in df.columns:
                df[col] = None
        self.write_batch("simulated-events", df[RAW_COLUMNS])

    def _register_raw_usage_view(self, con: duckdb.DuckDBPyConnection) -> bool:
        """Create the unified `raw_usage` view over every registered source that has data."""
        fs = self._get_s3_fs()
        sources = [
            select_sql.format(path=f"s3://{self.bucket}/raw/{prefix}/*.parquet")
            for prefix, select_sql in SOURCE_SELECTS.items()
            if fs.glob(f"{self.bucket}/raw/{prefix}/*.parquet")
        ]
        if not sources:
            return False

        union_sql = " UNION ALL ".join(sources)
        con.execute(f"CREATE OR REPLACE TEMP VIEW raw_usage AS {union_sql};")
        return True

    def compute_unit_economics(self) -> pd.DataFrame:
        empty_cols = [
            "tenant_id",
            "pipeline_name",
            "direct_compute_usd",
            "llm_usd",
            "storage_penalty_usd",
            "shared_idle_usd",
            "total_cost_usd",
            "cost_per_million_rows_usd",
        ]
        con = self._connect()
        try:
            if not self._register_raw_usage_view(con):
                return pd.DataFrame(columns=empty_cols)

            query = f"""
            WITH base_costs AS (
                SELECT
                    tenant_id,
                    pipeline_name,
                    SUM(COALESCE(compute_cost_usd, cpu_core_hrs * {CPU_CORE_HR_RATE} + mem_gb_hrs * {MEM_GB_HR_RATE})) AS direct_compute_usd,
                    SUM(
                        CASE llm_model
                            WHEN 'gpt-4o' THEN prompt_tokens * {LLM_RATES["gpt-4o"]["in"]} + completion_tokens * {LLM_RATES["gpt-4o"]["out"]}
                            WHEN 'gpt-4o-mini' THEN prompt_tokens * {LLM_RATES["gpt-4o-mini"]["in"]} + completion_tokens * {LLM_RATES["gpt-4o-mini"]["out"]}
                            WHEN 'claude-3-5-sonnet' THEN prompt_tokens * {LLM_RATES["claude-3-5-sonnet"]["in"]} + completion_tokens * {LLM_RATES["claude-3-5-sonnet"]["out"]}
                            ELSE 0
                        END
                    ) AS llm_usd,
                    SUM(
                        CASE WHEN iceberg_avg_file_mb > 0 AND iceberg_avg_file_mb < 32.0
                        THEN (iceberg_file_count / 10000.0) * {S3_API_10K_REQ_RATE} * (32.0 / iceberg_avg_file_mb)
                        ELSE 0 END
                    ) AS storage_penalty_usd,
                    SUM(rows_processed) AS total_rows
                FROM raw_usage
                GROUP BY 1, 2
            ),
            cluster_totals AS (
                SELECT
                    (SELECT SUM(direct_compute_usd) FROM base_costs) AS total_allocated_compute,
                    COUNT(DISTINCT DATE_TRUNC('hour', ts)) * {CLUSTER_TOTAL_HOURLY_COST} AS total_infra_bill
                FROM raw_usage
            )
            SELECT
                b.tenant_id,
                b.pipeline_name,
                ROUND(b.direct_compute_usd, 2) AS direct_compute_usd,
                ROUND(b.llm_usd, 2) AS llm_usd,
                ROUND(b.storage_penalty_usd, 2) AS storage_penalty_usd,
                ROUND(
                    GREATEST(c.total_infra_bill - c.total_allocated_compute, 0) *
                    (b.direct_compute_usd / NULLIF(c.total_allocated_compute, 0)),
                2) AS shared_idle_usd,
                ROUND(
                    b.direct_compute_usd + b.llm_usd + b.storage_penalty_usd +
                    GREATEST(c.total_infra_bill - c.total_allocated_compute, 0) *
                    (b.direct_compute_usd / NULLIF(c.total_allocated_compute, 0)),
                2) AS total_cost_usd,
                CASE WHEN b.total_rows > 0
                    THEN ROUND((b.direct_compute_usd + b.llm_usd) / (b.total_rows / 1000000.0), 4)
                    ELSE 0
                END AS cost_per_million_rows_usd
            FROM base_costs b
            CROSS JOIN cluster_totals c
            ORDER BY total_cost_usd DESC;
            """
            return con.execute(query).df()
        finally:
            con.close()
