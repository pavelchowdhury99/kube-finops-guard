import logging
import math

import kopf
import kubernetes
from kubernetes.client.rest import ApiException

from src.attribution.engine import AttributionEngine

engine = AttributionEngine()


@kopf.on.startup()
def configure(settings: kopf.OperatorSettings, **_):
    settings.posting.level = logging.INFO
    try:
        kubernetes.config.load_incluster_config()
    except kubernetes.config.ConfigException:
        kubernetes.config.load_kube_config()


@kopf.on.create("finops.costallocator.io", "v1alpha1", "tenantbudgetpolicies")
def ensure_llm_routing_configmap(spec, namespace, logger, **_):
    tenant_id = spec["tenantId"]
    cm_name = f"{tenant_id}-llm-routing"
    core_v1 = kubernetes.client.CoreV1Api()
    try:
        core_v1.read_namespaced_config_map(name=cm_name, namespace=namespace)
    except ApiException as e:
        if e.status == 404:
            body = kubernetes.client.V1ConfigMap(
                metadata=kubernetes.client.V1ObjectMeta(
                    name=cm_name,
                    labels={"tenant_id": tenant_id},
                ),
                data={"ACTIVE_MODEL": "gpt-4o", "BUDGET_STATE": "HEALTHY"},
            )
            core_v1.create_namespaced_config_map(namespace=namespace, body=body)
            logger.info(f"Auto-provisioned ConfigMap {cm_name}")


@kopf.timer(
    "finops.costallocator.io", "v1alpha1", "tenantbudgetpolicies", interval=15.0
)
def reconcile_budget(spec, status, name, namespace, patch, logger, **kwargs):
    tenant_id = spec["tenantId"]
    budget = float(spec["monthlyBudgetUsd"])
    soft_pct = int(spec.get("softThresholdPct", 80))
    soft_shrink_pct = int(spec.get("softReplicaShrinkPct", 50))
    hard_pct = int(spec.get("hardThresholdPct", 100))
    hard_shrink_pct = int(spec.get("hardReplicaShrinkPct", 100))
    fallback_model = spec.get("llmFallbackModel", "gpt-4o-mini")
    target_deploys = spec.get("targetBestEffortDeployments", [])

    baseline = dict(status.get("savedBaseline") or {})

    df = engine.compute_unit_economics()
    tenant_df = df[df["tenant_id"] == tenant_id]
    current_spend = (
        float(tenant_df["total_cost_usd"].sum()) if not tenant_df.empty else 0.0
    )
    utilization = round((current_spend / budget) * 100.0, 2) if budget > 0 else 0.0

    core_v1 = kubernetes.client.CoreV1Api()
    apps_v1 = kubernetes.client.AppsV1Api()

    # 1. HARD BREACH (>= hardThresholdPct)
    if utilization >= hard_pct:
        state = "HARD_THROTTLED"
        if "model" not in baseline:
            baseline["model"] = _read_current_model(core_v1, tenant_id, namespace)
        if "replicas" not in baseline:
            baseline["replicas"] = _read_current_replicas(
                apps_v1, target_deploys, namespace
            )

        target_map = _compute_shrunk_replicas(baseline["replicas"], hard_shrink_pct)
        scaled = _scale_deployments(apps_v1, target_map, namespace, logger)
        _patch_llm_configmap(
            core_v1, tenant_id, namespace, fallback_model, state, logger
        )
        action = f"Hard shrink ({hard_shrink_pct}%): replicas -> {scaled} & enforced {fallback_model}"

    # 2. SOFT BREACH (softThresholdPct <= utilization < hardThresholdPct)
    elif utilization >= soft_pct:
        state = "SOFT_ALERT_DOWNGRADED"
        if "model" not in baseline:
            baseline["model"] = _read_current_model(core_v1, tenant_id, namespace)
        if "replicas" not in baseline:
            baseline["replicas"] = _read_current_replicas(
                apps_v1, target_deploys, namespace
            )

        target_map = _compute_shrunk_replicas(baseline["replicas"], soft_shrink_pct)
        scaled = _scale_deployments(apps_v1, target_map, namespace, logger)
        _patch_llm_configmap(
            core_v1, tenant_id, namespace, fallback_model, state, logger
        )
        action = f"Soft shrink ({soft_shrink_pct}%): replicas -> {scaled} & downgraded to {fallback_model}"

    # 3. HEALTHY (< softThresholdPct): Restore exact snapshotted model & replicas
    else:
        state = "HEALTHY"
        if baseline:
            orig_model = baseline.get("model", "gpt-4o")
            _patch_llm_configmap(
                core_v1, tenant_id, namespace, orig_model, state, logger
            )

            restored = {}
            if "replicas" in baseline:
                restored = _scale_deployments(
                    apps_v1, baseline["replicas"], namespace, logger
                )

            action = (
                f"Recovered to HEALTHY: restored {orig_model} & replicas {restored}"
            )
            baseline = {}
        else:
            action = "None"

    logger.info(
        f"[{tenant_id}] Spend: ${current_spend:.2f}/${budget:.2f} ({utilization}%) -> {state}"
    )

    patch.status["currentSpendUsd"] = current_spend
    patch.status["utilizationPct"] = utilization
    patch.status["state"] = state
    patch.status["lastAction"] = action
    patch.status["savedBaseline"] = baseline


def _compute_shrunk_replicas(
    baseline_replicas: dict[str, int], shrink_pct: int
) -> dict[str, int]:
    """Calculates target replicas by reducing original baseline count by shrink_pct (0-100)."""
    keep_fraction = max(0.0, min(1.0, (100 - shrink_pct) / 100.0))
    return {
        deploy: math.floor(orig_count * keep_fraction)
        for deploy, orig_count in baseline_replicas.items()
    }


def _read_current_model(core_v1, tenant_id: str, namespace: str) -> str:
    try:
        cm = core_v1.read_namespaced_config_map(
            name=f"{tenant_id}-llm-routing", namespace=namespace
        )
        return (cm.data or {}).get("ACTIVE_MODEL", "gpt-4o")
    except ApiException:
        return "gpt-4o"


def _read_current_replicas(
    apps_v1, deploy_names: list[str], namespace: str
) -> dict[str, int]:
    snapshot = {}
    for name in deploy_names:
        try:
            dep = apps_v1.read_namespaced_deployment(name=name, namespace=namespace)
            snapshot[name] = dep.spec.replicas if dep.spec.replicas is not None else 1
        except ApiException:
            pass
    return snapshot


def _patch_llm_configmap(
    core_v1, tenant_id: str, namespace: str, model: str, state: str, logger
):
    try:
        core_v1.patch_namespaced_config_map(
            name=f"{tenant_id}-llm-routing",
            namespace=namespace,
            body={"data": {"ACTIVE_MODEL": model, "BUDGET_STATE": state}},
        )
    except ApiException as e:
        logger.warning(f"ConfigMap {tenant_id}-llm-routing not found: {e}")


def _scale_deployments(
    apps_v1, replica_map: dict[str, int], namespace: str, logger
) -> dict[str, int]:
    applied = {}
    for deploy_name, count in replica_map.items():
        try:
            apps_v1.patch_namespaced_deployment_scale(
                name=deploy_name,
                namespace=namespace,
                body={"spec": {"replicas": count}},
            )
            applied[deploy_name] = count
        except ApiException as e:
            logger.error(f"Failed scaling {deploy_name} to {count}: {e}")
    return applied
