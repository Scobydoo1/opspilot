# Use OpsPilot on your own system

Everything that names the sample system is in one file, [`system.yaml`](../system.yaml): the namespace, the workloads and their limits, the alert label, and the few sentences that tell the model how the system fits together. Point OpsPilot at your own copy; no code changes.

This has been tested with a second, made-up system (`tests/fixtures/system_shop.yaml`, `tests/test_system_config.py`), not on a real one. The published accuracy describes the sample system only.

## What your system needs

- Kubernetes, with your workloads as Deployments or StatefulSets in one namespace.
- Every ReplicaSet (or ControllerRevision) labelled `app: <workload name>`: `rollout_history` finds revisions by it.
- Prometheus and Alertmanager. Kubernetes' own series (`kube_*`, `container_*`) come from kube-state-metrics and cAdvisor.
- Loki, with an `app` label on the log streams.
- Tempo, if you want traces, with `service.name` equal to the workload name. Without it the two trace tools return an error and the agent uses the others.

## Steps

1. Copy the file and edit the copy. Every setting is explained in it.

   ```bash
   cp system.yaml my-system.yaml
   python -m mcp_server.system my-system.yaml     # checks it and prints what it allows
   ```

   A typo, an unknown setting, a workload that is not a valid name or a namespace that belongs to Kubernetes is refused with a reason.

2. In `.env`, set `OPSPILOT_SYSTEM=my-system.yaml`, `OPSPILOT_BACKEND=k8s`, `KUBE_CONTEXT`, and the four URLs (`PROMETHEUS_URL`, `LOKI_URL`, `TEMPO_URL`, `ALERTMANAGER_URL`). Remove `OPSPILOT_NAMESPACE` if an older `.env` has it.

3. Put the label from `alert_label`, and `namespace`, on the alert rules that should start a diagnosis. `deploy/helm/opspilot/templates/prometheusrule.yaml` has eight rules to copy from.

4. Give the agent its own ServiceAccount instead of your admin context. `deploy/helm/opspilot/templates/agent-rbac.yaml` is the pattern: read pods, events and revisions, patch and scale workloads, no Secrets. Set `OPSPILOT_AGENT_CONTEXT` to its context.

5. Start without actions, so that nothing can change while you judge the diagnoses:

   ```bash
   python -m agent.cli --backend k8s --from-alertmanager --mode no-action
   ```

## What the file cannot do

- Turn off the approval. Every restart, rollback and scale still needs a person's `y` and a single-use token.
- Add actions, or allow more than 5 replicas.
- Reach outside `namespace`. `extra_read_namespaces` only lets the agent list pods there.
- Loosen a StatefulSet by accident: it counts as `single_replica` unless you write `single_replica: false`.

## What stays with the sample

- The chaos scenarios, the simulator, the evals and `scripts/demo.py`. They inject faults into the sample system and refuse to run with another `OPSPILOT_SYSTEM`.
- The 11 root-cause categories in `agent/taxonomy.py`. A fault outside them can only be escalated.

To know how accurate the agent is on your system, inject a few faults you know the answer to and compare. The accuracy in the README does not carry over.
