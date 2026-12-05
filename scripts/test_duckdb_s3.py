import os
from pathlib import Path

import s3fs
from dotenv import load_dotenv

from src.attribution.engine import AttributionEngine

ENV_PATH = Path(__file__).resolve().parents[1] / "deploy" / "manifests" / ".env"
load_dotenv(ENV_PATH)


def inspect_all_telemetry() -> None:
    """Print raw MinIO telemetry files and the unified unit-economics table."""
    endpoint = os.getenv("S3_ENDPOINT_URL", "http://localhost:9000")
    access_key = os.getenv("MINIO_ROOT_USER") or os.getenv("AWS_ACCESS_KEY_ID")
    secret_key = os.getenv("MINIO_ROOT_PASSWORD") or os.getenv("AWS_SECRET_ACCESS_KEY")

    fs = s3fs.S3FileSystem(
        key=access_key,
        secret=secret_key,
        client_kwargs={"endpoint_url": endpoint},
    )

    # compute_files = fs.glob("finops-telemetry/raw/compute/*.parquet")
    compute_files = fs.glob("finops-telemetry/raw/opencost/*.parquet")
    event_files = fs.glob("finops-telemetry/raw/simulated-events/*.parquet")
    print(
        f"MinIO files found -> compute: {len(compute_files)} | artificial events: {len(event_files)}\n"
    )

    if event_files:
        con = AttributionEngine()._connect()
        print("--- Artificial UI Events (raw/simulated-events/*.parquet) ---")
        print(
            con.execute("""
            SELECT ts, tenant_id, pipeline_name, llm_model, prompt_tokens, completion_tokens, iceberg_file_count
            FROM read_parquet('s3://finops-telemetry/raw/simulated-events/*.parquet')
            ORDER BY ts DESC
        """)
            .df()
            .to_string(index=False)
        )
        con.close()

    print("\n--- Unified Unit Economics (Compute + LLM + Iceberg + Idle) ---")
    df = AttributionEngine().compute_unit_economics()
    print(df.to_string(index=False))


if __name__ == "__main__":
    inspect_all_telemetry()
