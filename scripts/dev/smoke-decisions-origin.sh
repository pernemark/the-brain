#!/usr/bin/env bash
# From which database a file of `decisions save` was made, with databases that really came back
# (docs/work/M12-97.md, criteria 1 to 3): a replica that is promoted, a restore to a point in time, a
# dump, the data alone, a copy of the volume, and the old server as a standby of the new one.
#   scripts/dev/smoke-decisions-origin.sh
# It needs docker and uv, and no running stack: one container of its own, with the PostgreSQL image of
# compose.yaml, runs a server for each, on ephemeral loopback ports. Everything is SYNTHETIC. The
# container and its files are removed at the end. No step waits for a time to pass: each waits for the
# server to say that something is done, and gives up after a minute.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

box="brain-decisions-origin-$$-$RANDOM"
work="$(mktemp -d)"
servers=(old replica other moment dump volume) # on the ports 5431 to 5436 of the container
cleanup() {
  docker rm -f -v "$box" >/dev/null 2>&1 || true
  rm -rf -- "$work"
}
trap cleanup EXIT
# After the command that runs has ended: a `docker run` that is under way leaves its container else.
trap 'exit 130' INT
trap 'exit 143' TERM HUP

pass() { echo "ok: $*"; }
die() {
  echo "FAIL: $*" >&2
  exit 1
}

# --- the servers ----------------------------------------------------------------------------------

port_of() { # inside the container
  local index
  for index in "${!servers[@]}"; do
    [ "${servers[$index]}" != "$1" ] || echo "$((5431 + index))"
  done
}
in_box() { docker exec -i -u postgres "$box" "$@"; }
sql() { # sql <server> <statement> [database]
  in_box psql -qAtX -v ON_ERROR_STOP=1 -h /tmp -p "$(port_of "$1")" -U brain -d "${3:-brain}" -c "$2" </dev/null
}
start() { # start <server> [options of the server]
  local name="$1"
  shift
  in_box pg_ctl -s -w -D "/data/$name" -l "/data/$name.log" \
    -o "-p $(port_of "$name") -k /tmp -c listen_addresses=* $*" start </dev/null >/dev/null ||
    { in_box tail -n 20 "/data/$name.log" >&2; die "the server $name does not start"; }
}
stop() { in_box pg_ctl -s -w -D "/data/$1" -m fast stop </dev/null; }
until_true() { # until_true <server> <query>
  for _ in $(seq 600); do
    [ "$(sql "$1" "$2")" != t ] || return 0
    sleep 0.1
  done
  die "$1 did not get there: $2"
}

# --- the commands ---------------------------------------------------------------------------------

mkdir -m 0700 "$work/secrets"
LC_ALL=C tr -dc 'a-z0-9' </dev/urandom | head -c 24 >"$work/secrets/database_password" || true

brain() { # brain <server> <database> <module and arguments>
  local port
  port="$(docker port "$box" "$(port_of "$1")/tcp" | head -n 1)"
  BRAIN_SECRETS_DIR="$work/secrets" BRAIN_DATABASE_HOST=127.0.0.1 BRAIN_DATABASE_PORT="${port##*:}" \
    BRAIN_DATABASE_USER=brain BRAIN_DATABASE_NAME="$2" uv run --quiet python -m "${@:3}" 2>"$work/errors"
}
save() { # save <file> <server> [database]
  brain "$2" "${3:-brain}" brain.operations.decisions save >"$work/$1" ||
    { cat "$work/errors" >&2; die "save on $2"; }
}
expect() { # expect <word> <file> <server> <what it is> [database]
  local code=0 found
  found="$(brain "$3" "${5:-brain}" brain.operations.decisions compare "$work/$2")" || code=$?
  [ "$code" = 0 ] || [ "$code" = 4 ] || { cat "$work/errors" >&2; die "compare on $3 ended with $code"; }
  printf '%s\n' "$found" >"$work/found"
  found="$(head -n 1 "$work/found" | cut -f 1)"
  [ "$found" = "file: $1" ] || die "$4: $found, expected $1"
  pass "$1: $4"
}
lost="$(printf 'access: more\tabout: source\tname: hr\tkey: -\twas: off\tis: on')"
shows() { grep -qxF "$lost" "$work/found" || die "the decision that was lost is not shown"; }
hides() { ! grep -q 'name: hr' "$work/found" || die "the file knows of a decision that was lost"; }
made() { jq -r ".made.$2" "$work/$1"; }

# --- the old database, and what is made of it before the event ------------------------------------

image="$(sed -n 's/^    image: \(postgres:[^ ]*\)$/\1/p' compose.yaml)"
ports=()
for name in "${servers[@]}"; do ports+=(-p "127.0.0.1::$(port_of "$name")"); done
docker run -d --name "$box" "${ports[@]}" --entrypoint sleep "$image" infinity >/dev/null
docker exec "$box" install -d -o postgres -m 0700 /data /data/archive
in_box tee /data/password >/dev/null <"$work/secrets/database_password"
make_server() {
  in_box initdb -D "/data/$1" -U brain --pwfile=/data/password --auth-local=trust --auth-host=scram-sha-256 \
    --no-sync </dev/null >/dev/null
  echo "host all all all scram-sha-256" | in_box tee -a "/data/$1/pg_hba.conf" >/dev/null
  printf '%s\n' "wal_log_hints = on" "wal_keep_size = 1GB" | in_box tee -a "/data/$1/postgresql.conf" >/dev/null # for pg_rewind
}
archive=(-c archive_mode=on -c "archive_command='cp %p /data/archive/%f'")
make_server old
start old "${archive[@]}"
sql old "CREATE DATABASE brain" postgres
brain old brain brain.core.migrate upgrade >/dev/null || { cat "$work/errors" >&2; die "the migrations"; }
sql old "INSERT INTO sources (name, connector_type) VALUES ('hr', 'web'), ('wiki', 'web')"
save with-the-backup old

in_box pg_basebackup -h /tmp -p "$(port_of old)" -U brain -c fast -D /data/moment </dev/null
in_box pg_basebackup -h /tmp -p "$(port_of old)" -U brain -c fast -R -D /data/replica </dev/null
in_box cp -a /data/replica /data/other
in_box pg_dump -h /tmp -p "$(port_of old)" -U brain -Fc -f /data/brain.dump brain </dev/null
for name in replica other; do
  start "$name"
  until_true "$name" "SELECT count(*) = 1 FROM pg_stat_wal_receiver WHERE status = 'streaming'"
done

sql old "SELECT pg_create_restore_point('the_moment')" >/dev/null
segment="$(sql old "SELECT pg_walfile_name(pg_switch_wal())")"
until_true old "SELECT last_archived_wal >= '$segment' FROM pg_stat_archiver"
for name in replica other; do # from here on both lag behind
  sql "$name" "ALTER SYSTEM SET primary_conninfo = ''"
  sql "$name" "SELECT pg_reload_conf()" >/dev/null
  until_true "$name" "SELECT count(*) = 0 FROM pg_stat_wal_receiver"
done

stop old
in_box cp -a /data/old /data/volume
start old "${archive[@]}"
start volume # runs before the old server gives its last file

sql old "UPDATE sources SET enabled = false WHERE name = 'hr'" # what people decide, and is lost
save of-the-old old
save of-the-replica replica # by its time it could count, but the decision has not reached the replica
save of-the-other-replica other # the newest of all before the event
[ "$(made of-the-replica in_recovery) $(made of-the-replica timeline)" = "true null" ] || die "made on a replica"
expect shows-nothing of-the-old old "a file of the database itself"

# --- a replica that takes over --------------------------------------------------------------------

# The checkpoint after the promotion has to wait: the control file still has the old timeline.
checkpointer="$(sql replica "SELECT pid FROM pg_stat_activity WHERE backend_type = 'checkpointer'")"
in_box bash -c "kill -STOP $checkpointer"
in_box pg_ctl -s -w -D /data/replica promote </dev/null
save daily-of-the-replica replica
[ "$(sql replica "SELECT timeline_id FROM pg_control_checkpoint()")" = 1 ] || die "there was a checkpoint"
[ "$(made daily-of-the-replica timeline)" = 2 ] || die "not the timeline since the promotion"
in_box bash -c "kill -CONT $checkpointer"
pass "right after the promotion the file has the new timeline"

expect may-count of-the-old replica "a replica, promoted: the file of the old database"
shows
expect shows-nothing daily-of-the-replica replica "a replica, promoted: its own daily file"
hides
expect shows-nothing of-the-replica replica "a replica, promoted: a file that it gave before"
hides
expect a-replica of-the-other-replica replica "a replica, promoted: the file of another one, which lacks the decision too"
hides

# --- a restore to a point in time -----------------------------------------------------------------

in_box touch /data/moment/recovery.signal
start moment -c "restore_command='cp /data/archive/%f %p'" -c recovery_target_name=the_moment \
  -c recovery_target_action=promote
until_true moment "SELECT NOT pg_is_in_recovery()"
save daily-of-the-moment moment
expect may-count of-the-old moment "a restore to a point in time: the file of the old database"
shows
expect shows-nothing daily-of-the-moment moment "a restore to a point in time: its own daily file"
hides

# --- a dump into another server -------------------------------------------------------------------

make_server dump
start dump
sql dump "CREATE DATABASE brain" postgres
in_box pg_restore -h /tmp -p "$(port_of dump)" -U brain -d brain /data/brain.dump </dev/null
save daily-of-the-dump dump
expect may-count of-the-old dump "a dump into another server: the file of the old database"
shows
expect shows-nothing daily-of-the-dump dump "a dump into another server: its own daily file"
hides

# --- a copy of the volume -------------------------------------------------------------------------

save daily-of-the-volume volume
expect cannot-tell of-the-old volume "a copy of the volume, started before the file: that of the old database"
shows
expect shows-nothing daily-of-the-volume volume "a copy of the volume: its own daily file"
hides

# --- into the server that is there ----------------------------------------------------------------

sql old "CREATE DATABASE brain_new" postgres
in_box pg_restore -h /tmp -p "$(port_of old)" -U brain -d brain_new /data/brain.dump </dev/null
save daily-of-the-new-one old brain_new
expect may-count of-the-old old "a dump into a new database: the file of the old one" brain_new
shows
expect shows-nothing daily-of-the-new-one old "a dump into a new database: its own daily file" brain_new

sql old "DO \$\$ BEGIN EXECUTE (SELECT 'TRUNCATE ' || string_agg(oid::regclass::text, ', ')
  FROM pg_class WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace); END \$\$"
in_box pg_restore -h /tmp -p "$(port_of old)" -U brain -d brain --data-only --disable-triggers \
  /data/brain.dump </dev/null
save daily-of-the-data old
expect cannot-tell of-the-old old "the data alone, after a TRUNCATE: the file of before"
shows
expect shows-nothing daily-of-the-data old "the data alone, after a TRUNCATE: its own daily file"

in_box pg_restore -h /tmp -p "$(port_of old)" -U brain -d brain --clean --if-exists /data/brain.dump </dev/null
save daily-of-the-clean-one old
expect may-count of-the-old old "a dump with --clean: the file of before"
shows
expect shows-nothing daily-of-the-clean-one old "a dump with --clean: its own daily file"

# --- the old server comes back and follows --------------------------------------------------------

sql replica "ALTER SYSTEM RESET primary_conninfo"
sql replica CHECKPOINT
stop old
source="host=/tmp port=$(port_of replica) user=brain dbname=postgres"
in_box pg_rewind -D /data/old --source-server="$source" --no-sync </dev/null >"$work/rewound" 2>&1 ||
  { cat "$work/rewound" >&2; die "pg_rewind"; }
in_box touch /data/old/standby.signal
start old -c "primary_conninfo='${source% *}'"
until_true old "SELECT count(*) = 1 FROM pg_stat_wal_receiver WHERE status = 'streaming'"
save of-the-old-that-follows old
expect a-replica of-the-old-that-follows replica "the old server, back as a standby: a file that it gives"
hides
expect cannot-tell of-the-old old "the file of before, compared on that standby"
in_box pg_ctl -s -w -D /data/old promote </dev/null
save daily-of-the-old-again old
expect may-count of-the-old old "that one, promoted: the file of before both events"
shows
expect may-count daily-of-the-replica old "that one, promoted: a file of the database in between"
expect shows-nothing of-the-old-that-follows old "that one, promoted: a file that it gave as a standby"
expect shows-nothing daily-of-the-old-again old "that one, promoted: its own daily file"

# --- every server is started again ----------------------------------------------------------------

stop other
for name in old replica moment dump volume; do
  stop "$name"
  start "$name"
done
for name in old replica moment dump; do
  expect may-count of-the-old "$name" "started again, $name: the file of the old database"
  shows
done
expect cannot-tell of-the-old volume "started again, volume: the file of the old database"
shows
for pair in replica:replica moment:moment dump:dump volume:volume old:old-again; do
  expect cannot-tell "daily-of-the-${pair#*:}" "${pair%%:*}" "started again, ${pair%%:*}: its own file of before"
done
expect a-replica of-the-replica replica "started again, replica: a file that it gave before its promotion"
hides
expect may-count with-the-backup replica "a file as old as the backup: the time is left to the person"
hides
echo "smoke-decisions-origin: all as expected"
