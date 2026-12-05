CLUSTER_NAME := kube-finops-guard
KUBECONFIG := $(CURDIR)/.kubeconfig
PYTHONPATH := $(CURDIR)

export KUBECONFIG
export PYTHONPATH

.PHONY: setup cluster-up deploy-crds workflow-deployment deploy-minio prometheus run-operator run-ui collect demo stop clean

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

run-operator:
	uv run kopf run src/operator/controller.py --namespace=default

run-ui:
	uv run streamlit run src/ui/app.py

demo: setup cluster-up deploy-minio prometheus workflow-deployment
	@echo "Using isolated kubeconfig: $(KUBECONFIG)"
	@echo "Starting MinIO port-forward, kube-finops-guard Operator and Streamlit UI..."
	@trap 'kill 0' EXIT; \
	kubectl --kubeconfig $(KUBECONFIG) -n default port-forward svc/minio 9000:9000 >/dev/null & \
	sleep 2; \
	uv run kopf run src/operator/controller.py --namespace=default & \
	uv run streamlit run src/ui/app.py

stop:
	@echo "Stopping local Kopf controller and Streamlit UI..."
	-pkill -f "kopf run src/operator/controller.py" || true
	-pkill -f "streamlit run src/ui/app.py" || true
	-pkill -f "port-forward svc/minio" || true
	-pkill -f "port-forward svc/prometheus-kube-prometheus-prometheus" || true

clean: stop
	kind delete cluster --name $(CLUSTER_NAME) --kubeconfig $(KUBECONFIG) || true
	rm -f $(KUBECONFIG)

# One telemetry scrape. Forwards Prometheus (and MinIO, unless `make demo` already exposes :9000).
collect:
	@trap 'kill 0' EXIT; \
	kubectl --kubeconfig $(KUBECONFIG) -n monitoring port-forward svc/prometheus-kube-prometheus-prometheus 9090:9090 >/dev/null & \
	if ! nc -z localhost 9000 2>/dev/null; then \
		kubectl --kubeconfig $(KUBECONFIG) -n default port-forward svc/minio 9000:9000 >/dev/null & \
	fi; \
	sleep 3; \
	uv run python -m src.telemetry.collector

view-stats:
	uv run python scripts/test_duckdb_s3.py