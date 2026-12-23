#!/bin/sh
# Start-up for the Samba stand-in (M04-9). Creates the synthetic unix users and groups from
# users.list, gives the one login account its password from the Compose secret file, then runs smbd
# in the foreground. The password is read from a file and passed to smbpasswd on its standard input:
# it is never an argument, an environment variable or a log line.
set -eu

list=/etc/samba-dev/users.list
secret=/run/secrets/smb_password

[ -s "$secret" ] || { echo "entrypoint: $secret is missing or empty" >&2; exit 1; }
[ -r "$list" ] || { echo "entrypoint: $list is not readable" >&2; exit 1; }

# A fixed machine SID, SYNTHETIC (no real domain or machine has it): the SIDs of the login account
# and of every name Samba maps stay the same on every start (docs/work/M04-20.md decision 14).
net -s /etc/samba-dev/smb.conf setlocalsid S-1-5-21-1111111111-2222222222-3333333333 >/dev/null

grep -v '^[[:space:]]*\(#\|$\)' "$list" | while read -r kind name id gid login; do
  case "$kind" in
    group)
      getent group "$name" >/dev/null || groupadd -g "$id" "$name"
      ;;
    user)
      getent passwd "$name" >/dev/null || useradd -M -N -u "$id" -g "$gid" -s /usr/sbin/nologin "$name"
      if [ "$login" = yes ]; then
        pw="$(cat "$secret")"
        printf '%s\n%s\n' "$pw" "$pw" | smbpasswd -a -s "$name" >/dev/null
        unset pw
      fi
      ;;
    *)
      echo "entrypoint: bad line in users.list: $kind" >&2
      exit 1
      ;;
  esac
done

# The share is a named volume (or, under scripts/dev/test-services.sh, a host directory), empty at
# start. The login account owns it; it is open to the test side on the host, which creates links,
# FIFOs and files in it (decision 14). Access over SMB is decided by the NT ACLs alone.
chown brain_test:brain_test /share
chmod 0777 /share

exec smbd --foreground --no-process-group --configfile=/etc/samba-dev/smb.conf --debug-stdout
