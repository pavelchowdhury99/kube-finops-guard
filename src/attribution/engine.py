import os
import time

import duckdb
import pandas as pd

DB_PATH = os.getenv("MTCA_DB_PATH", "data/cost_allocator.duckdb")

CPU_CORE_HR_RATE = 0.048
MEM_GB_HR_RATE = 0.0064
CLUSTER_TOTAL_HOURLY_COST = 12.50
S3_API_10K_REQ_RATE = 0.005

LLM_RATES = {
    "gpt-4o": {"in": 2.50 / 1e6, "out": 10.00 / 1e6},
    "gpt-4o-mini": {"in": 0.15 / 1e6, "out": 0.60 / 1e6},
    "claude-3-5-sonnet": {"in": 3.00 / 1e6, "out": 15.00 / 1e6},
}


class AttributionEngine:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_schema()

    def _connect(self, read_only: bool = False):
        # Retry briefly if another process is mid-write (takes <10ms)
        for attempt in range(10):
            try:
                return duckdb.connect(self.db_path, read_only=read_only)
            except duckdb.IOException:
                if attempt == 9:
                    raise
                time.sleep(0.05)

    def _init_schema(self):
        with self._connect(read_only=False) as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS raw_usage (
                    ts TIMESTAMP,
                    tenant_id VARCHAR,
                    pipeline_name VARCHAR,
                    workload_type VARCHAR,
                    cpu_core_hrs DOUBLE,
                    mem_gb_hrs DOUBLE,
                    llm_model VARCHAR,
                    prompt_tokens BIGINT,
                    completion_tokens BIGINT,
                    iceberg_file_count BIGINT,
                    iceberg_avg_file_mb DOUBLE,
                    rows_processed BIGINT
                );
            """)

    def ingest_metrics(self, records: list[dict]):
        df = pd.DataFrame(records)
        with self._connect(read_only=False) as con:
            con.register("incoming_df", df)
            con.execute("INSERT INTO raw_usage SELECT * FROM incoming_df")

    def compute_unit_economics(self) -> pd.DataFrame:
        query = f"""
        WITH base_costs AS (
            SELECT
                tenant_id,
                pipeline_name,
                SUM(cpu_core_hrs * {CPU_CORE_HR_RATE} + mem_gb_hrs * {MEM_GB_HR_RATE}) AS direct_compute_usd,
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
        with self._connect(read_only=True) as con:
            return con.execute(query).df()
