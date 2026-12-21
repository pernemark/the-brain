#!/usr/bin/env bash
# Check the Compose configuration of the stack from `docker compose config --format json` on stdin
# (needs jq). No Docker is needed to run this script itself:
#   docker compose --profile tools config --format json | scripts/dev/check-compose-services.sh
# Fails (exit 1, one line per violation on stderr, naming the service and the rule, never a value) when:
#   every service
#     - its image has no pinned tag or digest (a service with `build` is built locally and is exempt);
#     - it publishes a port whose host IP is not 127.0.0.1;
#     - it sets `privileged`, `network_mode: host` or `container_name`;
#     - it has an environment variable whose name matches the check-containers.sh secret pattern
#       (PASSWORD, PASSWD, PASSPHRASE, PASS as a word end or part, SECRET, TOKEN, ACCESS_KEY, API_KEY,
#       PRIVATE_KEY), unless it is a *_FILE variable pointing under /run/secrets;
#     - its image tag is a `-full` variant (Tika's OCR and GIS extras are not wanted, M04-9);
#     - it adds a capability outside its entry in `cap_allowed` below (samba: CHOWN, FOWNER, SETUID,
#       SETGID, DAC_OVERRIDE; everything else: none);
#   the hardened services named in `hardened` (their lists are below, each name documented in compose.yaml):
#     - no `cap_drop: [ALL]`, no `no-new-privileges`, or (the `read_only` list) a writable root file
#       system;
#     - a mount in `ro_mounts` (configuration directories, the Zoekt index of the web server) that is
#       missing or not read-only;
#   every long-running service (not `restart: "no"`, not profile-only):
#     - it has no healthcheck, or a disabled one;
#     - it has no memory limit or no CPU limit (`mem_limit`/`cpus` or deploy.resources.limits).
# A pinned tag starts with a version (digits and dots, an optional leading "v") with at least three
# numeric parts, or fewer for the images in `short_version` below, or is a @sha256 digest. So
# `latest`, `main`, `3` and `3.2` are floating. No services on stdin fails too (fail closed).
set -euo pipefail

if [ "$#" -ne 0 ]; then
  echo "usage: check-compose-services.sh < docker-compose-config.json" >&2
  exit 2
fi

# Images whose releases really are major.minor (or major.minor with a suffix): the number of numeric
# parts that makes their tag exact. Everything else needs three. A name goes here only with its reason.
#   postgres             library image, tags are <major>.<minor>[-variant]
#   chrislusf/seaweedfs  releases are <major>.<minor>
#   quay.io/samba.org/samba-server  releases are v<major>.<minor>
short_version='{"postgres":2,"chrislusf/seaweedfs":2,"quay.io/samba.org/samba-server":2}'

# The hardened services, by name. cap_drop ALL and no-new-privileges: every service that has them in
# compose.yaml. The image of the others (postgres, opensearch, s3) needs root or its own capabilities.
hardened='["brain","s3-init","samba","tika","zoekt","zoekt-index"]'
# Of those, the ones whose root file system is read-only (samba's must stay writable, see compose.yaml).
read_only='["brain","s3-init","tika","zoekt","zoekt-index"]'
# Capabilities a service may add; a service not listed adds none. Each is commented in compose.yaml.
cap_allowed='{"samba":["CHOWN","FOWNER","SETUID","SETGID","DAC_OVERRIDE"]}'
# Mounts that must be read-only, by service and container path (the configuration directories the
# container only reads, and the index the Zoekt web server only reads).
ro_mounts='{"samba":["/etc/samba-dev"],"tika":["/etc/tika"],"zoekt":["/data/index"]}'

violations="$(jq -rs --argjson short "$short_version" --argjson hard "$hardened" --argjson ro "$read_only" \
  --argjson capok "$cap_allowed" --argjson romounts "$ro_mounts" '
  def secretish: test("PASSWORD|PASSWD|PASSPHRASE|PASS($|_)|SECRET|TOKEN|ACCESS_KEY|API_KEY|PRIVATE_KEY"; "i");
  def file_secret($k; $v): ($k | endswith("_FILE")) and ($v | test("^/run/secrets/[^/]")) and ($v | contains("..") | not);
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
  if length != 1 or ((.[0].services // {}) | length) == 0 then "no services to check"
  else
    .[0].services | to_entries[] | .key as $n | .value as $s
    | ((($s.restart // "") == "no") or (($s.profiles // []) | length > 0)) as $tool
    | (
        [ if ($s.build == null) and (($s.image // "") | pinned | not) then "\($n): image is not pinned to a version tag or digest" else empty end ]
      + [ ($s.ports // [])[] | select((.host_ip // "") != "127.0.0.1")
          | "\($n): port \(.target) is not published on 127.0.0.1" ]
      + [ if ($s.image // "") | (split("/") | last) | test(":[^:@]*-full(@|$)") then "\($n): image is a -full variant" else empty end ]
      + [ ($s.cap_add // [])[] | ascii_upcase | ltrimstr("CAP_") as $c
          | select((($capok[$n] // []) | index($c)) == null)
          | "\($n): adds capability \($c) outside its allowed list" ]
      + [ if ($hard | index($n)) != null then
            ( if (($s.cap_drop // []) | map(ascii_upcase) | index("ALL")) == null then "\($n): cap_drop does not include ALL" else empty end ),
            ( if (($s.security_opt // []) | map(select(test("^no-new-privileges([:=]true)?$"))) | length) == 0
              then "\($n): no-new-privileges is not set" else empty end )
          else empty end ]
      + [ if ($ro | index($n)) != null and ($s.read_only != true) then "\($n): root file system is not read-only" else empty end ]
      + [ ($romounts[$n] // [])[] as $t
          | select((($s.volumes // []) | map(select(.target == $t and .read_only == true)) | length) == 0)
          | "\($n): \($t) is not mounted read-only" ]
      + [ if $s.privileged == true then "\($n): privileged is set" else empty end ]
      + [ if ($s.network_mode // "") == "host" then "\($n): network_mode is host" else empty end ]
      + [ if ($s.container_name // "") != "" then "\($n): container_name is set" else empty end ]
      + [ ($s.environment // {}) | to_entries[]
          | select((.key | secretish) and (file_secret(.key; .value // "") | not))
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
      ) | .[]
  end
')"

if [ -n "$violations" ]; then
  printf '%s\n' "$violations" >&2
  exit 1
fi
