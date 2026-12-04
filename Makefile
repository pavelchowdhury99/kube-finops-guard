CLUSTER_NAME := kube-finops-guard
KUBECONFIG := $(CURDIR)/.kubeconfig
PYTHONPATH := $(CURDIR)

export KUBECONFIG
export PYTHONPATH

.PHONY: setup cluster-up deploy-crds run-operator run-ui demo stop clean

setup:
	uv sync

cluster-up:
	kind create cluster --name $(CLUSTER_NAME) --kubeconfig $(KUBECONFIG) || true
	$(MAKE) deploy-crds

deploy-crds:
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/crds/tenantbudgetpolicy-crd.yaml
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/policies/require-tenant-label.yaml
	kubectl --kubeconfig $(KUBECONFIG) apply -f deploy/manifests/demo-workloads.yaml

run-operator:
	uv run kopf run src/operator/controller.py --namespace=default

run-ui:
	uv run streamlit run src/ui/app.py

demo: setup cluster-up
	@echo "Using isolated kubeconfig: $(KUBECONFIG)"
	@echo "Starting kube-finops-guard Operator in background..."
	@trap 'kill 0' EXIT; \
	uv run kopf run src/operator/controller.py --namespace=default & \
	uv run streamlit run src/ui/app.py

stop:
	@echo "Stopping local Kopf controller and Streamlit UI..."
	-pkill -f "kopf run src/operator/controller.py" || true
	-pkill -f "streamlit run src/ui/app.py" || true

clean: stop
	kind delete cluster --name $(CLUSTER_NAME) --kubeconfig $(KUBECONFIG) || true
	rm -f $(KUBECONFIG)
	rm -f data/cost_allocator.duckdb data/cost_allocator.duckdb.wal
