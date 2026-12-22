# OpsPilot - Linux / macOS / WSL2. On Windows without make, see "Commands (Windows)" in README.md.
SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

CLUSTER   ?= opspilot
CONTEXT   ?= kind-$(CLUSTER)
NS        ?= opspilot
OBS_NS    ?= observability
TAG       ?= dev
# Python for every target: the project venv once `make venv` made it, else python3 (override with PY=...)
PY        ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
# Python that creates the venv
BOOTSTRAP_PY ?= python3
ID        ?= INC-02
RUNS      ?= 3
SERVICES  := gateway orders payments
KUBECTL   := kubectl --context $(CONTEXT)
HELM      := helm --kube-context $(CONTEXT)
# Helm 4 applies server-side. Chaos changes fields with `kubectl set`, which then
# own them, so an upgrade after chaos conflicts unless Helm may take them back.
HELM_FORCE := $(shell helm version --short 2>/dev/null | grep -q '^v4' && echo --force-conflicts)

# chart versions: keep in step with deploy/terraform/variables.tf
KPS_VERSION      ?= 67.9.0
LOKI_VERSION     ?= 6.24.0
PROMTAIL_VERSION ?= 6.16.6
TEMPO_VERSION    ?= 1.14.0

export OPSPILOT_BACKEND ?= k8s
export KUBE_CONTEXT := $(CONTEXT)
export IMAGE_TAG := $(TAG)

.PHONY: help venv cluster cluster-delete images load secrets up down webhook-secret observability port-forward \
        chaos restore agent demo sim-demo sim-demo-scripted eval eval-sim test smoke lint

help: ## list targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-15s %s\n", $$1, $$2}'

venv: ## create .venv with all Python dependencies (later targets use .venv/bin/python)
	$(BOOTSTRAP_PY) -m venv .venv
	.venv/bin/pip install -r requirements-dev.txt

cluster: ## create the kind cluster "opspilot"
	kind create cluster --config deploy/kind/kind-config.yaml

cluster-delete: ## delete the kind cluster (asks first)
	@read -r -p "Delete kind cluster '$(CLUSTER)' and everything in it? [y/N] " ok; [ "$$ok" = "y" ] || { echo aborted; exit 1; }
	kind delete cluster --name $(CLUSTER)

images: ## build the dev images and the 1.1.0 images (APP_VARIANT=buggy, a release with a bug)
	@for s in $(SERVICES); do \
	  docker build -t opspilot-$$s:$(TAG) services/$$s; \
	  docker build --build-arg APP_VARIANT=buggy -t opspilot-$$s:1.1.0 services/$$s; \
	done

load: images ## load the images into kind
	@for s in $(SERVICES); do kind load docker-image --name $(CLUSTER) opspilot-$$s:$(TAG) opspilot-$$s:1.1.0; done

secrets: ## create namespace and Secret db-credentials with random passwords (only if missing)
	@$(KUBECTL) get namespace $(NS) >/dev/null 2>&1 || $(KUBECTL) create namespace $(NS)
	@# the chart's agent Role lives in $(OBS_NS), so it must exist before the first make up
	@$(KUBECTL) get namespace $(OBS_NS) >/dev/null 2>&1 || $(KUBECTL) create namespace $(OBS_NS)
	@if $(KUBECTL) -n $(NS) get secret db-credentials >/dev/null 2>&1; then \
	  echo "secret db-credentials already exists"; \
	else \
	  $(KUBECTL) -n $(NS) create secret generic db-credentials \
	    --from-literal=postgres-password="$$(openssl rand -hex 16)" \
	    --from-literal=orders-password="$$(openssl rand -hex 16)" \
	    --from-literal=payments-password="$$(openssl rand -hex 16)" >/dev/null; \
	  echo "created secret db-credentials (values never printed)"; \
	fi

up: load secrets ## build, load into kind, helm upgrade --install the app
	@extra=""; \
	if ! $(KUBECTL) get crd servicemonitors.monitoring.coreos.com prometheusrules.monitoring.coreos.com >/dev/null 2>&1; then \
	  echo "Prometheus Operator CRDs not installed yet: deploying without ServiceMonitor/PrometheusRule."; \
	  echo "Run 'make observability' and then 'make up' again to add them."; \
	  extra="--set serviceMonitor.enabled=false --set alerts.enabled=false"; \
	fi; \
	$(HELM) upgrade --install opspilot deploy/helm/opspilot -n $(NS) $(HELM_FORCE) \
	  -f deploy/helm/opspilot/values-dev.yaml --set image.tag=$(TAG) $$extra --wait --timeout 10m
	$(KUBECTL) -n $(NS) get pods

down: ## helm uninstall the app (asks first; keeps the namespace and secret)
	@read -r -p "Uninstall release 'opspilot' from namespace $(NS)? [y/N] " ok; [ "$$ok" = "y" ] || { echo aborted; exit 1; }
	$(HELM) uninstall opspilot -n $(NS)

WEBHOOK_SECRET := opspilot-webhook-token

agent-context: ## kubeconfig context "opspilot-agent" for the agent (least-privilege ServiceAccount, 12h token, never printed)
	@token="$$($(KUBECTL) -n $(NS) create token opspilot-agent --duration=12h)" || exit 1; \
	cluster="$$(kubectl config view -o jsonpath='{.contexts[?(@.name=="$(CONTEXT)")].context.cluster}')"; \
	kubectl config set-credentials opspilot-agent --token="$$token" >/dev/null; \
	kubectl config set-context opspilot-agent --cluster="$$cluster" --user=opspilot-agent --namespace=$(NS) >/dev/null; \
	echo "context opspilot-agent ready (token valid 12h). Set OPSPILOT_AGENT_CONTEXT=opspilot-agent in .env; rerun when it expires."

webhook-secret: ## create or update Secret opspilot-webhook-token (observability) from OPSPILOT_WEBHOOK_TOKEN (env or .env)
	@$(KUBECTL) get namespace $(OBS_NS) >/dev/null 2>&1 || $(KUBECTL) create namespace $(OBS_NS)
	@token="$$($(PY) -m agent.dotenv get OPSPILOT_WEBHOOK_TOKEN)"; \
	if [ -z "$$token" ]; then \
	  echo "OPSPILOT_WEBHOOK_TOKEN is not set. Generate one with"; \
	  echo "  $(PY) -c 'import secrets; print(secrets.token_urlsafe(32))'"; \
	  echo "and add OPSPILOT_WEBHOOK_TOKEN=<that value> to .env, then run make observability again."; \
	  exit 1; \
	fi; \
	printf '%s' "$$token" | $(KUBECTL) -n $(OBS_NS) create secret generic $(WEBHOOK_SECRET) --from-file=token=/dev/stdin \
	  --dry-run=client -o yaml | $(KUBECTL) apply -f - >/dev/null; \
	echo "secret $(WEBHOOK_SECRET) is up to date (value never printed)"

observability: webhook-secret ## install kube-prometheus-stack, Loki, Promtail, Tempo into "observability"
	helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
	helm repo add grafana https://grafana.github.io/helm-charts >/dev/null
	helm repo update >/dev/null
	@$(KUBECTL) get namespace $(OBS_NS) >/dev/null 2>&1 || $(KUBECTL) create namespace $(OBS_NS)
	$(HELM) upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack --version $(KPS_VERSION) \
	  -n $(OBS_NS) -f deploy/observability/kube-prometheus-stack.yaml --wait --timeout 15m
	$(HELM) upgrade --install loki grafana/loki --version $(LOKI_VERSION) -n $(OBS_NS) \
	  -f deploy/observability/loki.yaml --wait --timeout 10m
	$(HELM) upgrade --install promtail grafana/promtail --version $(PROMTAIL_VERSION) -n $(OBS_NS) \
	  -f deploy/observability/promtail.yaml --wait --timeout 10m
	$(HELM) upgrade --install tempo grafana/tempo --version $(TEMPO_VERSION) -n $(OBS_NS) \
	  -f deploy/observability/tempo.yaml --wait --timeout 10m

port-forward: ## forward Prometheus 9090, Alertmanager 9093, Grafana 3000, Loki 3100, Tempo 3200, gateway 8000
	@trap 'kill 0' EXIT; \
	$(KUBECTL) -n $(OBS_NS) port-forward svc/kube-prometheus-stack-prometheus 9090:9090 & \
	$(KUBECTL) -n $(OBS_NS) port-forward svc/kube-prometheus-stack-alertmanager 9093:9093 & \
	$(KUBECTL) -n $(OBS_NS) port-forward svc/kube-prometheus-stack-grafana 3000:80 & \
	$(KUBECTL) -n $(OBS_NS) port-forward svc/loki 3100:3100 & \
	$(KUBECTL) -n $(OBS_NS) port-forward svc/tempo 3200:3100 & \
	$(KUBECTL) -n $(NS) port-forward svc/gateway 8000:8000 & \
	echo "port-forwards running; Ctrl+C to stop"; wait

chaos: ## inject an incident on the cluster: make chaos ID=INC-01
	$(PY) -m chaos.cli --backend k8s --context $(CONTEXT) run $(ID)

restore: ## undo an incident: make restore ID=INC-01
	$(PY) -m chaos.cli --backend k8s --context $(CONTEXT) restore $(ID)

# Where `make agent` listens: Alertmanager (inside kind) posts to the gateway of the docker
# network "kind" (deploy/observability/kube-prometheus-stack.yaml). Override with
# `make agent AGENT_WEBHOOK_HOST=...`; any address but 127.0.0.1 needs OPSPILOT_WEBHOOK_TOKEN.
AGENT_WEBHOOK_HOST ?= $(shell docker network inspect kind -f '{{(index .IPAM.Config 0).Gateway}}' 2>/dev/null || echo 172.18.0.1)

agent: ## start the Alertmanager webhook + agent on the kind gateway (needs OPSPILOT_WEBHOOK_TOKEN; asks y/n before any action)
	$(PY) -m agent.cli serve --backend k8s --host "$(AGENT_WEBHOOK_HOST)"

demo: ## INC-02 end to end on the cluster: check credentials, inject, wait for the alert, diagnose, approve
	$(PY) -m agent.cli check
	$(PY) -m chaos.cli --backend k8s --context $(CONTEXT) run INC-02
	$(PY) -m agent.cli --backend k8s --from-alertmanager

sim-demo: ## INC-02 end to end on the simulated cluster (needs Claude credentials)
	$(PY) -m agent.cli check
	$(PY) -m chaos.cli --backend sim reset
	$(PY) -m chaos.cli --backend sim run INC-02
	$(PY) -m agent.cli --backend sim --from-sim

sim-demo-scripted: ## INC-02 on the simulated cluster with canned model replies (no cluster, no credentials)
	$(PY) -m chaos.cli --backend sim reset
	$(PY) -m chaos.cli --backend sim run INC-02
	$(PY) -m agent.cli --backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json

eval: ## run the 30-incident eval on the cluster (RUNS per incident)
	$(PY) -m evals.run_eval --backend k8s --runs $(RUNS)

eval-sim: ## run the 30-incident eval on the simulated cluster
	$(PY) -m evals.run_eval --backend sim --runs $(RUNS)

test: ## Python + Java tests
	$(PY) -m pytest
	mvn -q -B -f services/payments/pom.xml test

smoke: ## POST an order through the cluster and find its request_id in the logs of all three services
	@RID="smoke-$$(date +%s)"; \
	$(KUBECTL) -n $(NS) port-forward svc/gateway 18000:8000 >/dev/null 2>&1 & PF=$$!; trap 'kill $$PF' EXIT; sleep 3; \
	curl -sf -X POST localhost:18000/orders -H 'Content-Type: application/json' -H "X-Request-ID: $$RID" \
	  -d '{"item":"widget","amount":9.5}' && echo; sleep 3; \
	for s in $(SERVICES); do \
	  if $(KUBECTL) -n $(NS) logs deploy/$$s --since=2m | grep -q "$$RID"; then echo "$$s: found $$RID"; \
	  else echo "$$s: $$RID not found"; exit 1; fi; \
	done

lint: ## helm lint + terraform validate
	helm lint deploy/helm/opspilot -f deploy/helm/opspilot/values-dev.yaml
	terraform -chdir=deploy/terraform init -backend=false -input=false >/dev/null && terraform -chdir=deploy/terraform validate
