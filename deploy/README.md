# Running The Brain on Kubernetes or OpenShift

Manifests for every process of the image, for Zoekt and its indexer, and for Apache Tika
(`docs/work/M12-11.md`). They use Kustomize and need nothing else.

| Directory | What it is |
|---|---|
| `base/` | everything; not applied on its own |
| `kubernetes/` | `base` with user 10001, group 0, and an `fsGroup` (2000) for the pods with a shared volume |
| `openshift/` | `base` without any user or group id; the DNS rule names `openshift-dns` |
| `tools/` | the pod for the commands a person runs |

**You bring** PostgreSQL 16 or later, an S3-compatible object store, OpenSearch with its security plugin and TLS, and, if
wanted, an embeddings service. **You decide** the image and its registry, the hosts and addresses, the sizes, who may reach
the API and the console, how callers are authenticated, the purge's retention window, and backups.

**Until an authenticator is chosen, the read API answers every run with `401`, and the metrics listener every scrape.** That is
an open decision of the platform's owner. Only the console works, with its operator token.

## What was tried, and what was not

The manifests were installed on a `kind` cluster (one node, Kubernetes 1.30, the `kubernetes` overlay) with synthetic
stand-ins for the four services: the jobs ended, every pod was ready, the console answered, a synthetic web source was
synced, extracted and indexed, the purge and the bucket check ran, and with a CNI that enforces network policies the
reachable pairs were those of "Network". The `openshift` overlay was run in a second namespace of that cluster with one
arbitrary user id in group 0: every pod was ready (Tika needed several minutes on a loaded machine).

**They were not tried on OpenShift, on a cluster with more than one node, with a storage class that offers
`ReadWriteMany`, or with a real source system, and the upgrade of a running installation was not tried.** The claims for
`ReadWriteMany` were `ReadWriteOnce` in that run. A run on a real cluster is the integration gate, which the owner marks.
A network policy does nothing without a CNI that enforces it:
check yours.

## Your overlay

Keep an overlay of your own beside this directory. It sets the image, the hosts, the addresses of the network rules and the
sizes. All names and addresses here are examples that reach nothing.

```yaml
# overlay/kustomization.yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: brain
resources:
  - ../deploy/kubernetes        # or ../deploy/openshift
images:
  - name: brain
    newName: registry.example.org/platform/brain
    newTag: "2026-12-24"
patches:
  - target: {kind: ConfigMap, name: brain-database}
    patch: |-
      - {op: replace, path: /data/BRAIN_DATABASE_HOST, value: db.internal.example.org}
  - target: {kind: ConfigMap, name: brain-store}
    patch: |-
      - {op: replace, path: /data/BRAIN_CONTENT_STORE_ENDPOINT, value: "https://s3.internal.example.org"}
  - target: {kind: ConfigMap, name: brain-search}
    patch: |-
      - {op: replace, path: /data/BRAIN_SEARCH_URL, value: "https://search.internal.example.org:9200"}
  - target: {kind: NetworkPolicy, name: to-database}
    patch: |-
      - {op: replace, path: /spec/egress/0/to/0/ipBlock/cidr, value: 198.51.100.10/32}
  # the same for to-store, to-search and to-embeddings, each with its port
```

Never remove a setting of one of `worker`, `console` and the operator pod alone: what a connector runs with
(`BRAIN_FETCH_*`, `BRAIN_LOCAL_ROOTS`, `BRAIN_MAX_ITEM_BYTES`, `BRAIN_GIT_*`, `BRAIN_EMBEDDINGS_CREDENTIAL_REF`) belongs in
the ConfigMap `brain-sources`, which these three and the API read. A generated ConfigMap has no hash in its name, so after a change of a
setting or a script run `kubectl rollout restart deployment -l app.kubernetes.io/name=brain`.

## Secrets

You make these Secrets in the namespace; no manifest holds a value. Each process mounts, at `/run/secrets` with mode 0440,
the keys named here and no other. No secret is an environment variable.

A secret volume holds each key as a link through `..data`. The readers of secrets follow a link that stays inside
`/run/secrets` and refuse one that leaves it, so mount the volume itself, not single files with `subPath`: then a new value
is also seen.

| Secret | Keys | Mounted by |
|---|---|---|
| `brain-database-owner` | `database_password` | migrate |
| `brain-database-api` | `database_password` | api |
| `brain-database-worker` | `database_password` | worker |
| `brain-database-console` | `database_password` | console |
| `brain-database-metrics` | `database_password` | metrics |
| `brain-database-purge` | `database_password` | purge, content-check |
| `brain-database-operator` | `database_password` | operator |
| `brain-store-reader` | `content_store_access_key`, `content_store_secret_key` | api, operator |
| `brain-store-writer` | `content_store_access_key`, `content_store_secret_key` | worker, purge, content-check, prepare-store |
| `brain-search-reader` | `search_password` | api |
| `brain-search-writer` | `search_password` | worker, purge, operator |
| `brain-operator-token` | `operator_token` | console |
| `brain-ca` | `database_ca.pem`, `search_ca.pem` | migrate, api, worker, console, metrics, purge, content-check, operator |
| `brain-embeddings` (optional) | every key | api, worker, operator |
| `brain-source-secrets` (optional) | every key | worker, console, operator |

- `brain-ca` holds the certificates that PostgreSQL and OpenSearch are checked against. The console and the metrics listener get
  the database's only. For an object store with a private CA, set `AWS_CA_BUNDLE` and mount the file in your overlay.
- `brain-source-secrets` holds the files a source's `*_ref` settings name. Its keys, and those of `brain-embeddings`, must not
  repeat a name of this table: the pod does not start then.
- The operator token is at least 32 characters (`openssl rand -hex 32`). It is mounted as part of a directory, so a new value
  is seen without a restart, after the kubelet has updated the volume.

### Database users

The owner of the tables (`brain`) runs the migrations. Make the six roles and one login user for each process, as
`docs/developer-commands.md`, "Database roles", says, with the user names of the ConfigMaps: `brain_api_user`,
`brain_worker_user`, `brain_console_user`, `brain_metrics_user`, `brain_operator_user`, `brain_purge_user`.

### Store users

Two users of the object store. The read API and the operator pod must not have the one that writes. The policies, for the
bucket `brain-content`:

The user that reads (`brain-store-reader`). `s3:ListBucket` is for `/readyz`, and without it a missing object is answered as
forbidden:

```json
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::brain-content/*"]},
  {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": ["arn:aws:s3:::brain-content"]}
]}
```

The user that writes (`brain-store-writer`). The bucket check lists the bucket. `s3:CreateBucket` is for `prepare-store` at the
first installation and can go afterwards, if the bucket exists:

```json
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": ["arn:aws:s3:::brain-content/*"]},
  {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:CreateBucket"], "Resource": ["arn:aws:s3:::brain-content"]}
]}
```

### OpenSearch users

Two users with the roles of `docs/opensearch-roles.json`, set up as `docs/developer-commands.md`, "The two OpenSearch roles",
says: `brain-api` with `brain_search` (`brain-search-reader`), and `brain-worker` with `brain_index` (`brain-search-writer`).

## Network

`base/network.yaml` denies all traffic of the namespace and then allows each pair that needs it. Zoekt and Tika have no
authentication: these rules are what keeps others out, so **the cluster's network plugin must enforce NetworkPolicy**.

- Set the addresses of `to-database`, `to-store`, `to-search` and `to-embeddings` (and the same in `tools/operator-pod.yaml`).
  A rule takes addresses, not names. For a service inside the cluster use a `namespaceSelector` and `podSelector`.
- `to-sources` opens port 443 to public addresses for the worker and the console. For an internal source add its address here
  and its host to `BRAIN_FETCH_ALLOW`; an SMB share needs port 445.
- Label the namespace of the ingress `brain.example/ingress=true` and that of the monitoring `brain.example/monitoring=true`.
  Without the labels nothing reaches the API, the console or the metrics listener.
- DNS is allowed to `kube-system` (`openshift-dns` on OpenShift). A node-local DNS cache needs a rule of its own.
- Behind an ingress set `BRAIN_API_TRUSTED_PROXIES` (ConfigMap `brain-api`) to the ingress's own addresses and no others;
  without it all callers share the rate limit of the ingress (`docs/developer-commands.md`, "Client key").
- The listeners speak plain HTTP, and TLS ends at the ingress or proxy (ADR 0004). The tokens of callers and the operator
  token pass between that and the pod, so the way there has to be trusted.
- The console is not published: no Ingress and no Route. Who may reach it is your decision (ADR 0004). The metrics listener has
  no limit before authentication.

## Installation

The order matters, and Kustomize has no hooks, so each step selects its objects by a label. `overlay` is your directory.

1. By the administrator of the database, on **PostgreSQL 16 or later**: the database, the owner of the tables, the six roles
   and the login users. Without them the second step of `migrate` ends with exit 3, and on an older server with exit 2.
2. The namespace, the Secrets, the ConfigMaps, services, claims and network rules:
   ```bash
   kubectl create namespace brain && kubectl apply -n brain -f your-secrets.yaml
   kubectl apply -n brain -k overlay -l brain.example/phase=setup
   ```
3. The tables and the rights of the roles (`migrate upgrade`, then `database_roles apply`), as the owner of the tables:
   ```bash
   kubectl apply -n brain -k overlay -l brain.example/phase=migrate
   kubectl wait -n brain --for=condition=complete --timeout=10m job/migrate
   ```
4. The bucket, at the first installation only:
   ```bash
   kubectl apply -n brain -k overlay -l brain.example/phase=store
   kubectl wait -n brain --for=condition=complete --timeout=5m job/prepare-store
   ```
5. The operator's service identity, without which the console is of no use: in the operator pod (below),
   `python -m brain.operations.operator_identity add operator`.
6. The processes and the schedules:
   ```bash
   kubectl apply -n brain -k overlay -l brain.example/phase=processes
   kubectl apply -n brain -k overlay -l brain.example/phase=schedules
   ```

The worker and the operator pod read entered credentials from a directory that the console makes: until the console has started once,
reading an entered credential fails.

## Upgrade

```bash
kubectl patch -n brain cronjob purge -p '{"spec":{"suspend":true}}'
kubectl patch -n brain cronjob content-check -p '{"spec":{"suspend":true}}'
kubectl scale -n brain deployment/worker --replicas=0       # migrations can build indexes that block writes
kubectl wait -n brain --for=delete pod -l app.kubernetes.io/component=worker --timeout=11m
kubectl delete -n brain job/migrate                          # a Job cannot be changed
kubectl apply -n brain -k overlay -l brain.example/phase=setup
kubectl apply -n brain -k overlay -l brain.example/phase=migrate
kubectl wait -n brain --for=condition=complete --timeout=30m job/migrate   # go on only when this succeeds
kubectl apply -n brain -k overlay -l brain.example/phase=processes
kubectl apply -n brain -k overlay -l brain.example/phase=schedules
```

Run the lines one at a time. If `migrate` fails, stop: the worker is at 0 and the schedules are suspended, and both stay so.
Read `kubectl logs -n brain job/migrate --all-containers`, mend the cause, then delete the job and apply it again. Do not
apply the processes before it has succeeded.

The other processes go on meanwhile. Suspend both CronJobs also **before a restore** of the database or the bucket, and keep
them suspended until it is complete. Suspending does not stop a job that already runs: look with `kubectl get jobs -n brain`
and wait for it to end, above all before a restore. Start the schedules again with the last line above; it sets
`suspend: false`. **So an upgrade switches both schedules on, also one that you had suspended by hand before.** To keep one
off, for example the purge during a legal hold, set `suspend: true` in your overlay, not only with `patch`.

## Commands a person runs

In the operator pod, which has the operator's database user, the store user that reads and the search user that writes. It
has an overlay of its own, so that it gets your image and your addresses:

```yaml
# overlay-tools/kustomization.yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: brain
resources:
  - ../deploy/tools
images:
  - name: brain
    newName: registry.example.org/platform/brain
    newTag: "2026-12-24"
patches:
  - target: {kind: NetworkPolicy, name: operator}
    patch: |-
      - {op: replace, path: /spec/egress/1/to/0/ipBlock/cidr, value: 198.51.100.10/32}
      - {op: replace, path: /spec/egress/2/to/0/ipBlock/cidr, value: 198.51.100.20/32}
      - {op: replace, path: /spec/egress/3/to/0/ipBlock/cidr, value: 198.51.100.30/32}
      - {op: replace, path: /spec/egress/4/to/0/ipBlock/cidr, value: 198.51.100.40/32}
```

On OpenShift the DNS rule of this pod is different too; without it the pod resolves no name:

```yaml
# on OpenShift, under patches
  - target: {kind: NetworkPolicy, name: operator}
    patch: |-
      - op: replace
        path: /spec/egress/0
        value:
          to:
            - namespaceSelector:
                matchLabels: {kubernetes.io/metadata.name: openshift-dns}
          ports:
            - {protocol: UDP, port: 5353}
            - {protocol: TCP, port: 5353}
```

Delete the pod afterwards; it ends by itself after 8 hours.

```bash
kubectl apply -n brain -k overlay-tools
kubectl wait -n brain --for=condition=Ready pod/operator
kubectl exec -n brain -it operator -- python -m brain.operations.gaps
kubectl delete -n brain pod/operator
```

A definition file for `onboard` goes in with `kubectl cp` to `/tmp`. The pod's Git mirrors are its own and go with it.

On Kubernetes the pod runs as the image's user 10001 and needs no `fsGroup` to read the entered credentials, which that user
wrote. On OpenShift a pod that a cluster administrator creates directly may get another security context constraint than
the deployments, and so the image's user, who may not read them (not tried): ask for the restricted one with the annotation
`openshift.io/required-scc`.

A Job made from the CronJob `purge` with `kubectl create job --from=cronjob/purge` is a **real** purge. To count what is due
and change nothing:

```bash
kubectl create job -n brain purge-dry-run --from=cronjob/purge --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].args += ["--dry-run"]' | kubectl create -n brain -f -
```

Every entry point of the image:

| Command | Where it runs |
|---|---|
| `python -m brain.api` | deployment `api` |
| `python -m brain.worker` | deployment `worker` |
| `python -m brain.worker.console` | deployment `console` |
| `python -m brain.operations` | deployment `metrics` |
| `python -m brain.core.migrate upgrade` | job `migrate` |
| `python -m brain.operations.database_roles apply` or `check` | job `migrate` (`apply`); `check` in a pod made from that job |
| `python -m brain.core.s3_content_store ensure-bucket` | job `prepare-store` |
| `python -m brain.operations.purge` | cronjob `purge` (first with `--dry-run`, below) |
| `python -m brain.core.content_check` | cronjob `content-check` |
| `python -m brain.operations.operator_identity` | operator pod |
| `python -m brain.worker.onboard` | operator pod |
| `python -m brain.operations.retire` | operator pod |
| `python -m brain.operations.gaps` | operator pod |
| `python -m brain.worker.reindex` | operator pod |
| `python -m brain.worker.rebuild_index` | operator pod |
| `python -m brain.mcp` | not deployed yet: M12-37 adds its manifest |
| `python -m brain.evaluation.embedding_main` | the embeddings evaluation, not part of a deployment |
| `python -m brain.extraction.docling_child` | started by the worker; never by hand |

## Volumes

| Claim | Access | Size | Mounted by | What makes it grow, and how to see it |
|---|---|---|---|---|
| `git-mirrors` | `ReadWriteMany` | 20Gi | worker, purge | the history of every synced repository; `du -sh /data/git-mirrors` in the worker. `BRAIN_GIT_MAX_MIRROR_BYTES` bounds one |
| `console-mirrors` | `ReadWriteOnce` | 5Gi | console | repositories that were dry-run in the console; `du -sh /data/git-mirrors` in the console |
| `source-credentials` | `ReadWriteMany` | 100Mi | console (writes), worker, operator (read) | a few hundred bytes for each entered credential |
| `zoekt-spool` | `ReadWriteMany` | 10Gi | worker, indexer, purge | archives that wait for the indexer; more than a few entries for long means the indexer is behind (`ls /data/spool/requests`) |
| `zoekt-index` | `ReadWriteOnce` | 20Gi | indexer (writes), Zoekt (reads) | the code of every indexed repository; `du -sh /data/index` in the pod `zoekt` |

- **Without `ReadWriteMany`:** patch those claims to `ReadWriteOnce` and keep every pod that mounts them on one node
  (`nodeName`, or pod affinity). The operator pod mounts `source-credentials` too.
- The console has a mirror volume of its own, on purpose: Git reads a mirror's own configuration, so a shared volume would let
  whoever controls the console run a command in the worker.
- The spool and the entered credentials are subdirectories (`requests`, `entered`) that an init container makes with mode 2770
  (`base/shared-directory.sh`): the root of a volume belongs to root and keeps rights for others.

## Differences from the Compose stack

- **Not here:** PostgreSQL, the object store, OpenSearch and the sources are yours. `operator-identity` is a step of a
  person, and the three `*-init` services are replaced by init containers and `fsGroup`.
- **Probes:** the API has HTTP probes (`/healthz` for liveness, `/readyz` for readiness), and every liveness probe waits for
  a startup probe.
- **Indexer:** its command names the subdirectory `requests` of the spool.
- **CPU:** the Python processes have a request and no limit (Compose limits them to 1); set one in your overlay if you want
  it. Tika (2), Zoekt and its indexer (1 each) have Compose's limits, because Java and Go size themselves by the CPUs they see.
- **Replicas:** the API has two. **Volumes:** the console has Git mirrors of its own ("Volumes").

## Processes

- **Worker:** one replica. 1536 MiB at least with `BRAIN_WORKER_CONCURRENCY=1`, and 1400 MiB more for each further handler;
  `BRAIN_DATABASE_POOL_MAX` at least `2 * (concurrency + 1)`. It has 10 minutes to stop; a job still running is killed and
  runs again when its lease has expired.
- **Start:** every container with a liveness probe has five minutes to start (a startup probe). Tika took two on a loaded
  machine; after that the probes are those of the Compose stack.
- **API:** two replicas; the rate limits count for each replica.
- **Purge:** daily. Until `BRAIN_PURGE_RETENTION_SECONDS` is set in the ConfigMap `brain-purge` it refuses with
  `refused: no retention policy` and removes nothing, so its job shows as failed.
- **Bucket check:** weekly. A refusal leaves a failed job (`docs/developer-commands.md`, "Checking the bucket").
