# Setup

Two ways to run OpsPilot:

| | What you need | What runs |
|---|---|---|
| **Simulated cluster** (`sim`) | Python 3.12 only (Windows, macOS or Linux) | chaos, MCP server, agent and eval against the in-repo cluster model in `simcluster/` |
| **Real cluster** (`k8s`) | WSL2 (or Linux/macOS), Docker, kind, kubectl, Helm, make | the three services, PostgreSQL and the observability stack in kind |

Both need Claude credentials for real diagnoses. The scripted demo and the tests need none.

Install commands below are the official ones at the time of writing. If a page has moved, use the linked docs. Versions this repo was written against: Python 3.12, Java 21, Maven 3.9, Helm charts as pinned in the `Makefile` and `deploy/terraform/variables.tf`.

## 1. Python (both paths)

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

Linux / macOS / WSL2:

```bash
make venv            # python3 -m venv .venv && pip install -r requirements-dev.txt
                     # every other make target then uses .venv/bin/python (override with PY=...)
.venv/bin/python -m pytest
```

Payments service tests need Java 21 and Maven:

```bash
mvn -f services/payments/pom.xml test
```

## 2. Claude credentials

Option A, sign in in the browser with the Anthropic CLI (`ant`). It needs no API key and works with a Claude Console account; API usage is billed to that Console organization, not to a claude.ai plan.

```bash
# macOS
brew install anthropics/tap/ant
# any OS with Go installed
go install github.com/anthropics/anthropic-cli/v2/cmd/ant@latest
# Linux / WSL2: see https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

ant auth login       # opens a browser tab; approve there
ant models list      # one free call to check that it works
```

`python -m agent.cli check` makes the same kind of free call (it retrieves the configured model) with the SDK the agent uses. `make demo`, `make sim-demo`, the agent CLI and the eval run this check before they inject a fault or wait for an alert, and stop with one line (run `ant auth login` or set `ANTHROPIC_API_KEY` in `.env`) when it fails.

Option B, an API key from the Claude Console. Put it in `.env` (copied from `.env.example`). `.env` is git-ignored; never commit it.

```bash
cp .env.example .env
# edit .env: ANTHROPIC_API_KEY=...
```

Leave `ANTHROPIC_API_KEY` empty if you use option A. The agent and the eval runner read `.env`; a variable already set in your shell wins.

Models (change them in `.env`): `LLM_MODEL=claude-sonnet-5-5` for the interactive agent and demo, `EVAL_MODEL=claude-haiku-5-5` for the eval. A full eval on `sim` with Haiku 5.5 is 90 diagnoses; `agent/pricing.py` turns each run's token usage into a cost that is written to `results.csv`.

## 3. Quick start on the simulated cluster (Windows, no Docker)

```powershell
# scripted demo: no model, no credentials (the LLM replies are canned)
.venv\Scripts\python -m chaos.cli --backend sim reset
.venv\Scripts\python -m chaos.cli --backend sim run INC-02
.venv\Scripts\python -m agent.cli --backend sim --from-sim --scripted tests/fixtures/scripted_inc02.json

# the same incident diagnosed by Claude (asks y/N before the rollback)
.venv\Scripts\python -m chaos.cli --backend sim reset
.venv\Scripts\python -m chaos.cli --backend sim run INC-02
.venv\Scripts\python -m agent.cli --backend sim --from-sim

# the 30-incident eval, 3 runs each, no actions executed
.venv\Scripts\python -m evals.run_eval --backend sim --runs 3
```

On Linux, macOS or WSL2 the first two have make targets: `make sim-demo-scripted` (no credentials) and `make sim-demo`.

Results go to `evals/results/<date>-sim-<model>/`. They are numbers about the simulated cluster, never about a real one.

## 4. Real cluster on Windows 11 with WSL2

### 4.1 WSL2 and Ubuntu

In an administrator PowerShell, then reboot if asked:

```powershell
wsl --install -d Ubuntu-24.04
```

Give WSL enough memory for kind plus the observability stack. Create `%UserProfile%\.wslconfig`:

```ini
[wsl2]
memory=10GB
processors=4
```

Then `wsl --shutdown` and open Ubuntu again. Clone the repo inside the Linux file system (`~/src/opspilot`), not under `/mnt/c`, or builds will be slow.

### 4.2 Tools inside Ubuntu

```bash
sudo apt update
sudo apt install -y make git curl jq python3.12-venv openjdk-21-jdk maven
```

Docker: either Docker Desktop for Windows with "Use the WSL 2 based engine" and WSL integration for Ubuntu turned on, or Docker Engine inside Ubuntu (https://docs.docker.com/engine/install/ubuntu/). Check with `docker run --rm hello-world`.

kubectl (https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/):

```bash
curl -LO "https://dl.k8s.io/release/$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"
sudo install -m 0755 kubectl /usr/local/bin/kubectl && rm kubectl
```

kind (https://kind.sigs.k8s.io/docs/user/quick-start/#installation): download the `kind-linux-amd64` binary of the latest release to `/usr/local/bin/kind`, or with Go: `go install sigs.k8s.io/kind@latest`.

Helm (https://helm.sh/docs/intro/install/): the install script on that page, or the apt repository it lists. The chart uses `apiVersion: v2` and works with Helm 3 and 4.

Optional:

- k6 for the load test from the laptop (https://grafana.com/docs/k6/latest/set-up/install-k6/). Chaos scenarios that need load run k6 inside the cluster as a Job, so this is only for `k6 run loadtest/orders.js`.
- Terraform for the cluster add-ons in `deploy/terraform/` (https://developer.hashicorp.com/terraform/install). `make observability` does the same with Helm.
- Argo CD, see `deploy/argocd/README.md`.

  Chaos under Argo CD: `chaos restore` (and the eval's restore) sets images back to `${GOOD_TAG}`, which comes from `IMAGE_TAG` (default `dev`). Under Argo CD the images in GHCR are tagged with the commit sha (the `tag:` in `deploy/helm/opspilot/values-gitops.yaml`), and there is no `dev` tag, so restoring a bad-deploy incident would leave pods in ImagePullBackOff. Before `make chaos`, `make restore` or `make eval` against the Argo-managed setup, export that tag: `export IMAGE_TAG="$(sed -n 's/^  tag: "\(.*\)"/\1/p' deploy/helm/opspilot/values-gitops.yaml)"`. Nothing checks this automatically yet.

### 4.3 Bring the system up

Alertmanager authenticates to the agent's webhook with a bearer token. Put one in `.env` before `make observability` (it copies the value into the Secret `opspilot-webhook-token` in `observability`, and the agent reads it from `.env`):

```bash
cp .env.example .env     # if you have not yet
echo "OPSPILOT_WEBHOOK_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
```

Then:

```bash
make venv
make cluster          # kind cluster "opspilot" from deploy/kind/kind-config.yaml
make up               # build dev + 1.1.0 (bad release) images, load into kind, create the DB secret, helm upgrade --install
kubectl --context kind-opspilot -n opspilot get pods      # all Running and Ready
make observability    # kube-prometheus-stack, Loki, Promtail, Tempo in namespace observability
make up               # again: now adds the ServiceMonitors and alert rules (their CRDs exist now)
make smoke            # POST /orders through the gateway, find its request_id in all three services
make port-forward     # Prometheus 9090, Alertmanager 9093, Grafana 3000, Loki 3100, Tempo 3200, gateway 8000
```

`make secrets` (run by `make up`) creates the `db-credentials` Secret with random passwords only if it does not exist yet, and never prints them.

### 4.4 Demo and eval on the cluster

In a second terminal keep `make port-forward` running, then:

```bash
make demo             # inject INC-02, wait for HighErrorRate in Alertmanager, diagnose, ask y/N
make restore ID=INC-02
make eval             # 30 incidents x 3 runs; about 8 min wait per alert at most, so plan a few hours
```

To let Alertmanager push alerts to the agent instead of polling, run `make agent`. Alertmanager runs inside kind and posts to `http://172.18.0.1:8080/alerts`, the host side of the Docker network `kind`, so the agent has to listen on that address, not on `127.0.0.1` (the default of `python -m agent.cli serve`). `make agent` looks the address up with `docker network inspect kind -f '{{(index .IPAM.Config 0).Gateway}}'` (falling back to `172.18.0.1`); override it with `make agent AGENT_WEBHOOK_HOST=...`. If your gateway is not `172.18.0.1`, change the URL in `deploy/observability/kube-prometheus-stack.yaml` too and run `make observability` again. With Docker Desktop the kind gateway is inside Docker's VM: set the URL to `http://host.docker.internal:8080/alerts` and run `make agent AGENT_WEBHOOK_HOST=0.0.0.0`.

The agent refuses to listen on any address but loopback without `OPSPILOT_WEBHOOK_TOKEN`, and with a token it answers 401 to any POST without `Authorization: Bearer <token>`. After changing the token in `.env`, run `make webhook-secret` (Alertmanager picks the new Secret up within about a minute) and restart `make agent`.

### 4.5 Tear down

These delete things, so each asks first:

```bash
make down             # helm uninstall the app (keeps namespace and secret)
make cluster-delete   # delete the kind cluster
```

## 5. Docker Compose without Kubernetes

`docker compose up --build` starts PostgreSQL and the three services on ports 8000-8002 for working on the services alone. The agent and chaos need a cluster or `sim`.
