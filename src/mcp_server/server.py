from fastmcp import FastMCP

from src.attribution.engine import AttributionEngine

mcp = FastMCP("kube-finops-guard")
engine = AttributionEngine()


@mcp.tool()
def get_tenant_spend(tenant_id: str | None = None) -> list[dict]:
    """Retrieve unit economics, idle allocation, and cost per million rows by tenant."""
    df = engine.compute_unit_economics()
    if tenant_id:
        df = df[df["tenant_id"] == tenant_id]
    return df.to_dict(orient="records")


@mcp.tool()
def detect_waste_anomalies() -> list[dict]:
    """Identify pipelines suffering from Iceberg small-file penalties or high LLM token burn."""
    df = engine.compute_unit_economics()
    anomalies = []
    for _, row in df.iterrows():
        if row["storage_penalty_usd"] > 5.0:
            anomalies.append(
                {
                    "tenant_id": row["tenant_id"],
                    "pipeline": row["pipeline_name"],
                    "issue": "ICEBERG_SMALL_FILE_PENALTY",
                    "penalty_usd": row["storage_penalty_usd"],
                    "recommendation": "Run Iceberg rewrite_data_files compaction (target 256MB).",
                }
            )
        if row["llm_usd"] > (row["total_cost_usd"] * 0.6):
            anomalies.append(
                {
                    "tenant_id": row["tenant_id"],
                    "pipeline": row["pipeline_name"],
                    "issue": "HIGH_LLM_COST_RATIO",
                    "llm_usd": row["llm_usd"],
                    "recommendation": "Enable semantic caching or route low-complexity prompts to gpt-4o-mini.",
                }
            )
    return anomalies


@mcp.tool()
def simulate_budget_impact(
    tenant_id: str, traffic_multiplier: float, use_mini_model: bool = False
) -> dict:
    """What-if simulator to forecast spend under traffic growth or LLM model switching."""
    df = engine.compute_unit_economics()
    t_df = df[df["tenant_id"] == tenant_id]
    if t_df.empty:
        return {"error": f"Tenant {tenant_id} not found"}

    compute = float(t_df["direct_compute_usd"].sum()) * traffic_multiplier
    llm = float(t_df["llm_usd"].sum()) * traffic_multiplier
    if use_mini_model:
        llm *= 0.06

    projected = round(compute + llm + float(t_df["storage_penalty_usd"].sum()), 2)
    return {
        "tenant_id": tenant_id,
        "traffic_multiplier": traffic_multiplier,
        "use_mini_model": use_mini_model,
        "projected_spend_usd": projected,
    }


if __name__ == "__main__":
    mcp.run()
