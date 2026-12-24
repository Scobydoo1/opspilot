# Argo CD

Argo CD deploys `deploy/helm/opspilot` with `values-gitops.yaml`. CI builds the
images, pushes them to GHCR and commits the new tag into that file.

Argo CD is optional and you install it yourself, into its own `argocd`
namespace (Terraform only does it with `enable_argocd = true`; the default is
`false`). Nothing in OpsPilot (agent, MCP server, chaos, eval, Makefile) reads
or changes that namespace: they work only in `opspilot` and `observability`.

## Install Argo CD (pinned: v2.13.2)

```bash
kubectl create namespace argocd
kubectl apply -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/v2.13.2/manifests/install.yaml
kubectl -n argocd rollout status deploy/argocd-server
```

Or set `enable_argocd = true` in Terraform, which installs the `argo-cd` Helm
chart 7.7.11 (the same Argo CD version). The Terraform way is the one that was
tested.

## Apply the app

1. `application.yaml` points at `github.com/Scobydoo1/opspilot`; in a fork, put
   your GitHub user/org there instead.
2. `deploy/helm/opspilot/values-gitops.yaml` pulls from `ghcr.io/scobydoo1`; in a
   fork, use the same (lowercase) owner. The GHCR packages must be public, or add
   an image pull secret.
3. Make sure Secret `db-credentials` exists in `opspilot` (Terraform creates it).
4. `kubectl apply -f deploy/argocd/application.yaml`

UI: `kubectl -n argocd port-forward svc/argocd-server 8443:443`, initial admin
password: `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`.

`selfHeal` is off on purpose: chaos experiments modify live objects and must not
be reverted mid-incident. Argo CD shows the change as `OutOfSync` and leaves it. To
return to the Git state after an experiment, use the UI, `argocd app sync
opspilot`, or, without the CLI:

```bash
kubectl -n argocd patch application opspilot --type merge -p '{"operation":{"sync":{}}}'
```
