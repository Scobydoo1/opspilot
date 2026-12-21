# Runbooks

One section per OpsPilot alert: what it means and what to look at first. They
describe symptoms and where to look, not causes or fixes: finding the cause is
the on-call's (or the agent's) job. Section anchors are the alert names in
lower case, which the chart uses for `runbook_url` when
`alerts.runbookBaseUrl` is set.

All alerts are in the `opspilot` namespace. The same checks map to the agent's
read-only tools: `get_alerts`, `get_pods`, `describe_pod`, `rollout_history`,
`query_prometheus`, `query_loki`, `find_slow_traces`, `get_trace`.

## HighErrorRate

**Means:** more than the configured share of a service's HTTP responses over
the last 2 minutes were 5xx (the threshold is in the description).

**First checks:**
- Which services fire it. A caller often shows errors that start in a service it calls.
- The service's error log lines (`query_loki` with `|= "error"`), and the exception or status code in them.
- Whether the pods changed recently (`rollout_history`: image, env, limits).
- The same ratio for the services it calls (`query_prometheus`).

## HighLatencyP95

**Means:** the 95th percentile of request duration for a service has been above
the threshold (in the description) for 2 minutes.

**First checks:**
- The slowest traces (`find_slow_traces`) and which span takes the time (`get_trace`).
- Request rate and pod count: load per pod, CPU throttling, memory.
- Whether the pods changed recently (`rollout_history`).
- Logs around the slow requests (timeouts, retries, pool waits).

## PodRestartLoop

**Means:** a container restarted more than twice in 10 minutes or is in
CrashLoopBackOff.

**First checks:**
- `describe_pod`: last state, exit code, reason (Error, OOMKilled, ...), probe failures, events.
- The container's last log lines before it exited (`query_loki`).
- Whether the pods changed recently (`rollout_history`).

## DBConnectionErrors

**Means:** a service reports failed database connections (the rate per second
is in the description).

**First checks:**
- Is the database pod running and ready (`get_pods`, `describe_pod postgres-0`)?
- The error text in the service's logs (refused, timeout, authentication, unknown host).
- The service's database settings in `rollout_history` (host, port, credentials source).
- Whether several services report it or only one.

## PodNotReady

**Means:** a pod has failed its readiness check for 3 minutes, so it gets no
traffic.

**First checks:**
- `describe_pod`: readiness probe path and port, probe failure events, container state.
- Whether the readiness settings or image changed (`rollout_history`).
- The pod's logs: did the app start, and does it listen where the probe looks?

## ImagePullFailure

**Means:** a container cannot start because its image cannot be pulled
(ImagePullBackOff or ErrImagePull; the reason is in the description).

**First checks:**
- `describe_pod`: the exact image reference and the pull error in the events (not found, unauthorized, ...).
- `rollout_history`: which image the current revision asks for, and the previous one.
- Whether the old pods are still serving while the new ones wait.

## ContainerConfigError

**Means:** Kubernetes cannot build the container's config, so it never starts
(CreateContainerConfigError).

**First checks:**
- `describe_pod`: the event names what is missing (a Secret, a ConfigMap or one of their keys).
- Which env vars or volumes refer to that object (`describe_pod`, `rollout_history`).
- Whether the referenced Secret exists in the namespace (`query_prometheus kube_secret_info{namespace="opspilot"}`).

## OOMKilled

**Means:** the last time a container ended, the kernel killed it for going over
its memory limit.

**First checks:**
- `describe_pod`: memory limit, restart count, last state.
- Memory over time (`query_prometheus container_memory_working_set_bytes` and the app's own memory metrics): a steady climb or a sudden jump?
- Whether the memory limit or the image changed (`rollout_history`).
