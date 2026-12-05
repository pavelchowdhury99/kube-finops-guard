CLUSTER_NAME := kube-finops-guard
KUBECONFIG := $(CURDIR)/.kubeconfig
PYTHONPATH := $(CURDIR)

export KUBECONFIG
export PYTHONPATH

.PHONY: setup cluster-up deploy-crds workflow-deployment deploy-minio prometheus opencost run-operator run-ui collect collect-manual collect-manual-spike view-stats demo stop clean

setup:
	uv sync

cluster-up:
	kind create cluster --name $(CLUSTER_NAME) --kubeconfig $(KUBECONFIG) || true
	$(MAKE) deploy-crds

deploy-crds:
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/crds/tenantbudgetpolicy-crd.yaml
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/policies/require-tenant-label.yaml

workflow-deployment:
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/manifests/demo-workloads.yaml

deploy-minio:
	kubectl --kubeconfig $(KUBECONFIG) create secret generic minio-credentials \
		--from-env-file=deploy/manifests/.env \
		--dry-run=client -o yaml | kubectl --kubeconfig $(KUBECONFIG) apply -f -
	kubectl --kubeconfig $(KUBECONFIG) delete job minio-init-bucket --ignore-not-found=true
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/manifests/minio.yaml
	kubectl --kubeconfig $(KUBECONFIG) rollout status deployment/minio --timeout=90s
	kubectl --kubeconfig $(KUBECONFIG) wait --for=condition=complete job/minio-init-bucket --timeout=90s

prometheus:
	helm repo add --force-update prometheus-community https://prometheus-community.github.io/helm-charts
	helm repo update
	helm upgrade --install prometheus prometheus-community/kube-prometheus-stack \
		--kubeconfig $(KUBECONFIG) \
		--namespace monitoring --create-namespace \
		--set grafana.enabled=false \
		--set alertmanager.enabled=false \
		--set kubeStateMetrics.enabled=true \
		--set 'kube-state-metrics.metricLabelsAllowlist[0]=pods=[tenant_id]'

opencost:
	helm repo add --force-update opencost https://opencost.github.io/opencost-helm-chart
	helm repo update
	kubectl --kubeconfig $(KUBECONFIG) create namespace opencost --dry-run=client -o yaml | kubectl --kubeconfig $(KUBECONFIG) apply -f -
	kubectl --kubeconfig $(KUBECONFIG) -n opencost create configmap opencost-custom-pricing \
		--from-file=pricing-schema.csv=deploy/manifests/opencost-pricing.csv \
		--dry-run=client -o yaml | kubectl --kubeconfig $(KUBECONFIG) apply -f -
	helm upgrade --install opencost opencost/opencost \
		--kubeconfig $(KUBECONFIG) \
		--namespace opencost \
		--set opencost.prometheus.internal.namespaceName=monitoring \
		--set opencost.prometheus.internal.serviceName=prometheus-kube-prometheus-prometheus \
		--set opencost.prometheus.internal.port=9090 \
		--set opencost.metrics.serviceMonitor.enabled=true \
		--set opencost.metrics.serviceMonitor.additionalLabels.release=prometheus \
		--set opencost.customPricing.enabled=true \
		--set opencost.customPricing.createConfigmap=false \
		--set opencost.customPricing.provider=csv \
		--set opencost.customPricing.configmapName=opencost-custom-pricing \
		--set opencost.customPricing.configPath=/tmp/custom-config/pricing-schema.csv
	kubectl --kubeconfig $(KUBECONFIG) -n opencost rollout status deployment/opencost --timeout=180s

run-operator:
	uv run kopf run src/operator/controller.py --namespace=default

run-ui:
	uv run streamlit run src/ui/app.py

demo: setup cluster-up deploy-minio prometheus opencost workflow-deployment
	@echo "Using isolated kubeconfig: $(KUBECONFIG)"
	@echo "Starting MinIO & OpenCost port-forwards, kube-finops-guard Operator and Streamlit UI..."
	@trap 'kill 0' EXIT; \
	kubectl --kubeconfig $(KUBECONFIG) -n default port-forward svc/minio 9000:9000 >/dev/null & \
	kubectl --kubeconfig $(KUBECONFIG) -n opencost port-forward svc/opencost 9003:9003 9090:9090 >/dev/null & \
	sleep 2; \
	uv run kopf run src/operator/controller.py --namespace=default & \
	uv run streamlit run src/ui/app.py

stop:
	@echo "Stopping local Kopf controller, Streamlit UI, and port-forwards..."
	-pkill -f "kopf run src/operator/controller.py" || true
	-pkill -f "streamlit run src/ui/app.py" || true
	-pkill -f "port-forward svc/minio" || true
	-pkill -f "port-forward svc/opencost" || true
	-pkill -f "port-forward svc/prometheus-kube-prometheus-prometheus" || true

clean: stop
	kind delete cluster --name $(CLUSTER_NAME) --kubeconfig $(KUBECONFIG) || true
	rm -f $(KUBECONFIG)

# One telemetry scrape. Forwards OpenCost and MinIO unless `make demo` already exposes :9003 / :9000.
collect:
	@trap 'kill 0' EXIT; \
	if ! nc -z localhost 9003 2>/dev/null; then \
		kubectl --kubeconfig $(KUBECONFIG) -n opencost port-forward svc/opencost 9003:9003 >/dev/null & \
	fi; \
	if ! nc -z localhost 9000 2>/dev/null; then \
		kubectl --kubeconfig $(KUBECONFIG) -n default port-forward svc/minio 9000:9000 >/dev/null & \
	fi; \
	sleep 3; \
	uv run python -m src.telemetry.opencost_collector

collect-manual-spike:
	SIMULATE_PRICE_MULTIPLIER=1000000 uv run python -m src.telemetry.opencost_collector

collect-manual:
	@trap 'kill 0' EXIT; \
	kubectl --kubeconfig $(KUBECONFIG) -n monitoring port-forward svc/prometheus-kube-prometheus-prometheus 9090:9090 >/dev/null & \
	if ! nc -z localhost 9000 2>/dev/null; then \
		kubectl --kubeconfig $(KUBECONFIG) -n default port-forward svc/minio 9000:9000 >/dev/null & \
	fi; \
	sleep 3; \
	uv run python -m src.telemetry.manual_collector

view-stats:
	uv run python scripts/inspect_telemetry.py
