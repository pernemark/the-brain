#!/usr/bin/env bash
# Check the Compose configuration of the stack from `docker compose config --format json` on stdin
# (needs jq). It reads only Compose's rendered output (every file merged, every path resolved), never
# compose.yaml itself, and needs no Docker to run:
#   scripts/dev/compose-config.sh --format json | scripts/dev/check-compose-services.sh
# (that script renders every profile, so a service under any profile is checked).
# Fails (exit 1, one line per violation on stderr, naming the service and the rule, never a value) when:
#   every service
#     - it is not in the mount table below (`mounts`), or has a key outside its own key set (`keys`);
#     - its image has no pinned tag or digest (a service with `build` is built locally and is exempt);
#     - it has `build` other than exactly {context: <repository root>, dockerfile: Dockerfile}, with
#       target `tika` for `tika` and no target for any other; `tika` without `build` (M07-6: the
#       upstream image has no OCR);
#     - it publishes a port whose host IP is not 127.0.0.1;
#     - it sets `privileged`, `container_name`, `volumes_from` or `devices`, or a `host`, `service:` or
#       `container:` value of pid, ipc, network_mode, userns_mode, uts or cgroup;
#     - it has an environment variable whose name matches the check-containers.sh secret pattern
#       (PASSWORD, PASSWD, PASSPHRASE, PASS as a word end or part, SECRET, TOKEN, ACCESS_KEY, API_KEY,
#       PRIVATE_KEY), unless it is a *_FILE variable pointing under /run/secrets with no line break in
#       its value, or, in `worker` and `console` only, exactly
#       BRAIN_SOURCE_SECRETS_DIR=/data/source-credentials, which names a directory (M13-8, M13-13);
#     - its image tag is a `-full` variant (Tika's OCR and GIS extras are not wanted, M04-9);
#     - it adds a capability outside its entry in `cap_allowed` below (samba: CHOWN, FOWNER, SETUID,
#       SETGID, DAC_OVERRIDE; git-mirrors-init and source-credentials-init: CHOWN, FOWNER; everything else: none), or has a
#       security_opt other than no-new-privileges:true;
#     - its `networks` is anything but absent or {"default": null} (M08-12);
#     - it has `init` or `stop_grace_period`, or is `console` and has not exactly true and 15s (M13-8), or is
#       `request-runner` and has not exactly no `init` and 30s (M13-22);
#     - it is `operator-mcp-identity` and is not in the profile `operator-mcp` alone, or another service waits
#       for it: `up` would then switch the operator MCP server's identity on, which only a person does (M13-23);
#     - it has `group_add` other than exactly ["0"] on zoekt-indexer (no other service may have it);
#     - its volumes are not exactly its row of `mounts`: each entry is compared as the whole rendered
#       object; a named volume by its top-level key, a bind as the repository root plus a fixed
#       relative path, read-only; or it has a tmpfs target that is not in its row;
#     - its secrets are not exactly its row of `secrets`: each entry is compared as the whole rendered
#       object, so a mode, uid or gid fails too (M08-17);
#   the hardened services named in `hardened` (their lists are below, each name documented in compose.yaml):
#     - no `cap_drop: [ALL]`, no `no-new-privileges`, or (the `read_only` list) a writable root file
#       system;
#   every long-running service (not `restart: "no"`, not profile-only):
#     - it has no healthcheck, or a disabled one;
#     - it has no memory limit or no CPU limit (`mem_limit`/`cpus` or deploy.resources.limits);
#   `worker` and `console` together (M13-8)
#     - a setting that a connection test in the console shares with the worker (`shared_setting` below)
#       is set in one of them only, or differently: the test would then not tell what a sync does;
#   `request-runner` (M13-22), which deletes stored content for good
#     - its environment names a variable that is not in its row of `variables`, or lacks one that is;
#     - BRAIN_PURGE_RETENTION_SECONDS is set in it or in `console` only, or differently: a person would
#       confirm a purge by another window than the one it uses;
#   the configuration
#     - a top-level key other than name, networks, secrets, services and volumes;
#     - a top-level `networks` other than exactly the default network and `extraction`, the closed
#       network of M07-17: `internal`, `enable_ipv6: false` and the one driver option
#       com.docker.network.bridge.gateway_mode_ipv4: isolated (no external, driver or other name);
#     - a service in another set of networks than its row of `service_networks`: `tika` and
#       `office-extractor` in `extraction` alone, `worker` in both, every other in the default one;
#     - `office-extractor` without `restart: unless-stopped` (it ends itself when it cannot clean up),
#       or with any variable;
#     - a service named in the mount table but not in the key table or the secrets table, or the
#       reverse (the tables themselves; M08-12, M08-17);
#     - a top-level volume not in `mounts`, or one that is anything but {name: <project>_<key>}
#       (external, driver, driver_opts, another name), or two keys with one name;
#     - a top-level secret whose file is not directly under <repository root>/secrets/, that is not in
#       `secret_files`, or that is anything but {name: <project>_<key>, file: <its file there>}: a second
#       name for the server key, or a CA key, fails.
# The repository root is this script's ../.. (physical path, `pwd -P`). A pinned tag starts with a
# version (digits and dots, an optional leading "v") with at least three numeric parts, or fewer for
# the images in `short_version` below, or is a @sha256 digest. So `latest`, `main`, `3` and `3.2` are
# floating. No services on stdin fails too (fail closed).
# The tables are allowlists, from the configuration Compose v5.7.1 renders: a new service, mount or
# service key fails until a reviewed change adds it here (M04-10 and M07-4 extend them too).
set -euo pipefail

if [ "$#" -ne 0 ]; then
  echo "usage: check-compose-services.sh < docker-compose-config.json" >&2
  exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"

# Images whose releases really are major.minor (or major.minor with a suffix): the number of numeric
# parts that makes their tag exact. Everything else needs three. A name goes here only with its reason.
#   postgres             library image, tags are <major>.<minor>[-variant]
#   chrislusf/seaweedfs  releases are <major>.<minor>
#   quay.io/samba.org/samba-server  releases are v<major>.<minor>
short_version='{"postgres":2,"chrislusf/seaweedfs":2,"quay.io/samba.org/samba-server":2}'

# The hardened services, by name. cap_drop ALL and no-new-privileges: every service that has them in
# compose.yaml. The image of postgres and s3 needs root or its own capabilities; opensearch-plain keeps
# the settings the backend tests always used.
hardened='["opensearch","brain","mcp","s3-init","migrate","worker","request-runner","console","operator-identity","operator-mcp-identity","source-credentials-init","git-mirrors-init","spool-init","samba","office-extractor","tika","zoekt","zoekt-index","zoekt-indexer","opensearch-secure"]'
# Of those, the ones whose root file system is read-only (samba's, opensearch's and
# opensearch-secure's must stay writable: they write their configuration at start-up).
read_only='["brain","mcp","s3-init","migrate","worker","request-runner","console","operator-identity","operator-mcp-identity","source-credentials-init","git-mirrors-init","spool-init","office-extractor","tika","zoekt","zoekt-index","zoekt-indexer"]'
# Capabilities a service may add; a service not listed adds none. Each is commented in compose.yaml.
cap_allowed='{"samba":["CHOWN","FOWNER","SETUID","SETGID","DAC_OVERRIDE"],"git-mirrors-init":["CHOWN","FOWNER"],"source-credentials-init":["CHOWN","FOWNER"]}'

# The mount allowlist (M08-10 decision 6): per service, its exact volumes and its permitted tmpfs
# targets. A volume entry is [type, source, target, read-only]: a named volume by its top-level key,
# a bind by its path relative to the repository root (binds must be read-only). Nothing else mounts
# the spool (zoekt-spool) or writes the index (zoekt-index); only `worker`, `request-runner`,
# `console` and `git-mirrors-init` mount the Git mirrors (git-mirrors). The entered source credentials
# (source-credentials) are read-only in `worker`; only `console` and the init mount them otherwise.
mounts='{
  "brain":         {"volumes": [], "tmpfs": ["/tmp"]},
  "mcp":           {"volumes": [], "tmpfs": ["/tmp"]},
  "s3-init":       {"volumes": [], "tmpfs": ["/tmp"]},
  "migrate":       {"volumes": [], "tmpfs": ["/tmp"]},
  "worker":        {"volumes": [["volume", "zoekt-spool", "/data/spool", false],
                                ["volume", "git-mirrors", "/data/git-mirrors", false],
                                ["volume", "source-credentials", "/data/source-credentials", true]], "tmpfs": ["/tmp"]},
  "request-runner": {"volumes": [["volume", "zoekt-spool", "/data/spool", false],
                                 ["volume", "git-mirrors", "/data/git-mirrors", false]], "tmpfs": ["/tmp"]},
  "console":       {"volumes": [["volume", "git-mirrors", "/data/git-mirrors", false],
                                ["volume", "source-credentials", "/data/source-credentials", false]], "tmpfs": ["/tmp"]},
  "operator-identity": {"volumes": [], "tmpfs": ["/tmp"]},
  "operator-mcp-identity": {"volumes": [], "tmpfs": ["/tmp"]},
  "source-credentials-init": {"volumes": [["volume", "source-credentials", "/data/source-credentials", false]], "tmpfs": []},
  "git-mirrors-init": {"volumes": [["volume", "git-mirrors", "/data/git-mirrors", false]], "tmpfs": []},
  "spool-init":    {"volumes": [["volume", "zoekt-spool", "/data/spool", false],
                                ["bind", "scripts/zoekt-indexer", "/etc/zoekt-indexer", true]], "tmpfs": []},
  "postgres":      {"volumes": [["volume", "postgres-data", "/var/lib/postgresql/data", false]], "tmpfs": []},
  "opensearch":    {"volumes": [["volume", "opensearch-data", "/usr/share/opensearch/data", false]], "tmpfs": []},
  "opensearch-plain":  {"volumes": [], "tmpfs": []},
  "opensearch-secure": {"volumes": [], "tmpfs": []},
  "s3":            {"volumes": [["volume", "s3-data", "/data", false]], "tmpfs": ["/tmp"]},
  "samba":         {"volumes": [["bind", "scripts/dev/samba", "/etc/samba-dev", true],
                                ["volume", "samba-share", "/share", false]], "tmpfs": []},
  "office-extractor": {"volumes": [], "tmpfs": ["/tmp:size=64m"]},
  "tika":          {"volumes": [["bind", "scripts/dev/tika", "/etc/tika", true]], "tmpfs": ["/tmp:size=128m"]},
  "zoekt":         {"volumes": [["volume", "zoekt-index", "/data/index", true]], "tmpfs": ["/tmp"]},
  "zoekt-index":   {"volumes": [["volume", "zoekt-index", "/data/index", false]], "tmpfs": ["/tmp"]},
  "zoekt-indexer": {"volumes": [["bind", "scripts/zoekt-indexer", "/etc/zoekt-indexer", true],
                                ["volume", "zoekt-spool", "/data/spool", false],
                                ["volume", "zoekt-index", "/data/index", false]], "tmpfs": ["/tmp"]}
}'

# The secrets allowlist (M08-17 decision 5): per service, its exact secrets as [source, target], the
# target as Compose renders it. Only `opensearch` gets the server certificate and key; `worker`,
# `request-runner` (M13-22) and `brain` (and `mcp`, which is `brain` with another command, M12-37) get the CA certificate and the password; the CA's key is no secret of the stack at all. Only
# `console` gets the operator token (M13-8) and the token of the operator MCP server (M13-23), and nothing for the content store or the search index.
# Only `brain` and `mcp` get the digests of the callers' tokens (M10-19).
secrets='{
  "brain":         [["postgres_password", "database_password"],
                    ["s3_access_key", "content_store_access_key"], ["s3_secret_key", "content_store_secret_key"],
                    ["opensearch_password", "search_password"], ["opensearch_ca", "search_ca.pem"],
                    ["caller_tokens", "caller_tokens"]],
  "mcp":           [["postgres_password", "database_password"],
                    ["s3_access_key", "content_store_access_key"], ["s3_secret_key", "content_store_secret_key"],
                    ["opensearch_password", "search_password"], ["opensearch_ca", "search_ca.pem"],
                    ["caller_tokens", "caller_tokens"]],
  "s3-init":       [["s3_access_key", "content_store_access_key"], ["s3_secret_key", "content_store_secret_key"]],
  "migrate":       [["postgres_password", "database_password"]],
  "worker":        [["postgres_password", "database_password"],
                    ["s3_access_key", "content_store_access_key"], ["s3_secret_key", "content_store_secret_key"],
                    ["opensearch_password", "search_password"], ["opensearch_ca", "search_ca.pem"]],
  "request-runner": [["postgres_password", "database_password"],
                     ["s3_access_key", "content_store_access_key"], ["s3_secret_key", "content_store_secret_key"],
                     ["opensearch_password", "search_password"], ["opensearch_ca", "search_ca.pem"]],
  "console":       [["postgres_password", "database_password"], ["operator_token", "/run/secrets/operator_token"],
                    ["operator_mcp_token", "/run/secrets/operator_mcp_token"]],
  "operator-identity": [["postgres_password", "database_password"]],
  "operator-mcp-identity": [["postgres_password", "database_password"]],
  "source-credentials-init": [],
  "git-mirrors-init": [],
  "spool-init":    [],
  "postgres":      [["postgres_password", "/run/secrets/postgres_password"]],
  "opensearch":    [["opensearch_password", "/run/secrets/opensearch_password"],
                    ["opensearch_ca", "/usr/share/opensearch/config/tls/ca.pem"],
                    ["opensearch_server", "/usr/share/opensearch/config/tls/server.pem"],
                    ["opensearch_server_key", "/usr/share/opensearch/config/tls/server-key.pem"]],
  "opensearch-plain":  [],
  "opensearch-secure": [],
  "s3":            [["s3_config", "/run/secrets/s3_config"]],
  "samba":         [["smb_password", "/run/secrets/smb_password"]],
  "office-extractor": [],
  "tika":          [],
  "zoekt":         [],
  "zoekt-index":   [],
  "zoekt-indexer": []
}'
# Every top-level secret, by key, and its file in secrets/.
secret_files='{
  "postgres_password": "postgres_password",
  "s3_access_key": "s3_access_key",
  "s3_secret_key": "s3_secret_key",
  "s3_config": "s3_config.json",
  "smb_password": "smb_password",
  "opensearch_password": "opensearch_password",
  "opensearch_ca": "opensearch_ca.pem",
  "opensearch_server": "opensearch_server.pem",
  "opensearch_server_key": "opensearch_server_key.pem",
  "operator_token": "operator_token",
  "operator_mcp_token": "operator_mcp_token",
  "caller_tokens": "caller_tokens"
}'

# The service keys each service may have (M08-10 decision 6). A key outside its set fails whatever
# its value: use_api_socket, develop, extra_hosts, sysctls, ulimits, labels, configs, pid, ipc,
# network_mode, userns_mode, uts, cgroup, privileged, devices, volumes_from and any later key.
keys='{
  "brain":   ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","healthcheck","image",
              "mem_limit","networks","ports","read_only","secrets","security_opt","tmpfs","user"],
  "mcp":     ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","healthcheck","image",
              "mem_limit","networks","ports","profiles","read_only","secrets","security_opt","tmpfs","user"],
  "s3-init": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","image","mem_limit",
              "networks","read_only","restart","secrets","security_opt","tmpfs","user"],
  "migrate": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","image","mem_limit",
              "networks","read_only","restart","secrets","security_opt","tmpfs","user"],
  "worker":  ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","healthcheck","image",
              "mem_limit","networks","read_only","secrets","security_opt","tmpfs","user","volumes"],
  "request-runner": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","healthcheck",
                     "image","mem_limit","networks","read_only","secrets","security_opt","stop_grace_period","tmpfs",
                     "user","volumes"],
  "console": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","healthcheck","image",
              "init","mem_limit","networks","ports","read_only","secrets","security_opt","stop_grace_period","tmpfs",
              "user","volumes"],
  "operator-identity": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","image",
                        "mem_limit","networks","read_only","restart","secrets","security_opt","tmpfs","user"],
  "operator-mcp-identity": ["build","cap_drop","command","cpus","depends_on","entrypoint","environment","image",
                            "mem_limit","networks","profiles","read_only","restart","secrets","security_opt","tmpfs",
                            "user"],
  "source-credentials-init": ["build","cap_add","cap_drop","command","cpus","entrypoint","image","mem_limit",
                              "networks","read_only","restart","security_opt","user","volumes"],
  "git-mirrors-init": ["build","cap_add","cap_drop","command","cpus","entrypoint","image","mem_limit","networks",
                       "read_only","restart","security_opt","user","volumes"],
  "spool-init": ["cap_drop","command","cpus","entrypoint","image","mem_limit","networks","read_only","restart",
                 "security_opt","user","volumes"],
  "postgres":   ["command","cpus","entrypoint","environment","healthcheck","image","mem_limit","networks","ports",
                 "secrets","volumes"],
  "opensearch": ["cap_drop","command","cpus","entrypoint","environment","healthcheck","image","mem_limit",
                 "networks","secrets","security_opt","volumes"],
  "opensearch-plain": ["command","cpus","entrypoint","environment","healthcheck","image","mem_limit","networks",
                       "ports","profiles"],
  "opensearch-secure": ["cap_drop","command","cpus","entrypoint","environment","healthcheck","image","mem_limit",
                        "networks","profiles","security_opt"],
  "s3":    ["command","cpus","entrypoint","healthcheck","image","mem_limit","networks","ports","secrets","tmpfs",
            "volumes"],
  "samba": ["cap_add","cap_drop","command","cpus","entrypoint","healthcheck","image","mem_limit","networks","ports",
            "secrets","security_opt","volumes"],
  "office-extractor": ["build","cap_drop","command","cpus","entrypoint","healthcheck","image","mem_limit",
                       "networks","read_only","restart","security_opt","tmpfs","user"],
  "tika":  ["build","cap_drop","command","cpus","entrypoint","environment","healthcheck","image","mem_limit","networks",
            "read_only","security_opt","tmpfs","volumes"],
  "zoekt": ["cap_drop","command","cpus","entrypoint","healthcheck","image","mem_limit","networks","ports",
            "read_only","security_opt","tmpfs","volumes"],
  "zoekt-index":   ["cap_drop","command","cpus","entrypoint","environment","image","mem_limit","networks","profiles",
                    "read_only","restart","security_opt","tmpfs","volumes"],
  "zoekt-indexer": ["cap_drop","command","cpus","depends_on","entrypoint","group_add","healthcheck","image",
                    "mem_limit","networks","read_only","security_opt","tmpfs","volumes"]
}'
# The networks of the services that are not in the default network alone (M07-17).
service_networks='{"tika":["extraction"],"office-extractor":["extraction"],"worker":["default","extraction"]}'
# group_add: the one permitted value, by service (M08-10 decision 4: the indexer reads the group-0 spool).
group_add_allowed='{"zoekt-indexer":["0"]}'
# What only a person starts, by service: its profiles, exactly, and no service may wait for it (M13-23).
on_request='{"operator-mcp-identity":["operator-mcp"]}'
# How a service must end, by service (M13-8 decision 2): `init` so that a signal during the imports is not
# lost on PID 1, and more time than the 9 seconds after which the console ends itself. The request runner
# gives a deletion that it has cancelled 20 seconds (M13-22, amendment, point 4).
ends='{"console":{"init":true,"stop_grace_period":"15s"},"request-runner":{"stop_grace_period":"30s"}}'
# The environment of the service that deletes stored content (M13-22 decision 5): `must` are its variables,
# and `may` those that an operator can add. No other name, whatever its value. The service for Office
# files (M07-17) has none at all.
variables='{"request-runner":{
  "must":["BRAIN_CONTENT_STORE_ENDPOINT","BRAIN_DATABASE_HOST","BRAIN_GIT_MIRROR_DIR","BRAIN_SEARCH_CA_FILE",
          "BRAIN_SEARCH_URL","BRAIN_SEARCH_USERNAME","BRAIN_ZOEKT_SPOOL_DIR","BRAIN_ZOEKT_URL"],
  "may":["BRAIN_PURGE_RETENTION_SECONDS"]},
  "office-extractor":{"must":[],"may":[]}}'
# What `worker` and `console` must have equal (M13-8 decision 8). Settings names have no case. The last
# three are the SMB library's own: the file share connector refuses its calls on some of their values
# (src/brain/connectors/files/smb_env_policy.py), so a test would not tell what a sync does.
shared_setting='^(BRAIN_(SOURCE_SECRETS_DIR|LOCAL_ROOTS|EMBEDDINGS_CREDENTIAL_REF|MAX_ITEM_BYTES|GIT_.*|FETCH_.*)|LM_COMPAT_LEVEL|NTLM_ALLOW_WEAK_KEYS|PYSPNEGO_LOG_CFG)$'

violations="$(jq -rs --argjson short "$short_version" --argjson hard "$hardened" --argjson ro "$read_only" \
  --argjson capok "$cap_allowed" --argjson mounts "$mounts" --argjson keys "$keys" \
  --argjson secrets "$secrets" --argjson nets "$service_networks" --argjson files "$secret_files" \
  --argjson groupok "$group_add_allowed" --argjson ends "$ends" --argjson vars "$variables" --argjson asked "$on_request" --arg shared "$shared_setting" --arg root "$root" '
  def secretish: test("PASSWORD|PASSWD|PASSPHRASE|PASS($|_)|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY"; "i");
  def file_secret($k; $v): ($k | endswith("_FILE")) and ($v | test("^/run/secrets/[^/]")) and ($v | contains("..") or test("[\\n\\r]") | not);
  # The one name of the pattern that names a directory, only with that directory and in the two services
  # that mount it.
  def credential_dir($n; $k; $v): ($n | IN("worker", "console")) and $k == "BRAIN_SOURCE_SECRETS_DIR" and $v == "/data/source-credentials";
  def shared_settings: (.environment // {}) | with_entries(select(.key | test($shared; "i")));
  def num: if . == null then 0 elif type == "string" then (tonumber? // 0) else . end;
  # <name>[:<tag>] without a digest; the tag is after the last ":" of the last path component.
  def pinned:
    if test("@sha256:[0-9a-f]{64}$") then true
    elif contains("@") then false
    else
      (split("/") | last) as $last
      | if ($last | contains(":")) | not then false
        else
          ($last | split(":") | last) as $tag
          | (.[0:(length - ($tag | length) - 1)]) as $name
          | ($short[$name] // 3) as $need
          | ($tag | capture("^v?(?<v>[0-9]+(\\.[0-9]+)*)") // null) as $m
          | $m != null and (($m.v | split(".") | length) >= $need)
        end
    end;
  # A row of the mount table as the objects Compose renders.
  def rendered:
    if .[0] == "volume" then
      {"type": "volume", "source": .[1], "target": .[2], "volume": {}} + (if .[3] then {"read_only": true} else {} end)
    else
      {"type": "bind", "source": ($root + "/" + .[1]), "target": .[2], "read_only": true, "bind": {}}
    end;
  def only_networks($n): (. // {"default": null}) == (($nets[$n] // ["default"]) | map({(.): null}) | add);
  def shared_ns: type == "string" and (. == "host" or startswith("service:") or startswith("container:"));
  if length != 1 or (.[0] | type) != "object" or ((.[0].services // {}) | length) == 0 then "no services to check"
  else
    .[0] as $cfg
    | ($cfg.name // "") as $project
    | (
        [ $cfg | keys[] | select(IN("name", "networks", "secrets", "services", "volumes") | not)
          | "configuration: top-level key \(.) is not allowed" ]
      + [ if ($project | type) != "string" or $project == "" then "configuration: no project name" else empty end ]
      + [ if $cfg.networks == {"default": {"name": "\($project)_default", "ipam": {}},
              "extraction": {"name": "\($project)_extraction", "ipam": {}, "internal": true, "enable_ipv6": false,
                             "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}}}
          then empty else "configuration: top-level networks must be exactly the default network and the closed network extraction" end ]
      + [ (($mounts | keys) - ($keys | keys))[] | "\(.): in the mount table with no key set" ]
      + [ (($keys | keys) - ($mounts | keys))[] | "\(.): has a key set but is not in the mount table" ]
      + [ (($mounts | keys) - ($secrets | keys))[] | "\(.): in the mount table with no row of secrets" ]
      + [ (($secrets | keys) - ($mounts | keys))[] | "\(.): has a row of secrets but is not in the mount table" ]
      + [ ($cfg.volumes // {}) | to_entries[] | .key as $k
          | if ([$mounts[] | .volumes[] | select(.[0] == "volume") | .[1]] | index($k)) == null
            then "volume \($k): not in the mount table"
            elif .value != {"name": "\($project)_\($k)"}
            then "volume \($k): must be exactly {name: <project>_\($k)} (no external, driver, driver_opts or other name)"
            else empty end ]
      + [ ($cfg.volumes // {}) | [.[] | .name] | group_by(.)[] | select(length > 1)
          | "configuration: two volumes have one name" ]
      + [ ($cfg.secrets // {}) | to_entries[] | .key as $k | (.value.file // "") as $f
          | select(($f | startswith($root + "/secrets/") | not)
                   or ($f | ltrimstr($root + "/secrets/") | test("^[^/]+$") | not)
                   or ($f | ltrimstr($root + "/secrets/") | IN(".", "..")))
          | "secret \($k): file is not directly under <root>/secrets/" ]
      + [ ($cfg.secrets // {}) | to_entries[] | .key as $k
          | if $files[$k] == null then "secret \($k): not in the table of secret files"
            elif .value != {"name": "\($project)_\($k)", "file": ($root + "/secrets/" + $files[$k])}
            then "secret \($k): must be exactly {name: <project>_\($k), file: secrets/\($files[$k])}"
            else empty end ]
      + [ (($cfg.services.worker // {}) | shared_settings) as $w | (($cfg.services.console // {}) | shared_settings) as $c
          | ($w + $c) | keys[] | . as $k | select(($w | has($k) | not) or ($c | has($k) | not) or $w[$k] != $c[$k])
          | "worker and console: \($k) is not set equally in both" ]
      + [ [$cfg.services["request-runner"], $cfg.services.console]
          | map((. // {}) | (.environment // {}) | with_entries(select(.key | ascii_upcase == "BRAIN_PURGE_RETENTION_SECONDS")))
          | select(.[0] != .[1])
          | "request-runner and console: BRAIN_PURGE_RETENTION_SECONDS is not set equally in both" ]
      + [ $cfg.services | to_entries[] | .key as $n | .value as $s
          | ((($s.restart // "") == "no") or (($s.profiles // []) | length > 0)) as $tool
          | ($mounts[$n] // null) as $row
          | (
              [ if $row == null then "\($n): service is not in the mount table" else empty end ]
            + [ if $keys[$n] == null then empty
                else $s | keys[] | select(. as $k | $keys[$n] | index($k) | not)
                  | "\($n): key \(.) is not in its key set" end ]
            + [ if ($s.build == null) and (($s.image // "") | pinned | not) then "\($n): image is not pinned to a version tag or digest" else empty end ]
            + [ if $s.build != null and $s.build != ({"context": $root, "dockerfile": "Dockerfile"}
                    + (if $n == "tika" then {"target": "tika"} else {} end))
                then "\($n): build is not exactly the repository root and Dockerfile" else empty end ]
            + [ if $n == "tika" and $s.build == null then "\($n): is not built from the stage tika" else empty end ]
            + [ if $s.networks | only_networks($n) then empty else "\($n): networks are not those of its row" end ]
            + [ if $n == "office-extractor" and $s.restart != "unless-stopped"
                then "\($n): restart is not unless-stopped" else empty end ]
            + [ ($s.ports // [])[] | select((.host_ip // "") != "127.0.0.1")
                | "\($n): port \(.target) is not published on 127.0.0.1" ]
            + [ if ($s.image // "") | (split("/") | last) | test(":[^:@]*-full(@|$)") then "\($n): image is a -full variant" else empty end ]
            + [ ($s.cap_add // [])[] | ascii_upcase | ltrimstr("CAP_") as $c
                | select((($capok[$n] // []) | index($c)) == null)
                | "\($n): adds capability \($c) outside its allowed list" ]
            + [ ($s.security_opt // [])[] | select(. != "no-new-privileges:true")
                | "\($n): security_opt other than no-new-privileges:true" ]
            + [ if ($hard | index($n)) != null then
                  ( if (($s.cap_drop // []) | map(ascii_upcase) | index("ALL")) == null then "\($n): cap_drop does not include ALL" else empty end ),
                  ( if (($s.security_opt // []) | index("no-new-privileges:true")) == null
                    then "\($n): no-new-privileges is not set" else empty end )
                else empty end ]
            + [ if ($ro | index($n)) != null and ($s.read_only != true) then "\($n): root file system is not read-only" else empty end ]
            + [ if $s.privileged == true then "\($n): privileged is set" else empty end ]
            + [ if ($s.container_name // "") != "" then "\($n): container_name is set" else empty end ]
            + [ if $s.volumes_from != null then "\($n): volumes_from is set" else empty end ]
            + [ if $s.devices != null then "\($n): devices is set" else empty end ]
            + [ ("pid", "ipc", "network_mode", "userns_mode", "uts", "cgroup") as $ns
                | select($s[$ns] | shared_ns) | "\($n): \($ns) shares a namespace" ]
            + [ if $s.group_add != null and $s.group_add != ($groupok[$n] // null)
                then "\($n): group_add is not allowed" else empty end ]
            + [ ("init", "stop_grace_period") as $k | select($s[$k] != ($ends[$n][$k] // null))
                | "\($n): \($k) is not what it must be" ]
            + [ if $vars[$n] == null then empty
                else
                  (($s.environment // {}) | keys) as $have
                  | ( $have[] | select(. as $k | ($vars[$n].must + $vars[$n].may) | index($k) | not)
                      | "\($n): variable \(.) is not on its allowlist" ),
                    ( $vars[$n].must[] | select(. as $k | $have | index($k) | not)
                      | "\($n): variable \(.) is missing" )
                end ]
            + [ if $asked[$n] != null and $s.profiles != $asked[$n]
                then "\($n): profiles are not exactly \($asked[$n] | join(", "))" else empty end ]
            + [ ($s.depends_on // {}) | keys[] | select($asked[.] != null)
                | "\($n): waits for \(.), which only a person starts" ]
            + [ if $row == null then empty
                else
                  ($row.volumes | map(rendered)) as $want
                  | ($s.volumes // []) as $have
                  | ( [ $have[] | . as $v | select(any($want[]; . == $v) | not)
                        | "\($n): mount at \(.target // "?") is not on its allowlist" ]
                    + [ $want[] | . as $w | select(any($have[]; . == $w) | not)
                        | "\($n): mount at \(.target) is missing or differs from its allowlist" ]
                    + [ if ($have | length) != ($want | length) then "\($n): mounts are not exactly its allowlist" else empty end ]
                    + [ ($s.tmpfs // [])[] | select(. as $t | $row.tmpfs | index($t) | not)
                        | "\($n): tmpfs target is not on its allowlist" ] ) | .[]
                end ]
            + [ if $row == null then empty
                else
                  (($secrets[$n] // []) | map({"source": .[0], "target": .[1]})) as $want
                  | ($s.secrets // []) as $have
                  | ( [ $have[] | . as $v | select(any($want[]; . == $v) | not)
                        | "\($n): secret \(.source? // "?") is not on its allowlist" ]
                    + [ $want[] | . as $w | select(any($have[]; . == $w) | not)
                        | "\($n): secret \(.source) is missing or differs from its allowlist" ]
                    + [ if ($have | length) != ($want | length) then "\($n): secrets are not exactly its allowlist" else empty end ] )
                    | .[]
                end ]
            + [ ($s.environment // {}) | to_entries[]
                | select((.key | secretish) and (file_secret(.key; .value // "") | not)
                         and (credential_dir($n; .key; .value) | not))
                | "\($n): environment variable \(.key) looks like a secret" ]
            + [ if $tool then empty else
                  ( if ($s.healthcheck // null) == null or ($s.healthcheck.disable == true)
                       or ((($s.healthcheck.test // []) | .[0] // "NONE") == "NONE")
                    then "\($n): no healthcheck" else empty end ),
                  ( if (($s.mem_limit | num) > 0) or ((($s.deploy.resources.limits.memory // null) | num) > 0)
                    then empty else "\($n): no memory limit" end ),
                  ( if (($s.cpus | num) > 0) or ((($s.deploy.resources.limits.cpus // null) | num) > 0)
                    then empty else "\($n): no CPU limit" end )
                end ]
            ) | .[] ]
      ) | .[]
  end
')"

if [ -n "$violations" ]; then
  printf '%s\n' "$violations" >&2
  exit 1
fi
