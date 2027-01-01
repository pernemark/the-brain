# Running The Brain on Kubernetes or OpenShift

Manifests for every process of the image, the service for Office files among them, for Zoekt and its indexer, and for
Apache Tika with OCR (`docs/work/M12-11.md`, M07-6). They use Kustomize and need nothing else.

| Directory | What it is |
|---|---|
| `base/` | everything; not applied on its own |
| `kubernetes/` | `base` with user 10001, group 0, and an `fsGroup` (2000) for the pods with a shared volume |
| `openshift/` | `base` without any user or group id; the DNS rule names `openshift-dns` |
| `tools/` | the pod for the commands a person runs |

**You bring** PostgreSQL 16 or later with `max_connections` of 150 or more ("Database connections"), an S3-compatible object store, OpenSearch with its security plugin and TLS, and, if
wanted, an embeddings service. **You decide** the image and its registry, the hosts and addresses, the sizes, who may reach
the API, the MCP server and the console, which callers get a token, the purge's retention window, and backups.

**Until the Secret `brain-caller-tokens` names a caller, the read API answers every run with `401` and the MCP server every tool
call.** A caller is a service identity with a token of its own: `docs/developer-commands.md`, "Caller tokens". The metrics
listener has no authenticator yet and answers every scrape with `401`. The console works with its operator token.

**Before a source with real content:** no real source system has been tried with The Brain. Whether one may be connected is the
decision of whoever runs the installation, not of this guide. What the platform does not promise about changes of rights while it
reads is in `docs/developer-commands.md`, "Source onboarding".

To leave the MCP server out, set its replicas to 0 in your overlay:

```yaml
# leave out the MCP server: under patches in your overlay
  - target: {kind: Deployment, name: mcp}
    patch: |-
      - {op: replace, path: /spec/replicas, value: 0}
```

## What was tried, and what was not

The manifests were installed on a `kind` cluster (one node, Kubernetes 1.30, the `kubernetes` overlay) with synthetic
stand-ins for the four services: the jobs ended, every pod was ready, the console answered, a synthetic web source was
synced, extracted and indexed, the purge and the bucket check ran, and with a CNI that enforces network policies the
reachable pairs were those of "Network". The `openshift` overlay was run in a second namespace of that cluster with one
arbitrary user id in group 0: every pod was ready (Tika needed several minutes on a loaded machine).

**They were not tried on OpenShift, on a cluster with more than one node, with a storage class that offers
`ReadWriteMany`, or with a real source system, and the upgrade of a running installation was not tried.** That installation
ran before the CPU limits of Tika, Zoekt and its indexer and `suspend: false` of the schedules were added, and before the MCP
server: **the MCP server was not tried on any cluster.** It was tried as the Compose service `mcp`, and its manifests were
rendered and checked against the schemas. The claims for
`ReadWriteMany` were `ReadWriteOnce` in that run. **The operator MCP server was not tried on any cluster either,** nor whether a Secret that
is made or deleted while the console runs reaches its pod; it was tried in the Compose stack, with the MCP library's own client.
A run on a real cluster is the integration gate, which the owner marks.
A network policy does nothing without a CNI that enforces it:
check yours.

## The image of Tika

Tika reads the scanned pages of PDFs and images with Tesseract, so its image is not the upstream one but the stage `tika` of
the repository's `Dockerfile`: `apache/tika:4.3.0` by digest with Tesseract and the language data of English, Swedish,
Norwegian, Danish and Finnish at exact versions (`scripts/dev/tika-image/`). Build it and push it beside the platform's image,
and name both in your overlay:

```bash
docker build --target tika -t registry.example.org/platform/brain-tika:2026-12-29 .
docker push registry.example.org/platform/brain-tika:2026-12-29
```

The build downloads Ubuntu packages. If the distribution has taken one of the versions away, it fails and takes no other.
**The upstream image does not start with `tika-config.json`** (tried: the server ends with exit 255 and says that the engine
`tesseract` advertises no media types), so the pod never becomes ready, and documents that need Tika are set aside until it is.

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
  - name: brain-tika
    newName: registry.example.org/platform/brain-tika
    newTag: "2026-12-29"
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
the ConfigMap `brain-sources`, which these three, the API and the MCP server read. When your overlay sets `BRAIN_OPERATOR_IDENTITIES` of
`brain-console` or `brain-operator` itself, keep both names, `operator` and `operator-mcp`. A generated ConfigMap has no hash in its name, so after a change of a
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
| `brain-database-api` | `database_password` | api, mcp |
| `brain-database-worker` | `database_password` | worker |
| `brain-database-console` | `database_password` | console |
| `brain-database-metrics` | `database_password` | metrics |
| `brain-database-purge` | `database_password` | purge, content-check, request-runner |
| `brain-database-operator` | `database_password` | operator |
| `brain-store-reader` | `content_store_access_key`, `content_store_secret_key` | api, mcp, operator |
| `brain-store-writer` | `content_store_access_key`, `content_store_secret_key` | worker, purge, content-check, prepare-store, request-runner |
| `brain-search-reader` | `search_password` | api, mcp |
| `brain-search-writer` | `search_password` | worker, purge, operator, request-runner |
| `brain-operator-token` | `operator_token` | console |
| `brain-operator-mcp-token` (optional) | `operator_mcp_token` | console |
| `brain-caller-tokens` (optional) | `caller_tokens` | api, mcp |
| `brain-ca` | `database_ca.pem`, `search_ca.pem` | migrate, api, mcp, worker, console, metrics, purge, content-check, operator, request-runner |
| `brain-embeddings` (optional) | every key | api, mcp, worker, operator |
| `brain-source-secrets` (optional) | every key | worker, console, operator |

- `brain-ca` holds the certificates that PostgreSQL and OpenSearch are checked against. The console and the metrics listener get
  the database's only. For an object store with a private CA, set `AWS_CA_BUNDLE` and mount the file in your overlay.
- `brain-source-secrets` holds the files a source's `*_ref` settings name. Its keys, and those of `brain-embeddings`, must not
  repeat a name of this table: the pod does not start then.
- The operator token is at least 32 characters (`openssl rand -hex 32`). It is mounted as part of a directory, so a new value
  is seen without a restart, after the kubelet has updated the volume. The token of the operator MCP server
  ("The operator MCP server" below) has the same form and must be another one: while both are the same, that server refuses everyone.

### Database users

The owner of the tables (`brain`) runs the migrations. Make the six roles and one login user for each process, as
`docs/developer-commands.md`, "Database roles", says, with the user names of the ConfigMaps: `brain_api_user` (the MCP server too),
`brain_worker_user`, `brain_console_user`, `brain_metrics_user`, `brain_operator_user`, `brain_purge_user` (the purge, the bucket check and the request runner).

### Store users

Two users of the object store. The read API, the MCP server and the operator pod must not have the one that writes. The policies, for the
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

`base/network.yaml` denies all traffic of the namespace and then allows each pair that needs it. Zoekt, Tika and the service
for Office files have no authentication: these rules are what keeps others out, so **the cluster's network plugin must
enforce NetworkPolicy**.

`tika` and `office-extractor` parse what a stranger wrote. The worker reaches each on its one port, and **neither has a rule
out, DNS included** (M07-17). "What remains" under "The extraction services" says what that does not stop.

- Set the addresses of `to-database`, `to-store`, `to-search` and `to-embeddings` (and the same in `tools/operator-pod.yaml`).
  A rule takes addresses, not names. For a service inside the cluster use a `namespaceSelector` and `podSelector`.
- `to-sources` opens port 443 to public addresses for the worker and the console. For an internal source add its address here
  and its host to `BRAIN_FETCH_ALLOW`; an SMB share needs port 445.
- Label the namespace of the ingress `brain.example/ingress=true` and that of the monitoring `brain.example/monitoring=true`.
  Without the labels nothing reaches the API, the MCP server, the console or the metrics listener.
- The MCP server may reach what the API may reach, and the same namespace may reach it.
- DNS is allowed to `kube-system` (`openshift-dns` on OpenShift). A node-local DNS cache needs a rule of its own.
- Behind an ingress set `BRAIN_API_TRUSTED_PROXIES` (ConfigMap `brain-api`) to the ingress's own addresses and no others;
  without it all callers share the rate limit of the ingress (`docs/developer-commands.md`, "Client key"). The MCP server
  reads the same setting.
- The listeners speak plain HTTP, and TLS ends at the ingress or proxy (ADR 0004). The tokens of callers and the operator
  token pass between that and the pod, so the way there has to be trusted.
- The console is not published: no Ingress and no Route. Who may reach it is your decision (ADR 0004). The metrics listener has
  no limit before authentication.

## Installation

The order matters, and Kustomize has no hooks, so each step selects its objects by a label. `overlay` is your directory.

1. By the administrator of the database, on **PostgreSQL 16 or later**: the database, the owner of the tables, the six roles
   and the login users; `max_connections` of 150 or more ("Database connections"). Without the roles and users the second
   step of `migrate` ends with exit 3, and on an older server with exit 2.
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
   `python -m brain.operations.operator_identity add operator`. The operator MCP server stays off; who wants it switches it on later
   ("The operator MCP server").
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
kubectl scale -n brain deployment/request-runner --replicas=0
kubectl wait -n brain --for=delete pod -l app.kubernetes.io/component=request-runner --timeout=2m
kubectl scale -n brain deployment/worker --replicas=0       # migrations can build indexes that block writes
kubectl wait -n brain --for=delete pod -l app.kubernetes.io/component=worker --timeout=11m
kubectl delete -n brain job/migrate                          # a Job cannot be changed
kubectl apply -n brain -k overlay -l brain.example/phase=setup
kubectl apply -n brain -k overlay -l brain.example/phase=migrate
kubectl wait -n brain --for=condition=complete --timeout=30m job/migrate   # go on only when this succeeds
kubectl apply -n brain -k overlay -l brain.example/phase=processes
kubectl apply -n brain -k overlay -l brain.example/phase=schedules
```

Run the lines one at a time. The first upgrade to a release with the request runner has none yet: its two lines find nothing, go on. If
`migrate` fails, stop: the worker and the request runner are at 0 and the schedules are suspended, and all stay so.
Read `kubectl logs -n brain job/migrate --all-containers`, mend the cause, then delete the job and apply it again. Do not
apply the processes before it has succeeded.

**An installation whose own settings do not set `BRAIN_OFFICE_EXTRACTOR_ENDPOINT`** (an overlay that sets all of the worker's
settings, or a deployment without these manifests): set it before the worker of this version starts. While it is unset, `docx` and
`pptx` go to Tika where you run it and `xlsx` is not read, and once it is set the worker walks the stored Office documents again.

The other processes go on meanwhile. Suspend both CronJobs and bring the request runner to 0 also **before a restore** of the database or the bucket, and keep
them suspended until it is complete. Suspending does not stop a job that already runs: look with `kubectl get jobs -n brain`
and wait for it to end, above all before a restore. Start the schedules again with the last line above; it sets
`suspend: false`, and brings the request runner back where your overlay has it on. **So an upgrade switches both schedules on, also one that you had suspended by hand before.** To keep one
off, for example the purge during a legal hold, set `suspend: true` in your overlay, not only with `patch`. **During a legal hold the
request runner has to be at 0 too:** take its patch ("The request runner") out of the overlay and apply it, since it carries out a purge
that a person has confirmed, whatever the CronJob's state. The hold is in force only when its pod is gone too: the line with
`kubectl wait` above.

**Before you go back to a version from before M13-17,** look at the sources that nobody has confirmed (the console, or
`SELECT name FROM sources WHERE unconfirmed AND removed_at IS NULL;`), and confirm or remove each: an older version does not know the mark
and switches them on without a word.

**From a version from before M13-36** the operator MCP server gets a new address: port 8082 of the Service `console`, no longer 8081, where
`/mcp` is `404` now. Change your proxy ("A proxy in front of the console and the operator MCP server") and a NetworkPolicy of your own, and give
each client the new address. An overlay that sets all of `brain-console` itself needs `BRAIN_OPERATOR_MCP_HTTP_PORT: "8082"` there: without it
there is no operator MCP server, and the console's log says so once at the start.

## After a restore of the database

It has more steps than an upgrade, because what people have decided since the backup is lost with it. They are in
`docs/developer-commands.md`, "After a restore", in the order in which they have to be done. **The SQL
of that list (steps 5 and 7) runs with your own client, as the owner of the tables:** the image has none, and the operator pod has
the operator's database user, which may not do all of it. The rest is done here with:

- step 1, everything stopped: both `patch` lines above, then
  `kubectl scale -n brain deployment/api deployment/mcp deployment/console deployment/worker deployment/request-runner deployment/metrics --replicas=0`, and
  wait until no pod of the worker and none of the request runner is there: a purge can still be at work in it;
- step 2, in the operator pod ("Commands a person runs"), if the old database still answers. **Leave this step out once the database was restored or a
  replica took over.** The file holds addresses, names and principals: keep it as safely as a backup. **Make one after each change of what people
  decide, and at least each day:** the old database may not answer when you need one. `$BACKUPS` is the directory of your backups:

  ```bash
  umask 077
  kubectl exec -n brain operator -- python -m brain.operations.decisions save > "$BACKUPS/decisions-$(date -u +%Y%m%dT%H%M%SZ).json"
  ```

- step 3, the migrations and the rights of the database's roles: delete the job `migrate`, then the phases `setup` and `migrate` as above, which
  apply both. `database_roles check` runs in a pod made from that job ("Commands a person runs"). **Not the phase `processes`:** it starts the
  API and the MCP server with the others;
- step 4, in the operator pod: `python -m brain.operations.decisions sources-off` switches every source off **and takes every request out of the
  queue.** Without that the console, the worker and the request runner carry out by themselves what the backup still has as queued, a purge that
  was confirmed before the restore too. A request that was taken out is shown as `lost`, and nobody carries it out. **Keep what it
  prints:** a source that it does not name was off already. Then `operator_identity disable operator-mcp`, if there is one;
- step 5: in the first line the time of the file and a word on where it was made, then what differs. **Which file counts, and what the four words
  ask of you, is in `docs/developer-commands.md`, step 5; one with `a-replica` never does. If in doubt, none counts: then a person looks at each
  source before it is switched on, and what they do not know stays off.** It ends with 4 when something differs, with 0 when nothing does:

  ```bash
  kubectl cp -n brain "$BACKUPS/decisions-TIME.json" operator:/tmp/decisions.json
  kubectl exec -n brain operator -- python -m brain.operations.decisions compare /tmp/decisions.json
  ```

  **A source may be switched on, once all is right, only when it was `on` in the file and step 4 named it. A line without `more` can be a decision
  made in the database that came back:** give no access back because of the file alone. For what was decided after the file go by your own records.

  First the identities, in the operator pod, before the console starts. Look with `operator_identity show` at every name in
  `BRAIN_OPERATOR_IDENTITIES`, the console's own `operator` too: an older backup brings back one that was disabled since, and with it whoever
  had its token. Disable it again; `operator-mcp` stays disabled. Those that read content are put right with
  `python -m brain.operations.service_identity` (`list`, `show`, `disable`, `set-sources`, `set-principals`, `enable`). Then `kubectl scale -n brain deployment/console --replicas=1`, and every
  source is put right in the console before it is switched on;
- step 6, in the operator pod, **after every restore**: `python -m brain.worker.rebuild_index rebuild`;
- step 7: `kubectl scale -n brain deployment/worker --replicas=1`;
- step 8, only then the readers: the phase `processes`, and last the phase `schedules`, which starts the request runner where your overlay has it on.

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

On OpenShift the DNS rule of this pod is different too (without it the pod resolves no name), and the pod asks for its
security context constraint:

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
  - target: {kind: Pod, name: operator}
    patch: |-
      - {op: add, path: /metadata/annotations, value: {openshift.io/required-scc: restricted-v2}}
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
`openshift.io/required-scc: restricted-v2` on the pod, which the OpenShift patches above set (`metadata.annotations` of
`tools/operator-pod.yaml`).

A Job made from the CronJob `purge` with `kubectl create job --from=cronjob/purge` is a **real** purge. To count what is due
and change nothing:

```bash
kubectl create job -n brain purge-dry-run --from=cronjob/purge --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].args += ["--dry-run"]' | kubectl create -n brain -f -
kubectl wait -n brain --for=condition=complete --timeout=30m job/purge-dry-run
kubectl logs -n brain job/purge-dry-run      # a line for each class: due <name>: <count>
kubectl delete -n brain job/purge-dry-run    # before the next dry run: the name is taken until then
```

Without a retention window the job fails instead: its log says `refused: no retention policy`, and `kubectl wait` runs into
its time limit. The command that makes the job was tried against a stub of the Kubernetes API only, not on a cluster; the
three lines after it were not tried.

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
| `python -m brain.operations.request_runner` | deployment `request-runner`, off until you switch it on ("The request runner") |
| `python -m brain.operations.operator_identity` | operator pod |
| `python -m brain.operations.service_identity` | operator pod |
| `python -m brain.worker.onboard` | operator pod |
| `python -m brain.operations.onboard` | no command; it ends with 2 and names `python -m brain.worker.onboard` |
| `python -m brain.operations.retire` | operator pod |
| `python -m brain.operations.revisions` | operator pod (`count`); `remove` needs the rights and secrets of the purge (`docs/developer-commands.md`, "Removing an earlier revision") |
| `python -m brain.operations.decisions` | operator pod ("After a restore of the database") |
| `python -m brain.operations.gaps` | operator pod |
| `python -m brain.worker.reindex` | operator pod |
| `python -m brain.worker.rebuild_index` | operator pod |
| `python -m brain.mcp` | deployment `mcp` |
| `python -m brain.evaluation` | the benchmark tasks against a running read API, not part of a deployment |
| `python -m brain.evaluation.embedding_main` | the embeddings evaluation, not part of a deployment |
| `python -m brain.extraction.docling_child` | started by the service for Office files; never by hand |
| `python -m brain.extraction.office_service` | deployment `office-extractor` |

## The operator MCP server

The console's process serves a second MCP server at `/mcp`, for a client that helps an operator
(`docs/developer-commands.md`, "Operator MCP server": its tools, its refusals and its errors). It has a port of its own, 8082
(`BRAIN_OPERATOR_MCP_HTTP_PORT` in the ConfigMap `brain-console`), with nothing else on it. **It is off after an installation and after
an upgrade,** until a person does two things: makes the Secret `brain-operator-mcp-token`, and makes the identity `operator-mcp`. No job
and no manifest does either. The commands of the identity run in the operator pod ("Commands a person runs").

1. **On.** Write a token of its own into a file, never the console's; the file keeps it off the command line. Any
   path outside a repository will do. Then the identity:

   ```bash
   (umask 077 && openssl rand -hex 32 >"$HOME/operator_mcp_token")
   kubectl create secret generic -n brain brain-operator-mcp-token --from-file=operator_mcp_token="$HOME/operator_mcp_token"
   kubectl exec -n brain operator -- python -m brain.operations.operator_identity add operator-mcp
   kubectl exec -n brain operator -- python -m brain.operations.operator_identity show operator-mcp
   ```

   The last line has to say `state: enabled`, `principals: 0`, `sources: 0` and `listed: true`. The console sees the token without a
   restart when the kubelet has renewed the volume, which can take a minute or two. Kubernetes documents that for a Secret that is made
   after the pod too; it was not tried. If `/mcp` stays `401`:

   ```bash
   kubectl rollout restart -n brain deployment/console
   ```

   This ends the page's connections and every call under way, a connection test included.
2. **The client.** Its address is `/mcp` at port 8082 of the Service `console`, over TLS through your proxy (below), and its one header
   `Authorization: Bearer <the content of the file>`. Keep the token in a file that only the client's user can read, or in the client's own
   store for secrets, not on a command line and not in a file that is shared or committed; then delete the file that you made here. The first
   call is `list_sources`. A client on somebody else's servers cannot reach it, and it is not for the internet. **It needs no way to
   the console's port, 8081:** give it none, in the proxy and in your NetworkPolicy.
3. **When it is refused.** `401`: the token. There is no Secret, its value is empty or shorter than 32 characters, the volume is not renewed
   yet, or it is the console's token. `403`: the identity (`show` above), or the client sends an `Origin` header. `404`: the console's
   port, 8081, which was the address before M13-36; a proxy that does not pass `/mcp` on; or another process. **No connection at all:**
   `BRAIN_OPERATOR_MCP_HTTP_PORT` is not set, and the console's log has a warning that names it. `503`: too
   many requests at once (below), a body that did not come in time, or the file of the token could not be read within 4 seconds, which says
   nothing about the token: try again. **The connection ends without an answer:** the call was too large, or refused before all of it was
   read (a wrong token among others), or the port had no place left (below). Try with a small call such as
   `list_sources`, which gets its answer. **For a call that changes something look at the source before you call again.**
4. **A new token.** The one before it works until the kubelet has renewed the volume; the restart above ends that at once:

   ```bash
   (umask 077 && openssl rand -hex 32 >"$HOME/operator_mcp_token")
   kubectl create secret generic -n brain brain-operator-mcp-token --from-file=operator_mcp_token="$HOME/operator_mcp_token" --dry-run=client -o yaml | kubectl replace -n brain -f -
   ```

   Give it to the client and delete the file. When both Secrets held the same token, replace both: the console's has been in a client's hands.
5. **Off, at once,** from the client's next call on:

   ```bash
   kubectl exec -n brain operator -- python -m brain.operations.operator_identity disable operator-mcp
   ```

   This refuses the tool calls. It does not stop the reading of bodies: a client that floods goes on taking some of the page's time.

   It also ends what the client asked for and nobody had to confirm: the worker and the request runner do not carry that out either. What a
   person has confirmed goes on. Taking the name off `BRAIN_OPERATOR_IDENTITIES` alone does not stop those two processes.

   **What the client asked for before** (a connection test, `test_source`): one that is at work ends within about two minutes. One in the queue
   is ended by the command itself: nobody carries it out, also when you enable the identity again. One that waits for a person cannot be confirmed while the client is off. Taking the token away alone, as below, stops no request: disable the identity as well.
   A connection test that a client asked for goes on when its source is edited, removed or switched off, or its approval is taken away,
   with the credential and the address that it began with, until it ends, up to its `timeout_seconds`, 15 minutes at most. To end it: "Test
   connection" of any source on the page, at once, or disable `operator-mcp`, within about two minutes. A person who confirms another request ends
   it too. **One that a person confirmed** gives way to nobody and goes on without `operator-mcp`: it ends within about two minutes when the
   operator who confirmed it is disabled ("How to stop a confirmed request"), and not when the source is switched off. A set-up whose
   later step would switch the source on, or approve its credentials, is ended by switching off, or by taking the approval away.

   **No operator pod runs** (it ends itself after 8 hours), a client floods, or it is off for good: delete the Secret, and restart the console
   with the last line of step 1. Then no body is read any more. Until that restart the old token can go on working:

   ```bash
   kubectl delete secret -n brain brain-operator-mcp-token
   ```

   The console and its token go on working. A disabled identity stays so; `add` refuses it with exit 3, and the way back is the line below. **If
   the token leaked, make a new one first,** as under 4 and with the restart: `enable` lets in whoever has the present one. **Then, before `enable`, reject
   every request that waits under Requests** in the console: the server cannot tell his requests from yours, and after `enable` they could be
   confirmed again. **And look through
   what he can have changed,** in the console: the sources that nobody has confirmed, those that were switched off or lost their approval, and
   the schedules of all. The server cannot tell what he did from what your own client did. Look only `BRAIN_OPERATOR_TIMEOUT_SECONDS` (10 s by
   default) after the `disable`, or after the restart: a change that was let in before it and waits for a lock is still stored.

   ```bash
   kubectl exec -n brain operator -- python -m brain.operations.operator_identity enable operator-mcp
   ```

6. **What the client sees** goes to the provider of its model: names of sources, their settings and addresses, names and external ids of
   collections, the names of operator identities that are asked for, names of the database's roles, login users and objects, names of
   adapters, error classes, counts, times, among them when a credential was stored (`stored_at`, of a source and of a request), the revision ids of stalled items, and of the requests who confirmed or rejected each. `check_database_roles` tells the provider how the
   database's users are called, and some can be persons. It also names objects of the whole database, outside the platform's schema too, says what weakens it (extra
   attributes, rights given to a user by name), and answers for each `prefix` in the same PostgreSQL. No password is among it. The name and the external id of
   a collection can be the address of a site or the name of a person, for a personal space. The counts of `list_gaps` include items that nobody may see: they are for
   operators, not for users. A
   credential that was entered in the console or is kept in a file is never shown; `get_source` says since when each is stored (`stored_at`), and its
   `source_state` is another one when somebody has stored a value again. **A secret that somebody wrote into an ordinary setting
   can be**, so look through the settings first.

**What a client may change.** What nobody has confirmed yet, a client may change; what a person has confirmed, only a person changes: for other
settings of such a source, the removal of a source, a collection and the operator identities the client asks, and a person confirms. So it can
add sources, which stay off and are read by nobody until a person has confirmed their settings, and change those; it can switch every source off,
sync one that is on, take an approval away, and change the schedules of every source whose settings are not over 128 KiB. It can ask for a connection test; the
console carries it out, and it stops when a person tests a connection or confirms a request. For a source whose settings nobody has confirmed the
request waits, for up to 24 hours, until a person confirms or rejects it under "Requests" in the console: only there, and only while the client is
switched on. It cannot enter or approve a credential, confirm a request or switch a source on. It can ask a person to do the first
four of these for one source (`set_up_source`): the person types the credential in the console and confirms once. The limits, and what to do when a client meets the bound of 20 sources that nobody has
confirmed: `docs/developer-commands.md`, "Operator MCP server".

**The retention window at the console.** A person who confirms the retirement of a collection is told how long it can be taken back, so the
Deployments `console` and `metrics` read `BRAIN_PURGE_RETENTION_SECONDS` from the ConfigMap `brain-purge`, as the purge does. They read it at
their start: after a change `kubectl rollout restart -n brain deployment/console deployment/metrics`. While it is not set, the console says only
that the process that deletes can have a window.

**One client can block it.** At most 16 requests with the token are held at once, and one more is `503`. A client that does not read its
answers holds its places without a limit of time. That blocks `/mcp` for every client, not the console. `disable` refuses the next call and
frees no place that is held; the restart above does. Of the 16 at most four are for bodies of more than 8 KiB (those with settings), so four
such answers that nobody reads keep out every large call of the others. A proxy in front
bounds it ("A proxy in front of the console and the operator MCP server").

**So can whoever reaches its port, without a token.** At most 64 connections are open there, and one more is closed at once, without an
answer; the log says `operator mcp connections refused`, once a minute at most. Each connection serves one request, and one that has not sent the head of it within 10
seconds is closed. So the 16 places need a good token, and the 64 need none: one silent connection every 0.16 seconds is enough to keep them
all, and no client gets through. The page goes on, and a person can switch every source off meanwhile: before the token is looked at, a
connection gets a head of about 16 KiB and 100 lines and some 10 KiB of its body read, 2 KiB at a time. A bound for each client in
the proxy keeps such a one away. It also fills the log, with a record for each request, hundreds to some thousands a second, so let what keeps the logs rotate
them (Kubernetes does; Docker's default `json-file` does not unless it is told).

**It can slow the page down.** One call of a tool works at a time, with a pause after it, and `disable_source` is not among them, so the page
goes on beside a client that calls in a loop. Large bodies take turns as well, before they are parsed, and a fifth at once is `503`. A client that
sends without a pause on many connections still takes some of the page's time: in the measurements a person's switching off took under a second
in the middle, and up to a few on a machine that other work filled. **If it takes long
or ends with an error, look whether the source is off. If it is not, switch it off with the command below,** which needs nothing of the
console. Taking the token away ("Off, at once" above: the Secret deleted and the console restarted) ends the reading of bodies: the token is
looked at before a body is read. Disabling the identity refuses the client's calls, but its bodies are read and parsed all the same.
`list_gaps` waits only for another `list_gaps`.

**Whoever reaches the console's own port, 8081, can stop the page by opening connections without end,** without a token. There the server
cannot tell a person from anybody else, so it has no bound. A person's request can then wait for a minute and more and end with an error; the
page comes back by itself within about half a minute once they stop. So let only people's browsers reach that port, through a proxy that
bounds the connections of each ("A proxy in front of the console and the operator MCP server") and takes the whole request before it passes it on, as
nginx does by itself. What one connection may cost before its token is
looked at is bounded by the server, there and at every other listener (`docs/developer-commands.md`, "What a listener reads before the token").

**A command switches a source off without the console:** `python -m brain.worker.onboard disable NAME`, in the operator pod ("Commands a
person runs"). It needs the database alone and asks nothing back, so take it when the page does not answer. **The source is off when the
command has ended with exit code 0, and only then:** 3 is a name that no source has, or a removed source; 2 is a line that it does not
understand (quote a name with blanks, and put `--` before one that begins with `-`); 1 is anything else. After 1 run it again: that does no harm, and `changed` says
whether the source was still on. With "its requests were not ended" the source is off, and a request goes on that would switch it on again
("How to stop a confirmed request"). The command waits as long as somebody holds the source, for example a console that stands still in the
middle of a write. When it has waited for 10 seconds it says so: restart the console (the last line of step 1), which frees the source, and
the command goes on by itself. **When the page stood still, restart the console in any case and run the command once more:** when it goes on,
the console can still carry out a "Switch on" that somebody had clicked before. `python -m brain.operations.onboard` is not a command: it
does nothing, says so and ends with 2.

**A client that leaves.** Its statement in PostgreSQL is cancelled, and its places (of the 16, of the 4 calls at once, the one of the
long `list_gaps`) and its database connection are free when the statement has ended there, usually at once. When the server does not
answer the cancel request, the connection is closed after a few seconds. **Such a lost statement can go on until its time limit**, whatever closed the
connection, a restart of PostgreSQL too. So it holds one of the 4 for that limit and 1 second more: 11 seconds by default, 121 for the longest
`list_gaps`. Four of them hold back every tool but `disable_source` for that time (`rate_limited 1`); a lost `disable_source` takes one of its
own two places. The console page goes on working. Whether a change was stored whose client has left, the server cannot say: look in the console.

**A long `list_gaps` is one for both doors,** a lost one too: while a client has one, a person who asks the console's API for one gets `busy`.

## The request runner

The process that carries out what an operator asked for over MCP, or on the console, and that needs the rights of the purge: the purge and its
count, the check and the repair of the bucket (`docs/developer-commands.md`, "The request runner"). **It deletes stored content for good, once a
person has confirmed that on the console.** A client asks for these over MCP; while the runner is off such a request only waits.

**It is off after an installation and after an upgrade.** While it is off, a request stays in the queue and is shown as `expired` after 24 hours.
To switch it on:

```yaml
# switch on the request runner: under patches in your overlay
  - target: {kind: Deployment, name: request-runner}
    patch: |-
      - {op: replace, path: /spec/replicas, value: 1}
```

```bash
kubectl apply -n brain -k overlay -l brain.example/phase=schedules
```

- **Never more than 1 replica.** Two would do no harm and help nothing.
- The line above also sets both CronJobs as your overlay has them.
- `BRAIN_PURGE_RETENTION_SECONDS` is in the ConfigMap `brain-purge`, which the runner reads at its start: after a change
  `kubectl rollout restart -n brain deployment/request-runner`, and count again before a purge.
- **Not during a legal hold, and not beside a restore** ("Upgrade", "After a restore of the database").

## How to stop a confirmed request

A connection test, the steps that set a source up, and the confirmed changes (an edit, the removal of a source, a collection, an operator
identity) are what the console carries out; a purge and a repair of the bucket the request runner; a rebuild of the index the worker.

Switching off the client that asked does not stop a request that a person has confirmed: it is carried out in the name of that person. To stop
it, do one of these:

- Switching a source off ends every request that would switch it on. Taking its approval away ends every request that would approve its
  credentials. This holds also when the source was off, or there was no approval, already. For a source that is off or a draft, switch it off
  with the command `python -m brain.worker.onboard disable NAME`: the switch on the page can only switch such a source on. **Do not count on it
  for any other request.** One that tests the connection goes on. One that approves the credentials can go on when you only switch the source
  off: take the approval away as well.
- A confirmed change has its own way as well:
  - an edit: "Save other settings for the source yourself. The request then finds that they have changed, and does nothing."
  - retiring a collection: "It can be taken back: reinstate the collection, before the purge has deleted its copies."
  - taking a collection back: "Retire the collection."
  - adding or allowing an operator: "Disable that identity."
  - removing a source, blocking an operator: only the sentence for every request. It is done in one moment.
  - a purge: "Stop the process `request-runner`. What was deleted by then cannot be brought back."
  - a repair of the bucket: "Stop the process `request-runner`. What was changed by then stays changed."
  - a rebuild of the index: only the sentence for every request. The search goes on with the index that is in use.
- **A purge or a repair:** disable the operator that confirmed it, and enable it again (as below) before `request-runner` is started, so
  that nothing of it is left in the queue. That alone is enough as well; stopping the process is only faster.
- For every request, whatever it does, or when you are in doubt: disable the operator that confirmed it. The page of the request names it.
  First look with `operator_identity show NAME`: `listed` must be true, `principals` and `sources` 0, else it cannot be enabled again with this
  command. Then `operator_identity disable NAME`, then `operator_identity enable NAME`. This ends everything that is under way or in the queue in
  that name: what is in the queue at once, what is under way within about two minutes.
- If a token has leaked, disable the operator and do not enable it before it has a new token ("Off, at once").

What was done by then stays done.

**Exit code 1 with "its requests were not ended, run this again":** the source is off, or its approval is gone, and the requests go on. Of an operator the
command says "Not known to be off: a request that goes on can switch it on again", and of a collection "Not known to be retired": a request that is
under way can have switched it on, or shown it, at that moment. Somebody held a request or the whole table (a migration, an index that is
built), or the role of the command lacks a
right (`database_roles apply`). Run the same line again until it ends with 0: only then is it over. On the page and over MCP the same is
`unavailable`. The page then shows the source as off, and its switch can only switch it on: repeat it with
`python -m brain.worker.onboard disable NAME`.

**The request runner's own.** A purge, or a repair of the bucket: stop the process `request-runner`. It ends within 30 seconds. A rebuild of
the index is the worker's: disable the operator that confirmed it; it ends within about two minutes, and the search goes on with the index
that is in use.

Before you start `request-runner` again, make sure that nothing of it is left in the queue: else it goes on with the next request.

What was done by then stays done. What a purge has deleted cannot be brought back.

```bash
kubectl scale -n brain deployment/request-runner --replicas=0
kubectl wait -n brain --for=delete pod -l app.kubernetes.io/component=request-runner --timeout=2m
```

Then take every request out of the queue, those that wait for the worker too, with your own client as the owner of the tables. They are shown as
`lost`, and nobody carries them out:

```sql
UPDATE operator_requests SET state = 'running', started_at = now(), lease_until = now() WHERE state = 'queued';
```

Only then:

```bash
kubectl scale -n brain deployment/request-runner --replicas=1
```

An `apply` of the phase `schedules` starts it as well, so do not run one before the queue is empty.

The commands above are run in the operator pod: `python -m brain.operations.operator_identity disable NAME`, and `show` and `enable` like it.

## The ingress in front of the MCP server and the API

The base publishes nothing: the Ingress or Route is yours. In front of the MCP server it must:

- pass the `Authorization` header (and `X-Brain-Sources`), and set `X-Forwarded-For` itself;
- never log a request body, and not the `Authorization` header;
- limit the connections of one client and of all together, and the time that the headers and the body may take. A request
  with a well-formed but invalid token can hold up to 16 KiB for each connection until its body is there, and the server
  itself sets no time limit for it.

An example for nginx, run inside the cluster, in the namespace that you labelled for the ingress. The figures and the outer
name are examples, and it was not run against this server:

```nginx
limit_conn_zone $binary_remote_addr zone=per_client:10m;
limit_conn_zone $server_name        zone=all_clients:1m;
limit_req_zone  $binary_remote_addr zone=per_client_rate:10m rate=10r/s;
log_format brief '$remote_addr [$time_local] "$request_method $uri" $status $request_time';  # no query, header or body
upstream brain_mcp { server mcp.brain.svc:8000; }    # the Service `mcp` in your namespace, here `brain`

server {
    listen 443 ssl;
    server_name brain-mcp.example.org;
    ssl_certificate     /etc/nginx/tls/fullchain.pem;    # yours
    ssl_certificate_key /etc/nginx/tls/key.pem;
    access_log /var/log/nginx/mcp.log brief;

    limit_conn per_client 20;
    limit_conn all_clients 200;
    limit_req zone=per_client_rate burst=20 nodelay;    # requests a second, of one client
    limit_req_status 429;
    client_header_timeout 10s;    # for all of the headers
    client_body_timeout 10s;      # between two reads of the body, not for all of it
    client_max_body_size 16k;     # the most that the server takes

    location = /mcp {             # /healthz and /readyz are not published
        proxy_request_buffering on;   # the pod gets a request only when nginx has all of its body
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_pass http://brain_mcp;
    }
}
```

`limit_conn` bounds only how many connections a client has at a time, and `limit_req` how many requests a second it sends. All who come
from one address (a gateway, a proxy in front of yours) share that rate: raise it for them. A rate for each client does not stop many
addresses, and nginx protects only what passes through it.

nginx does not bound the time of a whole body; `limit_conn` bounds how many such requests it holds, and with
`proxy_request_buffering on` none of them reaches the pod. An ingress without that buffering needs a time limit for the whole
request. `/readyz` of the API and of the MCP server needs no token and opens a database connection for each call ("Database
connections"): do not publish it.

## A proxy in front of the console and the operator MCP server

The base publishes neither. Who reaches them is your decision (ADR 0004): **an internal network only, never the internet.** Both are on the
Service `console`, the page at port 8081 and the operator MCP server at port 8082, which only the namespace of the ingress reaches. A proxy in
front of them must:

- **never log, trace or store** any of these, also not in an error log, a tracing agent, a web filter or a temporary file:
  - a body of a request or an answer under `/mcp` or `/api`. It holds settings, names and reasons, and under `/api/.../credentials` a password;
  - the `Authorization` header;
  - the query of an address under `/api`, which can hold names of collections;
- speak TLS to its clients. Between the proxy and the pod both tokens pass in plain text, so the way there has to be trusted;
- **check the name.** The server does not look at the `Host` header, so a request for a name that you did not give out has to end here;
- take a body of up to 320 KiB and have all of it before the pod gets the request; wait for an answer longer than the longest tool call, which
  can take 120 seconds;
- **hold fewer than 16 requests for `/mcp` at once, and only a few for each client.** That is what keeps one client from taking every place
  ("The operator MCP server"). A time limit for sending does less: it counts between two writes, so a client that reads very slowly passes it.
  Such a limit counts before the token is checked: whoever reaches the proxy can take all of these places with slow requests, without a
  token and from a few addresses, and so block `/mcp`, not the page;
- lead a client of `/mcp` to port 8082 alone. What reaches port 8081 can stop the page ("The operator MCP server");
- add no `Origin` header and answer no preflight request (`OPTIONS`) of a browser itself. No page of another address is a client.

**Who does not want the operator MCP server leaves `BRAIN_OPERATOR_MCP_HTTP_PORT` out.** The base sets it, so your overlay takes it out of
the ConfigMap; then restart the console. Nobody listens at port 8082 any more: that port of the Service and of the NetworkPolicy leads nowhere, and may stay. The
console's log has a warning at each start, since `operator-mcp` is still listed.

```yaml
# in your overlay, under patches: no operator MCP server
  - target: {kind: ConfigMap, name: brain-console}
    patch: |-
      - {op: remove, path: /data/BRAIN_OPERATOR_MCP_HTTP_PORT}
```

Who wants it gives it a name of its own, as below. Then its rules and its limits are not those of the page, and the page's name does not lead
to it.

An example for nginx, run inside the cluster, in the namespace that you labelled for the ingress. The figures and the outer names are
examples. **It was run with nginx 1.28.3 against the console's process on one machine,** with a certificate of its own: the page loaded
three times in a row, signed in and worked through, and a client over the page's rate got `429` and was answered again afterwards. The
limits of the operator MCP name were only loaded, not driven. It was not run in a cluster or with an ingress controller, and the read time
was not tried to its end:

```nginx
# the whole /etc/nginx/nginx.conf: a second access_log elsewhere in `http` would log beside this one
error_log /var/log/nginx/error.log crit;    # a line of the level `error` holds the whole request line, the query too
events {}
http {
    log_format quiet '$remote_addr [$time_local] "$request_method $uri" $status $request_time';  # no query, header or body
    access_log /var/log/nginx/console.log quiet;
    limit_conn_zone "$server_name $binary_remote_addr" zone=one_client:10m;
    limit_conn_zone $server_name                       zone=all_clients:1m;
    limit_req_zone  $binary_remote_addr                zone=page_rate:10m rate=20r/s;
    limit_req_zone  $binary_remote_addr                zone=operator_mcp_rate:10m rate=10r/s;
    limit_req_status 429;
    upstream brain_console      { server console.brain.svc:8081; }    # the Service `console` in your namespace, here `brain`
    upstream brain_operator_mcp { server console.brain.svc:8082; }    # the same Service: a port of its own

    ssl_certificate     /etc/nginx/tls/fullchain.pem;    # yours, for both names
    ssl_certificate_key /etc/nginx/tls/key.pem;
    client_header_timeout 10s;
    client_body_timeout 10s;
    send_timeout 30s;                  # between two writes to the client, not for the whole answer
    client_max_body_size 320k;
    client_body_buffer_size 320k;      # with the next two lines no body of a request or an answer goes to a disk
    proxy_request_buffering on;        # the pod gets a request only when nginx has all of its body
    proxy_max_temp_file_size 0;
    proxy_connect_timeout 5s;          # a pod that is away is a 502 or 504, soon
    proxy_read_timeout 150s;
    proxy_http_version 1.1;
    proxy_set_header Connection "";

    server {                           # a name that is not one of the two gets no answer
        listen 443 ssl default_server;
        server_name _;
        ssl_reject_handshake on;
        return 444;
    }

    server {                           # the page and its API
        listen 443 ssl;
        server_name brain-console.example.org;
        limit_conn one_client 20;
        limit_req zone=page_rate burst=200 nodelay;    # the page loads some fifty files at once
        location = /       { proxy_pass http://brain_console; }
        location /static/  { proxy_pass http://brain_console; }
        location /api/     { proxy_pass http://brain_console; }
        location /         { return 404; }    # /metrics and /healthz among them
    }

    server {                           # the operator MCP server: leave this one out if you do not want it
        listen 443 ssl;
        server_name brain-operator-mcp.example.org;
        limit_conn one_client 5;
        limit_conn all_clients 12;     # fewer than the server's 16
        limit_req zone=operator_mcp_rate burst=20 nodelay;
        location = /mcp { proxy_pass http://brain_operator_mcp/mcp; }    # this path, not the client's spelling of it
        location /      { return 404; }
    }
}
```

`limit_conn` bounds only how many connections a client has at a time, and `limit_req` how many requests a second it sends, which answers
`429` over the rate. All who come from one address (a gateway, a proxy in front of yours) share a rate: raise it for them. A rate for
each client does not stop many addresses, and nginx protects only what passes through it: for callers inside the cluster the server's
own queue and the network policy are the protection (`docs/developer-commands.md`, "What a listener reads before the token").

A line of the level `crit` can hold a request line as well, when nginx itself is broken (a full disk for its log, say); who wants none at all writes
`error_log /dev/null;`.

## Database connections

Each process has a pool of its own, of at most `BRAIN_DATABASE_POOL_MAX` connections (10; the pool opens 1 and grows under
load). The most that all processes together can open with the settings of the base, while an upgrade rolls (a pod that is ending
is not counted by its Deployment, and keeps its pool until it has ended):

| Process | Pods at once | Connections of each | Most |
|---|---|---|---|
| `api` | 4 (two new, and two old ones of which one or both are ending) | 10, and 1 for each `/readyz` that runs | 44 |
| `mcp` | 4, as `api` | 10, and 1 for each `/readyz` that runs | 44 |
| `worker` | 1 (`Recreate`) | 10, and 4 beside its pool while it carries out a request of an operator (3 for a check or rebuild of the index, 1 that says it is still at work) | 14 |
| `console` | 1 (`Recreate`) | 10 | 10 |
| `metrics` | 2 (one replica and one more) | 10 | 20 |
| `purge` | 1 | 2 | 2 |
| `content-check` | 1 | 1 | 1 |
| `request-runner` | 1 (`Recreate`), where it is on | 3 (the lock and the step of a purge, and 1 that says it is still at work) | 3 |
| **Together** | | | **138** |

`max_connections` of PostgreSQL is 100 by default, and 3 of those are kept for superusers: **set it to 150 or more**. Or lower
`BRAIN_DATABASE_POOL_MAX` for both servers, in the ConfigMap `brain-api`: without the request runner `"5"` brings the figure to 95, which leaves room for
the operator pod's ordinary commands but not for `rebuild_index`, and lets 2 searches run at once in each pod; `"4"` brings it
to 87. With the request runner it is 98 and 90, and 98 is over the default.
Of 150 connections, 138 of these and 3 for superusers leave 9: enough for the operator pod's ordinary commands, not for a
`rebuild_index` by hand while an update rolls. The figure does not hold the migration (1, while the worker is stopped), the operator pod (1 or 2 for most commands, up to
10 for `rebuild_index`), your own clients, or more `/readyz` calls at once than the kubelet's one, which the ingress has to
keep away. It is counted from the code, not measured.

Without an update the base opens at most 81 (two pods of each server, one of `metrics`, no request runner; 84 with it), which fits in the default. Over the
limit PostgreSQL refuses the new connection: that run, job step or readiness check gets an error until connections are free,
and no stored content should be lost (expected from the code, not tried).

## Volumes

| Claim | Access | Size | Mounted by | What makes it grow, and how to see it |
|---|---|---|---|---|
| `git-mirrors` | `ReadWriteMany` | 20Gi | worker, purge, request-runner | the history of every synced repository; `du -sh /data/git-mirrors` in the worker. `BRAIN_GIT_MAX_MIRROR_BYTES` bounds one |
| `console-mirrors` | `ReadWriteOnce` | 5Gi | console | repositories that were dry-run in the console; `du -sh /data/git-mirrors` in the console |
| `source-credentials` | `ReadWriteMany` | 100Mi | console (writes), worker, operator (read) | a few hundred bytes for each entered credential |
| `zoekt-spool` | `ReadWriteMany` | 10Gi | worker, indexer, purge, request-runner | archives that wait for the indexer; more than a few entries for long means the indexer is behind (`ls /data/spool/requests`) |
| `zoekt-index` | `ReadWriteOnce` | 20Gi | indexer (writes), Zoekt (reads) | the code of every indexed repository; `du -sh /data/index` in the pod `zoekt` |

- **Without `ReadWriteMany`:** patch those claims to `ReadWriteOnce` and keep every pod that mounts them on one node
  (`nodeName`, or pod affinity). The operator pod mounts `source-credentials` too.
- The console has a mirror volume of its own, on purpose: Git reads a mirror's own configuration, so a shared volume would let
  whoever controls the console run a command in the worker.
- The spool and the entered credentials are subdirectories (`requests`, `entered`) that an init container makes with mode 2770
  (`base/shared-directory.sh`): the root of a volume belongs to root and keeps rights for others.

## Differences from the Compose stack

- **Not here:** PostgreSQL, the object store, OpenSearch and the sources are yours. `operator-identity` is a step of a
  person, and so is `operator-mcp-identity`, which is one in Compose too. And the three `*-init` services are replaced by init containers and `fsGroup`.
- **Probes:** the API and the MCP server have HTTP probes (`/healthz` for liveness, `/readyz` for readiness), the service for
  Office files has HTTP probes of `/healthz` (in Compose it asks from inside), and every liveness probe waits for a startup
  probe.
- **Indexer:** its command names the subdirectory `requests` of the spool.
- **CPU:** the Python processes have a request and no limit (Compose limits them to 1); set one in your overlay if you want
  it. Tika (2), Zoekt and its indexer (1 each) have Compose's limits, because Java and Go size themselves by the CPUs they see.
- **Init process:** in place of Compose's `init: true` the console pod has `shareProcessNamespace`, so that the pause
  container reaps children.
- **MCP server:** in Compose it is in a profile of its own, `mcp`, and is not started with the stack; here it is deployed.
- **Replicas:** the API and the MCP server have two. **Volumes:** the console has Git mirrors of its own ("Volumes").

## Processes

- **Service for Office files:** one replica, 768 MiB and 1 CPU, `/tmp` in memory up to 64 MiB, no secret and no setting. It
  reads one file at a time; a second waits 10 s and then gets `503`, and the worker's job is tried again later. The worker's
  client does not queue, so run **one extract job beside one service**: with `BRAIN_WORKER_CONCURRENCY=1`, as given, that
  holds. It ends itself when it cannot clean up after a file, and the cluster starts it again.
- **Tika:** one replica, 1536 MiB (request 1024 MiB) and 2 CPUs, `/tmp` in memory up to 128 MiB, one file at a time. Measured
  peak with OCR: 933 MiB for 50 densely written scanned pages, 1054 MiB for one PDF page close to 40 million pixels
  (`docs/developer-commands.md`, "OCR").
- **Worker:** one replica. 1536 MiB at least with `BRAIN_WORKER_CONCURRENCY=1`, and 1400 MiB more for each further handler;
  `BRAIN_DATABASE_POOL_MAX` at least `2 * (concurrency + 1)`. It has 10 minutes to stop; a job still running is killed and
  runs again when its lease has expired.
- **Start:** every container with a liveness probe has five minutes to start (a startup probe). Tika took two on a loaded
  machine; after that the probes are those of the Compose stack.
- **API:** two replicas; the rate limits count for each replica.
- **MCP server:** the pod of the API with another command: the same image, settings, Secrets, database role, probes and limits,
  no volume but `/tmp` and its secrets. Tools at `/mcp`, port 8000 of the Service `mcp`; no session and no session affinity; two
  replicas, and the rate limits count for each, and apart from the API's. What the ingress in front of it must do is above.
- **Purge:** daily. Until `BRAIN_PURGE_RETENTION_SECONDS` is set in the ConfigMap `brain-purge` it refuses with
  `refused: no retention policy` and removes nothing, so its job shows as failed.
- **Request runner:** off (0 replicas) until you switch it on, and never more than one ("The request runner"). It has the settings, the
  Secrets, the volumes and the limits of the purge, and no listener. It has 30 seconds to stop.
- **Bucket check:** weekly. A refusal leaves a failed job (`docs/developer-commands.md`, "Checking the bucket").

## The extraction services

In the Compose stack `tika` and `office-extractor` are in the network `extraction` alone, which is `internal` and has
`com.docker.network.bridge.gateway_mode_ipv4: isolated`, so that the host has no address in it: without that option a
container of an internal network reaches every server that the host listens with on `0.0.0.0`. The worker is in that network
and in the default one. No port of either service is published.

- **Docker Engine 28.0 or later.** 27 refuses to create the network; 26 and older create it and ignore the option, which
  leaves the way to the host open. Check `docker version` before you bring the stack up, and once it is up run
  `scripts/dev/smoke-extraction-network.sh` (it adds a synthetic source, which it disables again). A network that exists keeps
  what it was made with: after an upgrade of the engine make it again (`docker compose down`, without `-v`, then `up`).
- **One extract job beside one service for Office files.** The service reads one file at a time, a second one waits 10 s and is
  then answered `503`, and the worker's client does not queue. `BRAIN_WORKER_CONCURRENCY=1`, the default, with one worker holds
  that; with more, a file that waits too long is tried again later.
- **IPv6 is off** in that network. Whoever turns it on sets `gateway_mode_ipv6: isolated` too.
- **Memory:** the limits of the long-running services of `compose.yaml` add up to 9856 MiB; the service for Office files is
  768 MiB of it.
- **To reach Tika for a test,** run `scripts/dev/test-services.sh`, which starts one of its own with a port on
  `127.0.0.1`, or ask from inside the stack: `docker compose exec worker python` and `http://tika:9998`.
- **Without these manifests or this stack,** set `BRAIN_OFFICE_EXTRACTOR_ENDPOINT` to the service's address. While it is
  unset the worker reads no Office file itself: `docx`, `pptx` and `xlsx` go to Tika where it takes them, or are not read.

### What remains

Code that survives in one of the two services can read later files: each serves every file of its kind. In the Compose stack
the two can also reach each other, as they share the network; in the manifests no rule lets them.
